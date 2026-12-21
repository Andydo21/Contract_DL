"""Project source-grounded structure and model-proposed knowledge into Neo4j."""

import hashlib
import json
import logging
import math
import time
from functools import partial

from django.conf import settings
from django.urls import reverse

from ai.ai_extract import (
    RETRIEVAL_EDGE_TYPES,
    SEMANTIC_EDGE_TYPES,
    SEMANTIC_RELATIONS,
    VISUAL_SOURCE_EDGE_TYPES,
)
from ai.ai_extract.repositories import document_graph_repository, layout_repository
from . import gliner_entity_service, gliner_identity_classifier

# Tests patch both names; they are one module.
repository = document_graph_repository
logger = logging.getLogger(__name__)

PREGRAPH_PIPELINE_SCHEMA = "specific-entity-relations-with-related-passages-v5"
BATCH_SIZE = 128
READING_STREAM_FIELDS = (
    "reading_stream_id",
    "reading_stream_kind",
    "reading_stream_status",
    "reading_stream_position",
    "parent_reading_stream_id",
    "reading_document_position",
)
LEAF_FIELDS = READING_STREAM_FIELDS + ("layout_type",)
CONTEXT_NODE_FIELDS = (
    "page_number",
    "image_path",
    *READING_STREAM_FIELDS,
    "table_structure_status",
    "table_structure_reason",
)
CONTEXT_EDGE_FIELDS = (
    "quote",
    "target_quote",
    "dense_similarity",
    "rerank_logit",
    "retrieval_rank",
    "relation_semantics",
    "score_semantics",
    "mention",
)
# Fields whose value 0 is meaningful and must still be delivered.
CONTEXT_ZERO_FIELDS = {"dense_similarity", "rerank_logit", "retrieval_rank"}
# Such a neighbour must also be relevant to the question: sharing a party, a name, a page position
# or a topic does not connect two passages by itself. "cá nhân" names one concept in a law, not one
# person, and links dozens of articles. Any other link to it admits it directly.
QUERY_GATED_REASONS = {
    "retrieval_similarity",
    "shared_party_mention",
    "shared_entity_mention",
    "spatial_candidate",
}
# Reached only by going down from a shared heading: adaptive expansion (G4) scores it when it lies in another section.
SECTION_GATED_REASONS = QUERY_GATED_REASONS | {"contained_structure_relation"}
RELATIONS = tuple(
    dict.fromkeys(
        (
            "CONTAINS",
            "HAS_EVIDENCE",
            "HAS_VISUAL",
            "APPEARS_IN",
            "HAS_ROW",
            "HAS_CELL",
            "NEXT",
            "HAS_CLAUSE",
            "HAS_PARTY",
            "NAMES_PARTY",
            "LEFT_OF",
            "ABOVE",
            "NEAR",
            "MENTIONS",
            "RELATED",
            "EXPLAINS",
        )
        + SEMANTIC_EDGE_TYPES
        + RETRIEVAL_EDGE_TYPES
        + VISUAL_SOURCE_EDGE_TYPES
    )
)
STRUCTURAL = (
    RELATIONS[:7] + ("MENTIONS", "RELATED") + SEMANTIC_EDGE_TYPES + VISUAL_SOURCE_EDGE_TYPES
)
LAYOUT_KIND_NAMES = {
    "paragraph": "Văn bản",
    "title": "Tiêu đề",
    "table": "Bảng",
    "figure": "Hình",
    "figure_caption": "Chú thích hình",
    "code": "Mã",
    "formula": "Công thức",
    "list_item": "Mục danh sách",
    "page_header": "Đầu trang",
    "page_footer": "Chân trang",
}


# ========================================================================================
# LUỒNG 1: nối các đoạn có nội dung liên quan
# tìm đoạn gần nghĩa -> reranker chấm -> chọn cặp mạnh -> GLiNER2 xét lại
# ========================================================================================


# Được gọi bởi: infer_related_passages
def _check_retrieval_policy(candidate_limit, link_limit, min_logit):
    """Kiểm tra các ngưỡng dùng để nối đoạn liên quan."""
    if (
        type(candidate_limit) is not int
        or not 1 <= candidate_limit <= 20
        or type(link_limit) is not int
        or not 1 <= link_limit <= candidate_limit
        or type(min_logit) not in (int, float)
        or not math.isfinite(min_logit)
    ):
        raise ValueError("Invalid related-passage retrieval policy")


# Được gọi bởi: infer_related_passages
def _related_policy(candidate_limit, link_limit, min_logit):
    """Cấu hình đã dùng để nối đoạn liên quan, lưu kèm kết quả."""
    return dict(
        schema="bge-related-passages-v5-topic-reviewed",
        embedding_model="BAAI/bge-m3",
        topic_review_schema=gliner_identity_classifier.PASSAGE_REVIEW_SCHEMA,
        topic_review_model=gliner_identity_classifier.MODEL_ID,
        topic_review_revision=gliner_identity_classifier.REVISION,
        scoring_input="source_text_only",
        duplicate_policy="reject_before_link_creation_and_reject_invalid_publication_batch",
        reranker_model="BAAI/bge-reranker-v2-m3",
        candidate_limit=candidate_limit,
        link_limit=link_limit,
        min_reranker_logit=min_logit,
        semantics="content_similarity_navigation_only",
        score_semantics="reranker_logit_not_reference_or_truth_probability",
    )


# Được gọi bởi: infer_related_passages
def _related_fingerprint(policy, leaves):
    """Mã băm của cấu hình và nội dung, để biết có cần tính lại không."""
    return hashlib.sha256(
        json.dumps(
            [
                policy,
                [
                    (l["chunk_id"], l.get("source_chunk_id"), l.get("heading_path", []), l["text"])
                    for l in leaves
                ],
            ],
            ensure_ascii=False,
            sort_keys=True,
        ).encode()
    ).hexdigest()


# Được gọi bởi: infer_related_passages
def _candidate_groups(leaves, backend, candidate_limit):
    """Với mỗi đoạn, tìm các đoạn gần nghĩa nhất bằng vector.

    Dense top candidates per passage, as (query text, candidates) groups plus their source leaf."""
    import numpy as np  # lazy: heavy numeric dependency

    # Shared document headings can swamp short passages and create spurious links.
    # Score the quoted text itself; preserve headings on the original source nodes.
    texts = [l["text"] for l in leaves]
    vectors = np.asarray(backend.embedding(texts), dtype=np.float32)
    if vectors.shape != (len(leaves), 1024) or not np.isfinite(vectors).all():
        raise ValueError("Invalid related-passage embeddings")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or (norms == 0).any():
        raise ValueError("Empty related-passage embedding")
    vectors = vectors / norms
    groups = []
    bindings = []
    for offset in range(0, len(leaves), BATCH_SIZE):
        similarities = vectors[offset : offset + BATCH_SIZE] @ vectors.T
        for local, scores in enumerate(similarities):
            i = offset + local
            source = leaves[i]
            source_block = source.get("source_chunk_id")
            choices = [
                j
                for j in np.argsort(-scores, kind="stable")
                if j != i
                and not (source_block and leaves[j].get("source_chunk_id") == source_block)
            ][:candidate_limit]
            if not choices:
                continue
            candidates = [
                dict(leaves[j], heading_path=[], dense_similarity=float(scores[j])) for j in choices
            ]
            groups.append((texts[i], candidates))
            bindings.append(source)
    return groups, bindings


# Được gọi bởi: infer_related_passages
def _rerank_proposals(backend, groups, bindings, link_limit, min_logit):
    """Chấm lại điểm các cặp ứng viên bằng reranker.

    (source, target, rank, logit) for the best reranked candidates of every group."""
    ranked_groups = backend.rerank_many(groups) if groups else []
    if len(ranked_groups) != len(groups):
        raise ValueError("Incomplete related-passage reranking")
    proposals = []
    for source, (_, candidates), ranked in zip(bindings, groups, ranked_groups):
        originals = {c["chunk_id"]: c for c in candidates}
        if (
            len(ranked) != len(candidates)
            or {c.get("chunk_id") for c in ranked} != set(originals)
            or any(
                type(c.get("neural_logit")) not in (int, float)
                or not math.isfinite(c["neural_logit"])
                for c in ranked
            )
        ):
            raise ValueError("Invalid related-passage ranking")
        selected = [
            c
            for c in sorted(ranked, key=lambda c: c["neural_logit"], reverse=True)
            if c["neural_logit"] >= min_logit
        ][:link_limit]
        for rank, item in enumerate(selected, 1):
            target = originals[item["chunk_id"]]
            proposals.append((source, target, rank, float(item["neural_logit"])))
    return proposals


# Được gọi bởi: infer_related_passages
def _admit_proposals(proposals, policy):
    """Chọn cặp mạnh nhất, bỏ cặp trùng hoặc tự nối.

    Strongest first; drop self, identical, repeated-target and reciprocal pairs."""
    pending = []
    pairs = set()
    targets = set()
    rejected = dict(
        self_pair=0, identical_text=0, repeated_target_text=0, reciprocal_or_duplicate=0
    )
    for source, target, rank, logit in sorted(
        proposals, key=lambda p: (-p[3], str(p[0]["chunk_id"]), str(p[1]["chunk_id"]))
    ):
        source_id, target_id = source["chunk_id"], target["chunk_id"]
        reason = repository.passage_pair_rejection(
            source_id, target_id, source["text"], target["text"], pairs, targets
        )
        if reason:
            rejected[reason] += 1
            continue
        pairs.add(frozenset((source_id, target_id)))
        targets.add((source_id, " ".join(target["text"].split())))
        pending.append(
            dict(
                from_id=source_id,
                to_id=target_id,
                quote=source["text"],
                target_quote=target["text"],
                dense_similarity=target["dense_similarity"],
                rerank_logit=logit,
                retrieval_rank=rank,
                origin="bge_passage_retrieval",
                review_status="candidate",
                relation_semantics=policy["semantics"],
                score_semantics=policy["score_semantics"],
            )
        )
    return pending, rejected


# Được gọi bởi: infer_related_passages
def _review_pending(pending, reviewer):
    """Cho GLiNER2 xét lại chủ đề của từng cặp.

    Topic-review the candidate pairs; return (accepted links, all decisions)."""
    classifier = gliner_identity_classifier
    links = []
    reviews = []
    review_pairs = [
        dict(id=str(i), source=l["quote"], target=l["target_quote"]) for i, l in enumerate(pending)
    ]
    for offset in range(0, len(review_pairs), BATCH_SIZE):
        batch = review_pairs[offset : offset + BATCH_SIZE]
        response = (reviewer or classifier.request_passage_links)(batch)
        decisions = response.get("decisions", [])
        if (
            response.get("schema") != classifier.PASSAGE_REVIEW_SCHEMA
            or response.get("model") != classifier.MODEL_ID
            or response.get("revision") != classifier.REVISION
            or len(decisions) != len(batch)
            or {d.get("id") for d in decisions} != {p["id"] for p in batch}
        ):
            raise ValueError("Incomplete passage topic review")
        by_id = {p["id"]: p for p in batch}
        for decision in decisions:
            if (
                decision.get("pair_digest") != classifier.passage_pair_digest(by_id[decision["id"]])
                or type(decision.get("accepted")) is not bool
                or decision["accepted"] != classifier.passage_link_supported(decision)
            ):
                raise ValueError("Ungrounded or inconsistent passage topic review")
            reviews.append(decision)
            if decision["accepted"]:
                links.append(
                    dict(
                        pending[int(decision["id"])],
                        relation_review_json=json.dumps(
                            dict(
                                schema=classifier.PASSAGE_REVIEW_SCHEMA,
                                model=classifier.MODEL_ID,
                                revision=classifier.REVISION,
                                **decision,
                            ),
                            ensure_ascii=False,
                        ),
                    )
                )
    return links, reviews


# Được gọi bởi: layout_service.build_related_passages
def infer_related_passages(
    tree,
    backend=None,
    *,
    candidate_limit=5,
    link_limit=2,
    min_logit=0.0,
    reviewer=None,
    previous=None,
):
    """Nối các đoạn có nội dung liên quan, không dùng LLM.

    Build source-to-source retrieval links during ingestion, without an LLM.

    Scores select navigation candidates. They do not establish a reference,
    semantic entailment, entity identity, or the truth of either passage.
    """
    _check_retrieval_policy(candidate_limit, link_limit, min_logit)
    leaves = [l for l in tree.get("leaves", []) if gliner_entity_service.source_retrieval_eligible(l)]
    if len({l["chunk_id"] for l in leaves}) != len(leaves):
        raise ValueError("Duplicate source passage IDs")
    policy = _related_policy(candidate_limit, link_limit, min_logit)
    fingerprint = _related_fingerprint(policy, leaves)
    # Same passages, headings and policy as the stored result: the links would come out the same.
    if (
        previous
        and previous.get("fingerprint") == fingerprint
        and previous.get("status") in ("complete", "empty")
    ):
        return dict(previous, reused=True)
    result = dict(
        policy,
        status="empty",
        fingerprint=fingerprint,
        source_count=len(leaves),
        candidate_pairs=0,
        links=[],
    )
    if len(leaves) < 2:
        return result
    if not backend:
        from .contract_pipeline_service import HybridBackend  # lazy: import cycle

        backend = HybridBackend()
    groups, bindings = _candidate_groups(leaves, backend, candidate_limit)
    # [TRÍCH XUẤT HỢP ĐỒNG 110] với mỗi đoạn, lấy các đoạn gần nghĩa nhất (BGE-M3)
    proposals = _rerank_proposals(backend, groups, bindings, link_limit, min_logit)
    # [TRÍCH XUẤT HỢP ĐỒNG 111] chấm lại điểm từng cặp (BGE reranker)
    pending, rejected = _admit_proposals(proposals, policy)
    links, reviews = _review_pending(pending, reviewer)
    # [TRÍCH XUẤT HỢP ĐỒNG 112] xét hai đoạn có cùng chủ đề không (GLiNER2). Xong thì quay lại finish (layout_service.py)
    repository.validate_passage_links(links)
    return dict(
        result,
        status="complete",
        candidate_pairs=sum(len(g[1]) for g in groups),
        links=links,
        rejected_duplicate_candidates=rejected,
        topic_review=dict(
            status="complete",
            decisions=reviews,
            accepted=len(links),
            withheld=len(pending) - len(links),
        ),
    )


# ========================================================================================
# LUỒNG 2, bước 1: kiểm tra tài liệu đã phân tích xong chưa
# ========================================================================================


# Được gọi bởi: sync_graph
def validate_prepared(tree):
    """Chỉ cho xuất đồ thị khi mọi bước phân tích tài liệu đã xong."""
    proof = tree.get("pregraph_analysis", {})
    fingerprint = tree.get("source_fingerprint")
    if (
        proof.get("schema") != PREGRAPH_PIPELINE_SCHEMA
        or proof.get("status") != "complete"
        or not fingerprint
        or proof.get("source_fingerprint") != fingerprint
    ):
        raise ValueError("Whole-document model analysis must finish before graph publication")
    entities = tree.get("knowledge_graph", {}).get("entities", [])
    # Runs extracted before generic entities were dropped still carry them, and with them their identity stage.
    for key in ("reading_analysis", "identity_resolution") if entities else ("reading_analysis",):
        stage = tree.get(key, {})
        if stage.get("status") != "complete" or stage.get("source_fingerprint") != fingerprint:
            raise ValueError("Missing or stale pregraph stage: " + key)
    identity_name_key = gliner_identity_classifier.identity_name_key
    grouped_names = {}
    for entity in entities:
        if entity.get("entity_type") != "ENTITY":
            raise ValueError("Graph entities must not carry semantic subtypes")
        if not entity.get("canonical_key"):
            raise ValueError("An identity-bearing mention lacks a precomputed canonical ID")
        grouped_names.setdefault(entity["canonical_key"], set()).add(
            identity_name_key(entity["name"])
        )
    # Several names share a node only through look-alike merges the identity stage accepted, each pair directly
    # (a chain "A"~"B"~"C" does not join "A" and "C").
    joined = {
        frozenset(identity_name_key(name) for name in row["names"])
        for row in tree.get("identity_resolution", {}).get("look_alike", [])
        if row.get("merged")
    }
    for names in grouped_names.values():
        if any(frozenset((a, b)) not in joined for a in names for b in names if a != b):
            raise ValueError("Different entity names cannot share a compacted graph node")


# ========================================================================================
# LUỒNG 2, bước 2: vị trí các khối trên trang (trái, trên, gần)
# ========================================================================================


# Được gọi bởi: spatial_relations
def valid_bbox(box):
    """Kiểm tra khung toạ độ hợp lệ (0 tới 1000, không rỗng, không ngược)."""
    if not isinstance(box, list) or len(box) != 4:
        raise ValueError("Expected an image-normalized bounding box")
    if any(
        isinstance(v, bool)
        or not isinstance(v, (int, float))
        or not math.isfinite(v)
        or not 0 <= v <= 1000
        for v in box
    ):
        raise ValueError("Invalid bounding box coordinates")
    if box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("Empty or reversed bounding box")
    return box


# Được gọi bởi: _directional_rank, _scan_boxes
def _blocked(boxes, source, target, corridor):
    """Có khối nào chắn giữa hai khối trên trang không."""
    return any(
        k not in (source, target)
        and min(c[2], corridor[2]) > max(c[0], corridor[0])
        and min(c[3], corridor[3]) > max(c[1], corridor[1])
        for k, c in enumerate(boxes)
    )


# Được gọi bởi: _scan_boxes
def _directional_rank(boxes, objects, near_distance, source, target, kind):
    """Độ gần của một khối theo hướng phải hoặc dưới; bị chắn thì bỏ.

    Sort rank of `target` as aligned right/below neighbour of `source`; None if too far or obstructed."""
    a, b = boxes[source], boxes[target]
    if kind == "LEFT_OF":
        gap = b[0] - a[2]
        lo, hi = max(a[1], b[1]), min(a[3], b[3])
        overlap = (hi - lo) / min(a[3] - a[1], b[3] - b[1])
        corridor = [a[2], lo, b[0], hi]
    else:
        gap = b[1] - a[3]
        lo, hi = max(a[0], b[0]), min(a[2], b[2])
        overlap = (hi - lo) / min(a[2] - a[0], b[2] - b[0])
        corridor = [lo, a[3], hi, b[1]]
    if not 0 <= gap <= near_distance or overlap < 0.5:
        return None
    # Another block in the shared corridor separates these endpoints.
    if _blocked(boxes, source, target, corridor):
        return None
    return (gap, -overlap, str(objects[target]["key"]))


# Được gọi bởi: _scan_boxes
def _facing_pairs(a, b, i, j):
    """Hai khối có nằm cạnh hoặc trên dưới nhau không.

    (source, target, kind) for boxes a (index i) and b (index j) that face each other."""
    pairs = []
    if a[2] <= b[0]:
        pairs.append((i, j, "LEFT_OF"))
    elif b[2] <= a[0]:
        pairs.append((j, i, "LEFT_OF"))
    if a[3] <= b[1]:
        pairs.append((i, j, "ABOVE"))
    elif b[3] <= a[1]:
        pairs.append((j, i, "ABOVE"))
    return pairs


# Được gọi bởi: spatial_relations
def _scan_boxes(boxes, objects, near_distance):
    """Tìm khối gần nhất theo từng hướng và các khối ở gần của mỗi khối."""
    nearest, nearby = {}, {i: [] for i in range(len(objects))}
    for i, a in enumerate(boxes):
        for j in range(i + 1, len(boxes)):
            b = boxes[j]
            for source, target, kind in _facing_pairs(a, b, i, j):
                rank = _directional_rank(boxes, objects, near_distance, source, target, kind)
                if rank is not None and ((source, kind) not in nearest or rank < nearest[(source, kind)][0]):
                    nearest[(source, kind)] = (rank, target)
            dx, dy = max(a[0] - b[2], b[0] - a[2], 0), max(a[1] - b[3], b[1] - a[3], 0)
            overlaps = min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])
            distance = math.hypot(dx, dy)
            if not overlaps and distance <= near_distance:
                x = sorted((min(a[2], b[2]), max(a[0], b[0])))
                y = sorted((min(a[3], b[3]), max(a[1], b[1])))
                if not _blocked(boxes, i, j, [x[0], y[0], x[1], y[1]]):
                    nearby[i].append((distance, str(objects[j]["key"]), j))
                    nearby[j].append((distance, str(objects[i]["key"]), i))
    return nearest, nearby


# Được gọi bởi: figure_caption_candidates, _spatial_edges
def spatial_relations(objects, near_distance=80):
    """Quan hệ vị trí giữa các khối trên trang.

    Local, aligned, unobstructed neighbors; never semantic connectivity.

    Coordinates are normalized to 0..1000. Keep one nearest right/below
    neighbor per box, and at most two mutual NEAR neighbors per box.
    """
    if not math.isfinite(near_distance) or not 0 <= near_distance <= 300:
        raise ValueError("Invalid adjacency threshold")
    boxes = [valid_bbox(obj["bbox"]) for obj in objects]
    nearest, nearby = _scan_boxes(boxes, objects, near_distance)
    close = {i: {row[2] for row in sorted(rows)[:2]} for i, rows in nearby.items()}
    pairs = [(i, target, kind) for (i, kind), (_, target) in nearest.items()]
    directional_pairs = {frozenset((i, j)) for i, j, _ in pairs}
    pairs.extend(
        (i, j, "NEAR")
        for i, targets in close.items()
        for j in targets
        if str(objects[i]["key"]) < str(objects[j]["key"])
        and i in close[j]
        and frozenset((i, j)) not in directional_pairs
    )
    return [
        dict(
            from_key=objects[i]["key"],
            to_key=objects[j]["key"],
            kind=kind,
            origin="local_bbox_neighbors_not_semantics",
            review_status="unreviewed",
            threshold=near_distance,
        )
        for i, j, kind in sorted(
            pairs, key=lambda p: (str(objects[p[0]]["key"]), str(objects[p[1]]["key"]), p[2])
        )
    ]


# Được gọi bởi: _figure_edges, search_evidence_service.visual_source_context
def figure_caption_candidates(leaves):
    """Đoạn chữ gần hình có thể là chú thích, chưa xác nhận.

    Offer nearby text as unverified layout candidates, never as ownership."""
    pages = {}
    for leaf in leaves:
        if leaf.get("layout_type") not in {
            "figure",
            "figure_caption",
            "paragraph",
            "title",
            "list_item",
            "list_group",
            "footnote",
            "code",
            "formula",
        }:
            continue
        box = leaf.get("bbox") or []
        if (
            len(box) != 4
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
            or not (0 <= box[0] < box[2] <= 1000 and 0 <= box[1] < box[3] <= 1000)
        ):
            continue
        pages.setdefault(leaf.get("page_number"), []).append(leaf)
    result = []
    for page in pages.values():
        by_id = {leaf["chunk_id"]: leaf for leaf in page}
        figure_regions = {
            (leaf.get("structure_metadata") or {}).get("surya_region_id")
            for leaf in page
            if leaf.get("layout_type") == "figure"
        }
        figure_regions.discard(None)
        for relation in spatial_relations(
            [dict(key=leaf["chunk_id"], bbox=leaf["bbox"]) for leaf in page]
        ):
            a, b = by_id[relation["from_key"]], by_id[relation["to_key"]]
            if (a.get("layout_type") == "figure") == (b.get("layout_type") == "figure"):
                continue
            figure, caption = (a, b) if a["layout_type"] == "figure" else (b, a)
            meta = caption.get("structure_metadata") or {}
            if (
                caption.get("text", "").strip()
                and not caption.get("retrieval_excluded")
                and meta.get("surya_parent_region_id") not in figure_regions
            ):
                result.append((figure, caption, relation))
    return result


# ========================================================================================
# LUỒNG 2, bước 3: node và cạnh của khối chữ, bảng, thứ tự đọc
# ========================================================================================


# Được gọi bởi: _image_node, _layout_block, _table_row, append_layout_edges
def _add_once(created, node, identity, **props):
    """Chỉ thêm node lần đầu gặp.

    Emit a node the first time its identity is seen."""
    if identity not in created:
        node(identity, **props)
        created.add(identity)


# Được gọi bởi: _table_row, append_layout_edges
def _leaf_page_image(leaf):
    """Số trang và ảnh trang của một đoạn."""
    return leaf.get("page_number", 1), leaf.get("page_image_path") or leaf.get("image_path")


# Được gọi bởi: append_layout_edges
def _image_node(leaf, page, image, created, node, edge):
    """Node ảnh trang chứa đoạn này.

    Page-image node the leaf appears on; None when the leaf has no image."""
    if not image:
        return None
    image_id = "layout-image:" + hashlib.sha256(image.encode()).hexdigest()
    _add_once(created, node, image_id, category="source_image", image_path=image, page_number=page)
    edge("leaf:" + leaf["chunk_id"], image_id, "HAS_VISUAL", origin="source_image_path")
    return image_id


# Được gọi bởi: append_layout_edges
def _valid_layout_box(box):
    """Khung toạ độ của khối có dùng được không."""
    return (
        len(box) == 4
        and box[0] < box[2]
        and box[1] < box[3]
        and all(0 <= x <= 1000 for x in box)
    )


# Được gọi bởi: append_layout_edges
def _layout_block(leaf, page, image, image_id, identity, box, created, node, edge):
    """Node của khối chữ và cạnh tới ảnh trang.

    Emit the layout-block node (and its page-image edge); return the block record for ordering."""
    source_metadata = leaf.get("structure_metadata") or {}
    block = dict(
        key=identity,
        bbox=box,
        stream_id=leaf.get("reading_stream_id"),
        order_unresolved=source_metadata.get("reading_order_unresolved", False)
        or leaf.get("reading_stream_status") == "unresolved",
        order_source=source_metadata.get("reading_order_source", ""),
        rank=source_metadata.get("reading_order"),
    )
    _add_once(
        created,
        node,
        identity,
        category="layout_block",
        kind=leaf.get("layout_type", "paragraph"),
        bbox_json=json.dumps(box),
        page_number=page,
        image_path=image or "",
        reading_order=source_metadata.get("reading_order"),
        reading_order_source=source_metadata.get("reading_order_source", ""),
        reading_order_scope=source_metadata.get("reading_order_scope", "page"),
        reading_order_unresolved=block["order_unresolved"],
        **{k: leaf[k] for k in READING_STREAM_FIELDS if k in leaf},
    )
    if image:
        edge(identity, image_id, "APPEARS_IN", origin="source_page_coordinates")
    return block


# Được gọi bởi: append_layout_edges
def _reading_key(leaf, page, image):
    """Nhóm thứ tự đọc: theo trang hoặc bên trong từng hình.

    Page reading and reading inside each picture are separate sequences."""
    source_metadata = leaf.get("structure_metadata") or {}
    scope = (
        source_metadata.get("reading_order_scope")
        or source_metadata.get("surya_parent_region_id")
        or "page"
    )
    return (page, image or "", leaf.get("reading_stream_id") or scope)


# Được gọi bởi: append_layout_edges
def _table_rows(metadata):
    """Các hàng của bảng; không tin cậy được thì trả None.

    Source table rows of a leaf, or None when its OCR or table structure cannot be trusted."""
    if metadata.get("ocr_status") in {"failed", "rejected", "empty", "unresolved"}:
        return None
    if metadata.get("table_structure_status") in {
        "unresolved",
        "unavailable",
        "rejected",
        "failed",
    }:
        return None
    rows = metadata.get("table_rows")
    if not rows and isinstance(metadata.get("table_values"), list):
        rows = [metadata["table_values"]]
    return rows if isinstance(rows, list) and rows else None


# Được gọi bởi: append_layout_edges
def _table_provenance(metadata):
    """Nguồn gốc của dữ liệu bảng.

    origin / review_status shared by a table and its rows and cells."""
    model_cells = metadata.get("table_header_origin") in {
        "surya_html_unreviewed",
        "surya_cell_source_headers_unreviewed",
    }
    origin = (
        "surya_cell_ocr"
        if metadata.get("table_structure_status") == "cell_aware"
        else "surya_html"
        if metadata.get("table_header_origin") == "surya_html_unreviewed"
        else "granite_table_values_source_aligned"
        if model_cells
        else "source_table_cells"
    )
    return dict(origin=origin, review_status="unreviewed" if model_cells else "source_extracted")


# Được gọi bởi: _table_row
def _row_cells(metadata, values, row_index):
    """Các ô của một hàng trong bảng."""
    explicit = metadata.get("table_cells")
    if isinstance(explicit, list):
        return [c for c in explicit if c["row"] == row_index]
    return [dict(column=col, text=value) for col, value in enumerate(values, 1)]


# Được gọi bởi: append_layout_edges
def _table_row(leaf, metadata, table_id, row_id, row_index, values, provenance, created, node, edge):
    """Tạo node hàng, node ô và các cạnh nối chúng.

    Row node, its HAS_ROW edge, and each cell node with its HAS_CELL edge."""
    page, image = _leaf_page_image(leaf)
    _add_once(created, node, row_id, category="table_row", row_index=row_index, **provenance)
    edge(table_id, row_id, "HAS_ROW", **provenance)
    for cell in _row_cells(metadata, values, row_index):
        col, value = cell["column"], cell["text"]
        cell_id = f"{row_id}:cell:{col}"
        _add_once(
            created,
            node,
            cell_id,
            category="table_cell",
            row_index=row_index,
            column_index=col,
            bbox_json=json.dumps(cell["bbox"])
            if metadata.get("table_cell_bbox_scope") == "page_normalized_1000" and cell.get("bbox")
            else None,
            page_number=page,
            image_path=image or "",
            header=cell.get("header") if type(cell.get("header")) is bool else None,
            rowspan=cell.get("rowspan", 1),
            colspan=cell.get("colspan", 1),
            table_leaf_id=leaf["chunk_id"],
            text=str(value or ""),
            **provenance,
        )
        edge(row_id, cell_id, "HAS_CELL", **provenance)


# Được gọi bởi: append_layout_edges
def _next_edges(pages, edge):
    """Cạnh "tiếp theo" theo thứ tự đọc.

    NEXT edges along each reading sequence; an ambiguous order yields none."""
    for group in pages.values():
        native = any(
            b["order_source"] in {"surya_layout_model", "surya_full_page_model"} for b in group
        )
        if native:
            ranks = [b["rank"] for b in group]
            valid = all(type(rank) is int and rank >= 0 for rank in ranks)
            if (
                not valid
                or len(set(ranks)) != len(ranks)
                or any(b["order_unresolved"] for b in group)
            ):
                continue
            group = sorted(group, key=lambda b: b["rank"])
        # The chosen source/model stream is separate from spatial relations.
        for a, b in zip(group, group[1:]):
            if a["order_unresolved"] or b["order_unresolved"]:
                continue
            provider = (
                a["order_source"]
                if a["order_source"] == b["order_source"] and a["order_source"]
                else "observed_source_order"
            )
            edge(a["key"], b["key"], "NEXT", origin=provider, reading_stream_id=a.get("stream_id"))


# Được gọi bởi: append_layout_edges
def _spatial_edges(spatial_groups, edge):
    """Tạo cạnh vị trí (trái, trên, gần) giữa các khối cùng trang."""
    for group in spatial_groups.values():
        for relation in spatial_relations(group):
            edge(
                relation["from_key"],
                relation["to_key"],
                relation["kind"],
                origin="source_bbox_geometry_not_semantics",
                threshold=relation.get("threshold"),
            )


# Được gọi bởi: projection
def append_layout_edges(tree, node, edge):
    """Tạo node và cạnh cho ảnh, khối chữ, bảng và thứ tự đọc.

    Emit image, layout-block, table and reading-order nodes/edges for every source leaf."""
    leaves = tree.get("leaves", [])
    structure_nodes = {n["id"]: n for n in tree.get("nodes", [])}
    owner_sources = {}
    for leaf in leaves:
        owner_sources.setdefault(leaf.get("node_id"), set()).add(
            leaf.get("source_chunk_id") or leaf["chunk_id"]
        )
    created = set()
    blocks, reading_groups, spatial_groups = {}, {}, {}
    seen_rows, contained, row_sources, table_sources = set(), set(), [], {}
    for leaf in leaves:
        page, image = _leaf_page_image(leaf)
        image_id = _image_node(leaf, page, image, created, node, edge)
        source = str(leaf.get("source_chunk_id") or leaf["chunk_id"])
        identity = f"layout-block:{page}:{source}"
        box = leaf.get("bbox") or []
        if identity not in blocks and _valid_layout_box(box):
            block = _layout_block(leaf, page, image, image_id, identity, box, created, node, edge)
            blocks[identity] = block
            reading_groups.setdefault(_reading_key(leaf, page, image), []).append(block)
            spatial_groups.setdefault((page, image or ""), []).append(block)
        if identity in blocks:
            edge(identity, "leaf:" + leaf["chunk_id"], "HAS_EVIDENCE", origin="source_block_id")
        metadata = leaf.get("structure_metadata") or {}
        rows = _table_rows(metadata)
        if rows is None:
            continue
        owner = structure_nodes.get(leaf.get("node_id"), {})
        native_owner = owner.get("kind") == "table" and owner_sources.get(owner["id"]) == {source}
        table_id = (
            "node:" + owner["id"]
            if native_owner
            else f"layout-table:{page}:" + str(metadata.get("table_id") or source)
        )
        provenance = _table_provenance(metadata)
        if not native_owner:
            _add_once(created, node, table_id, category="table", **provenance)
            edge(table_id, "leaf:" + leaf["chunk_id"], "HAS_EVIDENCE", origin=provenance["origin"])
        table_sources.setdefault(table_id, set()).add(leaf["chunk_id"])
        if identity in blocks and (identity, table_id) not in contained:
            contained.add((identity, table_id))
            edge(identity, table_id, "CONTAINS", origin="source_table_block")
        for i, values in enumerate(rows):
            if not isinstance(values, list):
                continue
            row_index = metadata.get("table_row", i + 1) if len(rows) == 1 else i + 1
            row_id = f"{table_id}:row:{row_index}"
            if row_id in seen_rows:
                continue
            seen_rows.add(row_id)
            _table_row(leaf, metadata, table_id, row_id, row_index, values, provenance, created, node, edge)
            row_sources.append((table_id, row_id, leaf["chunk_id"]))
    # A one-source table already identifies every row's source. With multiple
    # source fragments retain row bindings to avoid mixing their provenance.
    for table_id, row_id, source_id in row_sources:
        if len(table_sources[table_id]) > 1:
            edge(row_id, "leaf:" + source_id, "HAS_EVIDENCE")
    _next_edges(reading_groups, edge)
    _spatial_edges(spatial_groups, edge)


# ========================================================================================
# LUỒNG 2, bước 4: dựng toàn bộ node và cạnh của tài liệu
# ========================================================================================


# Được gọi bởi: projection, cleanup_old_run_graphs, read_context_graph, expand_graph, _stored_graph,
#   layout_service.delete_contract_indexes, layout_service.get_extraction_status,
#   passage_reference_service.link_documents, passage_reference_service.links_between,
#   risk_review_service.contract_from_graph, pilot_freeze.export_graphs,
#   knowledge_search_service.refresh_snapshot, search_evidence_service.matched_structure_nodes
def graph_scope(run, tree):
    """Phạm vi và khoá của đồ thị: công ty, hợp đồng, phiên bản, lần trích xuất."""
    contract = run.version.contract
    scope = dict(
        company_id=contract.company_id,
        contract_id=contract.pk,
        version_id=run.version_id,
        run_id=run.pk,
        fingerprint=tree.get("source_fingerprint", ""),
    )
    if not scope["company_id"] or not scope["fingerprint"]:
        raise ValueError("Graph requires tenant and source fingerprint")
    scope["key"] = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    return scope


# Được gọi bởi: projection
def _record_node(nodes, scope_key, logical, **props):
    """Thêm một node vào danh sách."""
    nodes.append(dict(key=scope_key + ":" + logical, snapshot_key=scope_key, **props))


# Được gọi bởi: projection
def _record_edge(
    edges, seen_edges, scope_key, a, b, kind, predicate="", quote="", source="", origin="source_structure", **metadata
):
    """Thêm một cạnh nếu chưa có cạnh giống hệt.

    Append an edge unless an identical record was already appended."""
    record = dict(
        from_key=scope_key + ":" + a,
        to_key=scope_key + ":" + b,
        type=kind,
        predicate=predicate,
        quote=quote,
        source_leaf_id=source,
        origin=origin,
        **metadata,
    )
    identity = json.dumps(record, sort_keys=True, ensure_ascii=False)
    if identity not in seen_edges:
        edges.append(record)
        seen_edges.add(identity)


# Được gọi bởi: projection
def _structure_nodes(tree, node_ids, node, edge):
    """Tạo node cho các mục và cạnh cha - con giữa chúng."""
    for n in tree["nodes"]:
        node(
            "node:" + n["id"],
            category="structure",
            title=n.get("title", ""),
            kind=n["kind"],
            origin=n.get("structure_source", "source_structure"),
        )
        if n.get("parent_id") in node_ids:
            model_structure = n.get("structure_source", "").startswith("surya")
            edge(
                "node:" + n["parent_id"],
                "node:" + n["id"],
                "CONTAINS",
                origin="surya_model_structure" if model_structure else "source_structure",
                review_status="unreviewed" if model_structure else "source_extracted",
            )


# Được gọi bởi: _leaf_nodes
def _leaf_properties(leaf):
    """Các thuộc tính của một đoạn để lưu vào node."""
    meta = leaf.get("structure_metadata") or {}
    props = {k: leaf[k] for k in LEAF_FIELDS if k in leaf}
    if meta.get("caption_text"):
        props["caption_text"] = meta["caption_text"]
    if meta.get("in_image_text"):
        props["in_image_text_json"] = json.dumps(meta["in_image_text"], ensure_ascii=False)
    if meta.get("summary_description"):
        props["summary_description"] = meta["summary_description"]
    if meta.get("table_structure_status"):
        props["table_structure_status"] = meta["table_structure_status"]
        warnings = (meta.get("table_structure_review") or {}).get("structure_warnings") or []
        if warnings:
            props["table_structure_warnings"] = warnings
        if meta["table_structure_status"] == "unresolved":
            props["table_structure_reason"] = meta.get("table_structure_review", {}).get(
                "reason", ""
            )
    return props


# Được gọi bởi: projection
def _leaf_nodes(tree, node_ids, node, edge):
    """Tạo node cho các đoạn và nối vào mục chứa nó."""
    for leaf in tree["leaves"]:
        node(
            "leaf:" + leaf["chunk_id"],
            category="evidence",
            leaf_id=leaf["chunk_id"],
            source_id=leaf.get("source_chunk_id", ""),
            text=leaf["text"],
            page_number=leaf.get("page_number", 1),
            bbox_json=json.dumps(leaf.get("bbox", [])),
            image_path=leaf.get("image_path", ""),
            **_leaf_properties(leaf),
        )
        # Ancestors reach this source through CONTAINS; bind only its nearest
        # owner instead of repeating the same evidence edge at every level.
        owner = next((a for a in reversed(leaf.get("ancestor_ids", [])) if a in node_ids), None)
        if owner is not None:
            predicted = (leaf.get("structure_metadata") or {}).get(
                "layout_source"
            ) == "surya" and owner != "root"
            edge(
                "node:" + owner,
                "leaf:" + leaf["chunk_id"],
                "HAS_EVIDENCE",
                origin="surya_heading_sequence" if predicted else "source_structure",
                review_status="unreviewed" if predicted else "source_extracted",
            )


# Được gọi bởi: projection
def _figure_edges(tree, edge):
    """Nối hình với chú thích và chữ thuộc về hình đó."""
    # Surya-supplied parent bindings are structural evidence, not semantic
    # assertions. Do not infer an association for captions without a parent.
    figures = {}
    for leaf in tree["leaves"]:
        meta = leaf.get("structure_metadata") or {}
        if leaf.get("layout_type") == "figure" and meta.get("surya_region_id"):
            figures.setdefault((leaf.get("page_number"), meta["surya_region_id"]), []).append(leaf)
    for child in tree["leaves"]:
        meta = child.get("structure_metadata") or {}
        parent = meta.get("surya_parent_region_id")
        if (
            not parent
            or meta.get("source_parent_status") == "unresolved"
            or not child.get("text", "").strip()
            or child.get("retrieval_excluded")
        ):
            continue
        for figure in figures.get((child.get("page_number"), parent), []):
            edge(
                "leaf:" + figure["chunk_id"],
                "leaf:" + child["chunk_id"],
                "HAS_FIGURE_TEXT",
                "surya_parent",
                child["text"],
                figure["chunk_id"],
                "surya_source_parent",
                target_source_leaf_id=child["chunk_id"],
                review_status="unreviewed",
                relation_semantics="source_parent_not_verified_reference",
            )
    for figure, caption, spatial in figure_caption_candidates(tree.get("leaves", [])):
        edge(
            "leaf:" + figure["chunk_id"],
            "leaf:" + caption["chunk_id"],
            "FIGURE_CAPTION_CANDIDATE",
            "nearby_caption_candidate",
            caption["text"],
            figure["chunk_id"],
            "source_bbox_neighbor_candidate",
            target_source_leaf_id=caption["chunk_id"],
            review_status="candidate",
            relation_semantics="layout_proximity_only_not_verified_ownership",
        )


# Được gọi bởi: _entity_nodes
def _mention_edges(logical, occurrences, leaf_ids, originals, edge):
    """Nối đoạn văn với thực thể được nhắc trong đoạn."""
    for entity in occurrences:
        for source in entity["source_ids"]:
            if source in leaf_ids and not gliner_entity_service.source_layout_excluded(
                originals[source]
            ):
                edge(
                    "leaf:" + source,
                    logical,
                    "MENTIONS",
                    quote=entity["name"],
                    source=source,
                    origin=entity.get("origin", "source_structure"),
                    review_status="unreviewed",
                    occurrence_key=entity["key"],
                    from_char_start=entity.get("start"),
                    from_char_end=entity.get("end"),
                    confidence=entity.get("confidence"),
                )


# Được gọi bởi: projection
def _entity_nodes(entities, leaf_ids, originals, node, edge):
    """Tạo một node cho mỗi thực thể và nối với các đoạn nhắc tới nó.

    One node per canonical entity with its MENTIONS edges; returns {mention key: node id}."""
    entity_nodes = {}
    entity_groups = {}
    for entity in entities.values():
        logical = "entity:" + str(entity.get("canonical_key") or entity["key"])
        entity_nodes[entity["key"]] = logical
        entity_groups.setdefault(logical, []).append(entity)
    for logical, occurrences in entity_groups.items():
        first = occurrences[0]
        node(
            logical,
            category="entity",
            kind="entity",
            name=first["name"],
            occurrence_count=len(occurrences),
            occurrences_json=json.dumps(
                [
                    {
                        k: e.get(k)
                        for k in ("key", "name", "source_ids", "start", "end", "confidence")
                    }
                    for e in occurrences
                ],
                ensure_ascii=False,
            ),
            origin="gliner_source_span",
            review_status="unreviewed",
        )
        _mention_edges(logical, occurrences, leaf_ids, originals, edge)
    return entity_nodes


# Được gọi bởi: projection
def _look_alike_edges(tree, entity_nodes, edge):
    """Nối hai tên gần giống mà hệ thống chưa chắc là một, ở dạng ứng viên."""
    # Look-alike names the identity stage could not settle stay two nodes, joined by a candidate edge that the
    # answering model judges from both passages (as REFERENCES_UNCERTAIN).
    for row in (tree.get("identity_resolution") or {}).get("look_alike", []):
        keys = row.get("keys") or []
        a, b = (entity_nodes.get(keys[0]), entity_nodes.get(keys[1])) if len(keys) == 2 else (None, None)
        if row.get("decision") == "uncertain" and a and b and a != b:
            edge(
                a,
                b,
                "SAME_AS_UNCERTAIN",
                "same_as_uncertain",
                " / ".join(row["names"]),
                origin="look_alike_identity",
                review_status="candidate",
                rerank_logit=row.get("rerank"),
                identity_model_status=row.get("gliner2", ""),
            )


# Được gọi bởi: projection
def _source_relation_edges(knowledge, entities, leaf_ids, edge):
    """Tạo cạnh cho các tham chiếu trong tài liệu, như "xem Bảng 1"."""
    for link in knowledge.get("source_relations", []):
        if link["from_id"] in leaf_ids and link["to_id"] in leaf_ids:
            typed = link.get("origin") in {
                "gliner_relex_source_span",
                "gliner2_described_relation",
                "gliner2_layout_reference",
            }
            kind = SEMANTIC_RELATIONS.get(link["kind"], "RELATED") if typed else "RELATED"
            a, b = entities.get(link.get("from_key"), {}), entities.get(link.get("to_key"), {})
            described = link.get("link_method") in gliner_entity_service.CHECKED_LINK_METHODS
            if described and kind == "REFERENCES":
                kind = "REFERENCES_UNCERTAIN"
            edge(
                "leaf:" + link["from_id"],
                "leaf:" + link["to_id"],
                kind,
                link["kind"],
                link["from_quote"],
                link["from_id"],
                link["origin"],
                target_quote=link["to_quote"],
                review_status="candidate" if described else "unreviewed",
                link_method=link.get("link_method", ""),
                target_source_leaf_id=link["to_id"],
                confidence=link.get("confidence"),
                reference_type=link.get("reference_type", ""),
                mention=link.get("mention"),
                rerank_logit=link.get("rerank_logit"),
                endpoint_confidences_json=json.dumps(link.get("endpoint_confidences", {})),
                score_semantics=link.get("score_semantics", "legacy_model_score"),
                from_char_start=a.get("start", link.get("from_char_start")),
                from_char_end=a.get("end", link.get("from_char_end")),
                to_char_start=b.get("start", link.get("to_char_start")),
                to_char_end=b.get("end", link.get("to_char_end")),
            )


# Được gọi bởi: projection
def _related_passage_edges(tree, edge):
    """Tạo cạnh giữa các đoạn có nội dung liên quan."""
    leaf_map = {leaf["chunk_id"]: leaf for leaf in tree.get("leaves", [])}
    passage_links = tree.get("related_passages", {}).get("links", [])
    for link in passage_links:
        source, target = leaf_map.get(link.get("from_id")), leaf_map.get(link.get("to_id"))
        if (
            not source
            or not target
            or source["chunk_id"] == target["chunk_id"]
            or link.get("quote") != source["text"]
            or link.get("target_quote") != target["text"]
            or any(
                type(link.get(k)) not in (int, float) or not math.isfinite(link[k])
                for k in ("dense_similarity", "rerank_logit")
            )
        ):
            raise ValueError(
                "Related-passage edge must bind both original sources and finite relevance scores"
            )
    repository.validate_passage_links(passage_links)
    for link in passage_links:
        source, target = leaf_map[link["from_id"]], leaf_map[link["to_id"]]
        edge(
            "leaf:" + source["chunk_id"],
            "leaf:" + target["chunk_id"],
            "RELATED_PASSAGE",
            "content_related",
            source["text"],
            source["chunk_id"],
            "bge_passage_retrieval",
            target_quote=target["text"],
            target_source_leaf_id=target["chunk_id"],
            review_status="candidate",
            dense_similarity=link["dense_similarity"],
            rerank_logit=link["rerank_logit"],
            retrieval_rank=link["retrieval_rank"],
            relation_review_json=link.get("relation_review_json"),
            relation_semantics="content_similarity_navigation_only",
            score_semantics="reranker_logit_not_reference_or_truth_probability",
        )


# Được gọi bởi: projection
def compact_relations(edges):
    """Bỏ các cạnh thừa mà không làm mất thông tin.

    Remove redundant graph paths without inferring new semantic facts.

    Directional geometry and bounding boxes remain available. A generic
    association is redundant only when its full evidence and qualifiers match
    a specific assertion; sharing endpoints alone is not sufficient.
    """

    def assertion(edge):
        return json.dumps(
            {k: v for k, v in edge.items() if k != "type"}, sort_keys=True, ensure_ascii=False
        )

    specific = {assertion(e) for e in edges if e["type"] in SEMANTIC_EDGE_TYPES}
    return [
        e
        for e in edges
        if e["type"] != "NEAR" and not (e["type"] == "RELATED" and assertion(e) in specific)
    ]


# Được gọi bởi: _clause_nodes
def _clause_link(edges, scope_key, a, b, kind, **metadata):
    """Thêm một cạnh của điều khoản vào danh sách."""
    edges.append(
        dict(
            from_key=scope_key + ":" + a,
            to_key=scope_key + ":" + b,
            type=kind,
            predicate="",
            quote="",
            source_leaf_id="",
            origin="gliner_contract_clause",
            **metadata,
        )
    )


# Được gọi bởi: projection
def _clause_nodes(contract, node_ids, leaf_ids, originals, scope_key, nodes, edges, node):
    """Tạo node điều khoản và nối với các đoạn bên trong.

    Clause nodes with their root, evidence and layout-block links (added after compaction)."""
    existing = {n["key"] for n in nodes}
    for ordinal, clause in enumerate(contract["clauses"]):
        node(
            f"clause:{ordinal}",
            category="contract_clause",
            kind=clause["clause_type"],
            title=clause["title"],
            content=clause["content"],
            ordinal=ordinal,
        )
        if "root" in node_ids:
            _clause_link(edges, scope_key, "node:root", f"clause:{ordinal}", "HAS_CLAUSE")
        blocks = []
        for leaf_id in clause["source_ids"]:
            if leaf_id in leaf_ids:
                _clause_link(edges, scope_key, f"clause:{ordinal}", "leaf:" + leaf_id, "HAS_EVIDENCE")
                leaf = originals[leaf_id]
                block = f"layout-block:{leaf.get('page_number', 1)}:{leaf.get('source_chunk_id') or leaf_id}"
                if scope_key + ":" + block in existing and block not in blocks:
                    blocks.append(block)
                    # A clause running over several Surya blocks is contained by each of them.
                    _clause_link(edges, scope_key, block, f"clause:{ordinal}", "CONTAINS")


# Được gọi bởi: sync_graph, _context_graph
def projection(run, tree):
    """Dựng toàn bộ node và cạnh của đồ thị từ kết quả trích xuất."""
    scope = graph_scope(run, tree)
    nodes, edges = [], []
    node = partial(_record_node, nodes, scope["key"])
    edge = partial(_record_edge, edges, set(), scope["key"])
    node_ids = {n["id"] for n in tree["nodes"]}
    _structure_nodes(tree, node_ids, node, edge)
    # [TRÍCH XUẤT HỢP ĐỒNG 116] node mục (phần, chương, điều), cạnh CONTAINS cha - con
    leaf_ids = {l["chunk_id"] for l in tree["leaves"]}
    _leaf_nodes(tree, node_ids, node, edge)
    # [TRÍCH XUẤT HỢP ĐỒNG 117] node đoạn, cạnh HAS_EVIDENCE từ mục tới đoạn
    _figure_edges(tree, edge)
    # [TRÍCH XUẤT HỢP ĐỒNG 118] hình với chú thích (FIGURE_CAPTION_CANDIDATE) và chữ trong hình (HAS_FIGURE_TEXT)
    originals = {l["chunk_id"]: l for l in tree["leaves"]}
    knowledge = tree.get("knowledge_graph", {})
    entities = {e["key"]: e for e in knowledge.get("entities", [])}
    entity_nodes = _entity_nodes(entities, leaf_ids, originals, node, edge)
    # [TRÍCH XUẤT HỢP ĐỒNG 119] node thực thể (GLiNER2), cạnh MENTIONS từ đoạn tới thực thể
    _look_alike_edges(tree, entity_nodes, edge)
    # [TRÍCH XUẤT HỢP ĐỒNG 120] SAME_AS_UNCERTAIN: hai tên gần giống mà chưa chắc là một
    _source_relation_edges(knowledge, entities, leaf_ids, edge)
    # [TRÍCH XUẤT HỢP ĐỒNG 121] REFERENCES: tham chiếu GLiNER2 tìm được, như "xem Bảng 1", "Điều 5"
    _related_passage_edges(tree, edge)
    # [TRÍCH XUẤT HỢP ĐỒNG 122] RELATED_PASSAGE: các đoạn có nội dung liên quan
    append_layout_edges(tree, node, edge)
    # [TRÍCH XUẤT HỢP ĐỒNG 123] khối chữ, ảnh trang, bảng - hàng - ô; NEXT theo thứ tự đọc; LEFT_OF, ABOVE, NEAR theo vị trí
    edges = compact_relations(edges)
    # [TRÍCH XUẤT HỢP ĐỒNG 124] bỏ cạnh thừa
    contract = tree.get("contract_clauses") or {}
    if contract.get("status") == "complete" and contract.get(
        "source_fingerprint"
    ) == tree.get("source_fingerprint"):
        _clause_nodes(contract, node_ids, leaf_ids, originals, scope["key"], nodes, edges, node)
        # [TRÍCH XUẤT HỢP ĐỒNG 125] node điều khoản, cạnh HAS_CLAUSE và CONTAINS tới các đoạn. Xong thì quay lại sync_graph
    return scope, nodes, edges


# ========================================================================================
# LUỒNG 2, bước 5: ghi đồ thị vào Neo4j
# ========================================================================================


# Được gọi bởi: sync_graph
def _identity_scope(identity):
    """Ghi lại rằng thực thể trùng tên đã được xử lý.

    Scope fields recording that entity identities were resolved before publication."""
    return dict(
        identity_prepared=True,
        entity_compacted=True,
        entity_resolution_result=json.dumps(
            {
                k: identity[k]
                for k in (
                    "schema",
                    "status",
                    "model",
                    "revision",
                    "mentions",
                    "linked",
                    "unresolved",
                    "canonical_entities",
                )
            },
            ensure_ascii=False,
        ),
    )


# Được gọi bởi: sync_graph
def _publish_snapshot(scope, nodes, edges):
    """Ghi đồ thị vào Neo4j, thử tối đa 3 lần khi mất kết nối."""
    from neo4j.exceptions import ServiceUnavailable, SessionExpired, TransientError  # lazy: optional driver

    for attempt in range(3):
        try:
            repository.replace_snapshot(scope, nodes, edges)
            # [TRÍCH XUẤT HỢP ĐỒNG 127] ghi một lần, lỗi kết nối thì thử lại tối đa 3 lần. Xong thì quay lại _finalize_graph_stage (layout_service.py)
            break
        except (ServiceUnavailable, SessionExpired, TransientError):
            if attempt == 2:
                raise
            logger.warning(
                "Neo4j graph publication failed temporarily; retry %s/2",
                attempt + 1,
                exc_info=True,
            )
            time.sleep(2**attempt)


# Được gọi bởi: sync_document_graph.Command.handle,
#   contract_pipeline_service.LayoutExtractionService._index_plan_a_collections,
#   contract_pipeline_service.LayoutExtractionService._resume_graph_publication,
#   extraction_service.ClauseExtractService.extract_version,
#   layout_service.PageExtractionSession.finish, layout_service.enrich_entity_graph,
#   layout_service.finish_extraction_batch
def sync_graph(run):
    """Đưa đồ thị của lần trích xuất vào Neo4j và trả về trạng thái."""
    tree = run.structure
    if not getattr(settings, "A3_GRAPH_ENABLED", False):
        return dict(status="disabled")
    if not getattr(settings, "NEO4J_URI", "") or not getattr(settings, "NEO4J_PASSWORD", ""):
        return dict(status="not_configured")
    try:
        if getattr(settings, "A3_KNOWLEDGE_ENABLED", False):
            validate_prepared(tree)
        scope, nodes, edges = projection(run, tree)
        # [TRÍCH XUẤT HỢP ĐỒNG 115] dựng toàn bộ node và cạnh của tài liệu
        identity = tree.get("identity_resolution")
        if tree.get("pregraph_analysis") and identity:
            scope.update(_identity_scope(identity))
        _publish_snapshot(scope, nodes, edges)
        # [TRÍCH XUẤT HỢP ĐỒNG 126] GHI NEO4J: thay đồ thị cũ của tài liệu bằng đồ thị mới
        return dict(
            status="ready",
            fingerprint=scope["fingerprint"],
            nodes=len(nodes),
            edges=len(edges),
            entity_nodes=sum(n.get("category") == "entity" for n in nodes),
            entity_occurrences=len(tree.get("knowledge_graph", {}).get("entities", [])),
            structure_review="not_requested",
        )
    except Exception as exc:
        logger.exception("Neo4j graph publication failed for run %s", getattr(run, "id", None))
        return dict(status="unavailable", error_type=type(exc).__name__)


# Được gọi bởi: sync_document_graph.Command.handle,
#   layout_service.PageExtractionSession._cleanup_and_link
def cleanup_old_run_graphs(run):
    """Xoá đồ thị của các lần trích xuất cũ.

    Only a persisted completed run with a ready graph may retire history."""
    if run.status != "COMPLETED" or run.structure.get("graph_index", {}).get("status") != "ready":
        return dict(status="skipped", deleted_snapshots=0)
    try:
        scope = graph_scope(run, run.structure)
        if run.structure["graph_index"].get("fingerprint") != scope["fingerprint"]:
            return dict(status="skipped_stale_graph", deleted_snapshots=0)
        return dict(status="completed", deleted_snapshots=repository.prune_old_runs(scope))
    except Exception as error:
        # Cleanup failure must not turn a successfully persisted extraction
        # into FAILED. A later successful run can retry the scoped deletion.
        return dict(status="failed", error_type=type(error).__name__)


# ========================================================================================
# LUỒNG 3: đọc đồ thị để trả lời câu hỏi
# ========================================================================================


# Được gọi bởi: _current_edges
def _edge_identity(edge):
    """Khoá nhận diện một cạnh, để so hai cạnh có trùng nhau không."""
    return (
        edge["from_key"],
        edge["to_key"],
        edge["type"],
        edge.get("predicate", ""),
        edge.get("source_leaf_id", ""),
    )


# Được gọi bởi: _context_graph
def _current_edges(stored, edges):
    """Chỉ giữ các cạnh đã lưu còn khớp với dữ liệu hiện tại.

    Current projected edges matching the stored identities, each delivered once."""
    current_edges = {}
    for edge in edges:
        current_edges.setdefault(_edge_identity(edge), []).append(edge)
    accepted = []
    seen = set()
    for stored_edge in stored["edges"]:
        for edge in current_edges.get(_edge_identity(stored_edge), []):
            if stored_edge.get("occurrence_key") and stored_edge["occurrence_key"] != edge.get(
                "occurrence_key"
            ):
                continue
            signature = json.dumps(edge, sort_keys=True, ensure_ascii=False)
            if signature not in seen:
                accepted.append(edge)
                seen.add(signature)
    return accepted


# Được gọi bởi: _source_bindings
def _binding_pairs(edge, node_map):
    """Cặp node mà qua đó một cạnh gắn được với đoạn nguồn.

    (target, origin) node pairs through which an edge passes selected source leaves."""
    a, b, kind = edge["from_key"], edge["to_key"], edge["type"]
    return (
        [(a, b)]
        if kind in {"HAS_EVIDENCE", "CONTAINS"}
        else [(b, a)]
        if kind in {"MENTIONS", "HAS_VISUAL", "EXPLAINS", "HAS_ROW", "HAS_CELL"}
        else [(a, b)]
        if kind == "APPEARS_IN" and node_map[a].get("category") == "visual_object"
        else []
    )


# Được gọi bởi: _context_graph
def _source_bindings(nodes, edges, node_map, selected_ids):
    """Mỗi node ứng với những đoạn nguồn nào.

    Selected source leaves each node stands for, propagated to a fixpoint."""
    bindings = {
        node["key"]: {node["leaf_id"]} & selected_ids
        for node in nodes
        if node.get("category") == "evidence"
    }
    # Bind headings, table cells and image/object context to actual source
    # leaves. CONTAINS propagates up only; root membership never binds all
    # children to the same paragraph.
    while True:
        changed = False
        for edge in edges:
            for target, origin in _binding_pairs(edge, node_map):
                before = len(bindings.setdefault(target, set()))
                bindings[target].update(bindings.get(origin, set()))
                changed |= len(bindings[target]) != before
        if not changed:
            return bindings


# Được gọi bởi: _context_graph
def _context_node(node, alias, sources):
    """Rút gọn một node để đưa vào ngữ cảnh cho LLM."""
    item = dict(
        id=alias,
        kind=node.get("kind") or node["category"],
        label=node.get("title")
        or node.get("name")
        or node.get("text", "")
        or node.get("source_id")
        or node["category"],
        source_leaf_ids=sorted(sources),
        origin=node.get("origin", "source_structure"),
    )
    if node.get("bbox_json"):
        item["bbox"] = json.loads(node["bbox_json"])
    for field in CONTEXT_NODE_FIELDS:
        if field in node:
            item[field] = node[field]
    if node.get("row_index") is not None:
        item["row"] = node["row_index"]
    if node.get("column_index") is not None:
        item["column"] = node["column_index"]
    for field in ("rowspan", "colspan", "header"):
        if node.get(field) is not None:
            item[field] = node[field]
    return item


# Được gọi bởi: _context_graph
def _context_edge(edge, aliases, selected_ids):
    """Rút gọn một cạnh để đưa vào ngữ cảnh cho LLM."""
    item = dict(
        from_id=aliases[edge["from_key"]],
        to_id=aliases[edge["to_key"]],
        type=edge["type"],
        predicate=edge.get("predicate", ""),
        origin=edge.get("origin", "source_structure"),
        review_status=edge.get(
            "review_status",
            "unreviewed"
            if edge["type"] in ("RELATED", "EXPLAINS", *SEMANTIC_EDGE_TYPES)
            else "source_extracted",
        ),
        source_leaf_ids=[edge["source_leaf_id"]]
        if edge.get("source_leaf_id") in selected_ids
        else [],
    )
    target = edge.get("target_source_leaf_id")
    if target in selected_ids and target not in item["source_leaf_ids"]:
        item["source_leaf_ids"].append(target)
    for field in CONTEXT_EDGE_FIELDS:
        if edge.get(field) or field in CONTEXT_ZERO_FIELDS and edge.get(field) is not None:
            item[field] = edge[field]
    return item


# Được gọi bởi: read_context_graph
def _context_graph(run, tree, scope, selected_ids, seed_leaf_ids):
    """Phần đồ thị quanh các đoạn đã chọn, dùng làm ngữ cảnh khi trả lời."""
    stored = repository.context_edges(scope, sorted(selected_ids), seed_ids=seed_leaf_ids)
    _, nodes, edges = projection(run, tree)
    accepted = _current_edges(stored, edges)
    node_map = {node["key"]: node for node in nodes}
    bindings = _source_bindings(nodes, edges, node_map, selected_ids)
    keys = sorted(
        {
            edge[side]
            for edge in accepted
            for side in ("from_key", "to_key")
            if bindings.get(edge[side])
        }
        | {
            key
            for key, node in node_map.items()
            if node.get("category") == "evidence" and bindings.get(key)
        }
    )
    aliases = {key: f"v{run.version_id}:n{i}" for i, key in enumerate(keys, 1)}
    result_nodes = [_context_node(node_map[key], aliases[key], bindings[key]) for key in keys]
    result_edges = [
        _context_edge(edge, aliases, selected_ids)
        for edge in accepted
        if edge["from_key"] in aliases and edge["to_key"] in aliases
    ]
    return dict(
        state="ready",
        version_id=run.version_id,
        run_id=run.pk,
        retrieved_edges=len(stored["edges"]),
        delivered_edges=len(result_edges),
        delivered_nodes=len(result_nodes),
        seed_leaf_ids=seed_leaf_ids,
        context_scope="direct_seed_relations_and_source_paths",
        nodes=result_nodes,
        edges=result_edges,
        omitted_edges=len(stored["edges"]) - len(result_edges),
        partial=stored["truncated"] or len(result_edges) < len(stored["edges"]),
        policy="source_bound_graph_context_not_verified_semantic_truth",
    )


# Được gọi bởi: contract_pipeline_service.expand_retrieval_context, pilot_freeze.production_pods
def read_context_graph(run, tree, selected, seed_ids=None):
    """Lấy quan hệ đồ thị cho các đoạn đã chọn, nội dung lấy từ PostgreSQL.

    Hydrate stored edge identities from current A3 data, never Neo4j text."""
    empty = dict(state="not_indexed", nodes=[], edges=[], partial=False)
    if (
        not getattr(settings, "A3_GRAPH_ENABLED", False)
        or tree.get("graph_index", {}).get("status") != "ready"
    ):
        return empty
    try:
        scope = graph_scope(run, tree)
        if tree["graph_index"].get("fingerprint") != scope["fingerprint"]:
            return dict(empty, state="stale")
        selected_ids = {leaf["chunk_id"] for leaf in selected}
        if not selected_ids:
            return dict(empty, state="empty")
        seed_leaf_ids = sorted(selected_ids if seed_ids is None else selected_ids & set(seed_ids))
        return _context_graph(run, tree, scope, selected_ids, seed_leaf_ids)
    except Exception as error:
        return dict(empty, state="unavailable", error_type=type(error).__name__)


# Được gọi bởi: expand_graph
def _same_scope(seed, leaf):
    """Đoạn nằm cùng mục với đoạn gốc, hoặc ở mục cha ngay trên."""
    own, other = seed["heading_path"], leaf["heading_path"]
    return other == own or bool(other) and other == own[:-1]


# Được gọi bởi: contract_pipeline_service.expand_retrieval_context
def expand_graph(run, tree, seeds):
    """Tìm thêm các đoạn lân cận qua đồ thị.

    Rehydrate current authorized leaves; never trust graph text as evidence."""
    status = tree.get("graph_index", {}).get("status", "not_indexed")
    if not getattr(settings, "A3_GRAPH_ENABLED", False) or status != "ready" or not seeds:
        return tree, dict(state=status, candidates=0)
    try:
        scope = graph_scope(run, tree)
        if tree["graph_index"].get("fingerprint") != scope["fingerprint"]:
            return tree, dict(state="stale", candidates=0)
        rows = repository.neighbors(scope, [s["chunk_id"] for s in seeds])
        allowed = {leaf["chunk_id"] for leaf in tree["leaves"]}
        seed_ids = {s["chunk_id"] for s in seeds}
        by_seed = {seed: [] for seed in seed_ids}
        reasons = {}
        seed_reasons = {}
        for row in rows:
            seed, target = row.get("seed_id"), row.get("leaf_id")
            if seed not in by_seed or target not in allowed:
                continue
            if target not in by_seed[seed]:
                by_seed[seed].append(target)
            why = row.get("reason", "source_relation")
            reasons.setdefault(target, set()).add(why)
            seed_reasons.setdefault(seed, {}).setdefault(target, set()).add(why)
        similarity_only = {target for target, why in reasons.items() if why <= QUERY_GATED_REASONS}
        reference_only = {
            target for target, why in reasons.items() if why == {"described_reference"}
        }
        related = {target for targets in by_seed.values() for target in targets}
        by_id = {leaf["chunk_id"]: leaf for leaf in tree["leaves"]}
        other_section = {
            target
            for target, why in reasons.items()
            if "contained_structure_relation" in why
            and why <= SECTION_GATED_REASONS
            and not any(
                _same_scope(by_id[seed], by_id[target])
                for seed, targets in by_seed.items()
                if target in targets
            )
        }
        leaves = [
            dict(
                leaf,
                graph_related_chunk_ids=by_seed[leaf["chunk_id"]],
                graph_relation_reasons={
                    target: sorted(why)
                    for target, why in seed_reasons.get(leaf["chunk_id"], {}).items()
                },
                graph_similarity_only_chunk_ids=sorted(
                    similarity_only & set(by_seed[leaf["chunk_id"]])
                ),
                graph_other_section_chunk_ids=sorted(other_section & set(by_seed[leaf["chunk_id"]])),
                graph_described_reference_chunk_ids=sorted(
                    reference_only & set(by_seed[leaf["chunk_id"]])
                ),
            )
            if leaf["chunk_id"] in by_seed
            else leaf
            for leaf in tree["leaves"]
        ]
        return dict(tree, leaves=leaves), dict(
            state="ready",
            candidates=len(related),
            seed_neighbors=by_seed,
            unreviewed_relations_retrieval_only=True,
        )
    except Exception as exc:
        return tree, dict(state="unavailable", candidates=0, error_type=type(exc).__name__)


# ========================================================================================
# LUỒNG 4: dữ liệu đồ thị, cây mục, trang cho giao diện
# ========================================================================================


# Được gọi bởi: _describe_node
def source_text(node, leaves):
    """Chữ mà một node đại diện, đọc từ PostgreSQL.

    The words a graph node stands for, from the extraction in PostgreSQL: the graph store keeps ids, not text."""
    if node.get("category") == "evidence" and node.get("leaf_id") in leaves:
        return leaves[node["leaf_id"]].get("text", "")
    leaf = leaves.get(node.get("table_leaf_id"))
    if node.get("category") == "table_cell" and leaf:
        metadata = leaf.get("structure_metadata") or {}
        for cell in metadata.get("table_cells") or []:
            if cell.get("row") == node.get("row_index") and cell.get("column") == node.get(
                "column_index"
            ):
                return str(cell.get("text") or "")
        rows = metadata.get("table_rows")
        if not rows and isinstance(metadata.get("table_values"), list):
            rows = [metadata["table_values"]]
        rows = rows if isinstance(rows, list) else []
        row = 0 if len(rows) == 1 else (node.get("row_index") or 0) - 1
        column = (node.get("column_index") or 0) - 1
        if 0 <= row < len(rows) and isinstance(rows[row], list) and 0 <= column < len(rows[row]):
            return str(rows[row][column] or "")
    return node.get("text", "")


# Được gọi bởi: graph_payload
def _check_graph_request(page, relation, offset, focus):
    """Kiểm tra tham số khi xem đồ thị trên giao diện."""
    if focus and (not isinstance(focus, str) or len(focus) > 256):
        raise ValueError("Node graph không hợp lệ.")
    if relation not in ("structure", "all", *RELATIONS):
        raise ValueError("Loại quan hệ không hợp lệ.")
    if page and (not str(page).isdecimal() or int(page) < 1):
        raise ValueError("Trang graph không hợp lệ.")
    if not str(offset).isdecimal() or int(offset) > 100000:
        raise ValueError("Vị trí graph không hợp lệ.")


# Được gọi bởi: graph_payload
def _stored_graph(run, relation, page, offset, focus):
    """Đọc một phần đồ thị đã lưu trong Neo4j."""
    result = dict(
        status="not_indexed",
        nodes=[],
        edges=[],
        counts={},
        total_nodes=0,
        total_edges=0,
        matched_edges=0,
        offset=int(offset),
        limit=60,
    )
    if (
        run
        and (run.structure or {}).get("source_fingerprint")
        and (run.structure or {}).get("graph_index", {}).get("status") == "ready"
    ):
        try:
            kinds = (
                STRUCTURAL
                if relation == "structure"
                else RELATIONS
                if relation == "all"
                else (relation,)
            )
            result = document_graph_repository.visualization(
                graph_scope(run, run.structure), kinds, page, int(offset), focus=focus or None
            )
        except Exception:
            logger.exception("Unable to read AI Extract graph snapshot for run %s", run.pk)
            result["status"] = "unavailable"
    return result


# Được gọi bởi: _describe_node, graph_payload
def _source_url(contract_id, version_id, page_number, source_id=""):
    """Đường dẫn mở đúng trang và khối chữ nguồn."""
    if not page_number:
        return ""
    url = f"/ai-extract/contracts/{contract_id}/pages/{page_number}/?version_id={version_id}"
    return url + ("#block-" + source_id.split(":", 1)[1] if source_id.startswith("block:") else "")


# Được gọi bởi: graph_payload
def _block_source_ids(nodes):
    """Mã khối chữ gốc của từng node.

    {node key: numeric extraction-block id} for nodes standing for a stored block."""
    source_ids = {}
    for node in nodes:
        source = node.get("source_id", "")
        if node.get("category") == "layout_block" and ":block:" in node["key"]:
            source = "block:" + node["key"].rsplit(":block:", 1)[1]
        if source.startswith("block:") and source.split(":", 1)[1].isdecimal():
            source_ids[node["key"]] = source.split(":", 1)[1]
    return source_ids


# Được gọi bởi: graph_payload
def _describe_node(node, leaves, original, contract_id, version_id):
    """Điền chữ, nhãn và link nguồn cho node hiển thị.

    Fill text, label and source link of a visualization node from PostgreSQL."""
    node["text"] = source_text(node, leaves)
    node["label"] = (
        node.get("title")
        or node.get("name")
        or node.get("text")
        or ("Trang " + str(node["page_number"]) if node.get("category") == "source_image" else "")
        or (f"Hàng {node['row_index']}" if node.get("category") == "table_row" else "")
        or node.get("kind")
        or node.get("category")
        or "Node"
    )
    node["source_url"] = _source_url(
        contract_id, version_id, node.get("page_number"), node.get("source_id", "")
    )
    node["text"] = node["text"][:1800]
    if original:
        node["source_id"] = "block:" + str(original["id"])
        node["block_order"] = original["block_order"]
        node["page_number"] = original["page__page_number"]
        if node["category"] == "layout_block":
            node["text"] = original["text"][:1800]
        kind = (
            LAYOUT_KIND_NAMES.get(node.get("kind"), node.get("kind", ""))
            if node["category"] == "layout_block"
            else "Đoạn nguồn"
        )
        node["display_label"] = f"P{node['page_number']} · #{node['block_order']} · {kind}"
        node["preview"] = " ".join(node["text"].split())[:80] or "Vùng không có chữ"
        node["label"] = node["display_label"] + " — " + node["preview"]
        node["source_url"] = _source_url(
            contract_id, version_id, node["page_number"], node["source_id"]
        )


# Được gọi bởi: layout_service.inspect_page
def graph_payload(
    run, contract_id, version_id, page=None, relation="structure", offset=0, focus=None
):
    """Dữ liệu đồ thị cho giao diện, kèm link về trang nguồn."""
    _check_graph_request(page, relation, offset, focus)
    page = int(page) if page else None
    result = _stored_graph(run, relation, page, offset, focus)
    leaves = (
        {leaf["chunk_id"]: leaf for leaf in (run.structure or {}).get("leaves", [])} if run else {}
    )
    source_ids = _block_source_ids(result["nodes"])
    originals = layout_repository.graph_source_blocks(run, set(source_ids.values())) if run else {}
    for node in result["nodes"]:
        _describe_node(
            node, leaves, originals.get(source_ids.get(node["key"])), contract_id, version_id
        )
    for edge in result["edges"]:
        leaf = leaves.get(edge.get("source_leaf_id"), {})
        edge["source_url"] = _source_url(
            contract_id, version_id, leaf.get("page_number"), leaf.get("source_chunk_id", "")
        )
    # Table keys encode the source page when the node has no page property.
    # This is a navigation link only, not a new model observation.
    for node in result["nodes"]:
        if not node["source_url"] and ":layout-table:" in node["key"]:
            stored_page = node["key"].split(":layout-table:", 1)[1].split(":", 1)[0]
            if stored_page.isdecimal():
                node["source_url"] = _source_url(contract_id, version_id, int(stored_page))
    result.update(
        page=page,
        relation=relation,
        focus_key=focus or "",
        run_id=run.pk if run else None,
        version_id=version_id,
        relation_options=RELATIONS,
        previous_offset=max(0, result["offset"] - result["limit"]),
        next_offset=result["offset"] + len(result["edges"]),
        has_next=result["offset"] + len(result["edges"]) < result["matched_edges"],
    )
    return result


# Được gọi bởi: contract_search_service.search_contract
def tree_payload(tree, contract_id, version_id):
    """Dữ liệu cây mục cho giao diện."""
    nodes = [
        dict(
            id=n["id"],
            parent_id=n.get("parent_id"),
            kind=n.get("kind"),
            title=n.get("title", ""),
            origin=n.get("structure_source", ""),
            level=n.get("level"),
            hierarchy_status=n.get("hierarchy_status"),
            hierarchy_level_status=n.get("hierarchy_level_status"),
        )
        for n in tree.get("nodes", [])
    ]
    leaves = []
    for leaf in tree.get("leaves", []):
        page = leaf.get("page_number")
        source = str(leaf.get("source_chunk_id", ""))
        url = (
            reverse("ai_extract_page", args=[contract_id, page]) + f"?version_id={version_id}"
            if page
            else ""
        )
        if source.startswith("block:"):
            url += "#block-" + source.split(":", 1)[1]
        leaves.append(
            dict(
                id=leaf["chunk_id"],
                node_id=leaf["node_id"],
                source_id=source,
                page=page,
                text=leaf.get("text", "")[:600],
                text_is_preview=len(leaf.get("text", "")) > 600,
                source_url=url,
            )
        )
    knowledge = tree.get("knowledge_graph", {})
    entities = {e["key"]: e for e in knowledge.get("entities", [])}
    relations = [
        dict(
            predicate=r["predicate"],
            quote=r["quote"],
            source_id=r["source_id"],
            polarity=r.get("polarity", "unspecified"),
            modality=r.get("modality", "unspecified"),
            condition_quotes=r.get("condition_quotes", []),
            review_status=r.get("review_status", "unreviewed"),
            from_name=entities.get(r["from_key"], {}).get("name", ""),
            to_name=entities.get(r["to_key"], {}).get("name", ""),
        )
        for r in knowledge.get("relations", [])[:100]
    ]
    return dict(
        nodes=nodes,
        leaves=leaves,
        reading_streams=tree.get("reading_streams", []),
        reading_policy=tree.get("reading_policy"),
        status=tree.get("structure_status", "unavailable"),
        graph_index=tree.get("graph_index", {"status": "not_indexed"}),
        visual_analysis=dict(
            status=tree.get("visual_graph", {}).get("status", "not_analyzed"),
            object_count=len(tree.get("visual_graph", {}).get("objects", [])),
            relation_count=len(tree.get("visual_graph", {}).get("relations", [])),
        ),
        knowledge=dict(
            status=knowledge.get("status", "not_analyzed"),
            relations=relations,
            source_relations=knowledge.get("source_relations", [])[:100],
            entity_count=len(entities),
            relation_count=len(knowledge.get("relations", [])),
        ),
        analysis={k: v for k, v in tree.get("analysis", {}).items() if k != "visual_pages"},
    )


# Được gọi bởi: page_payload
def _page_block(block, page_blocks, region_blocks, tree, nodes):
    """Dữ liệu một khối chữ trên trang cho giao diện."""
    leaves = [
        leaf for leaf in tree.get("leaves", []) if leaf.get("source_chunk_id") == f"block:{block.pk}"
    ]
    metadata = block.structure_metadata or {}
    return dict(
        id=f"block-{block.pk}",
        bbox=block.bbox,
        text=block.text or "",
        kind=block.layout_type,
        visual_ocr_status=metadata.get("visual_ocr_status", ""),
        visual_text_regions=metadata.get("visual_text_regions", []),
        parent_block_id=region_blocks.get(metadata.get("surya_parent_region_id")),
        child_block_ids=[
            f"block-{b.pk}"
            for b in page_blocks
            if metadata.get("surya_region_id")
            and (b.structure_metadata or {}).get("surya_parent_region_id")
            == metadata["surya_region_id"]
        ],
        ocr_status=metadata.get("ocr_status", ""),
        classified=bool(leaves)
        and all(
            nodes.get(l["node_id"], {}).get("structure_source")
            not in {None, "", "unclassified_source"}
            for l in leaves
        ),
        units=[
            dict(
                id=l["chunk_id"],
                headings=l.get("heading_path", []),
                origin=nodes.get(l["node_id"], {}).get("structure_source", "unavailable"),
                granite=nodes.get(l["node_id"], {}).get("model_evidence"),
            )
            for l in leaves
        ],
    )


# Được gọi bởi: layout_service.inspect_page
def page_payload(run, page):
    """Dữ liệu một trang cho màn hình Page Inspector."""
    tree = run.structure or {}
    nodes = {n["id"]: n for n in tree.get("nodes", [])}
    page_blocks = layout_repository.page_blocks(page)
    region_blocks = {
        (b.structure_metadata or {}).get("surya_region_id"): f"block-{b.pk}"
        for b in page_blocks
        if (b.structure_metadata or {}).get("surya_region_id")
    }
    blocks = [_page_block(block, page_blocks, region_blocks, tree, nodes) for block in page_blocks]
    visual = tree.get("visual_graph", {})
    return dict(
        blocks=blocks,
        observations=[],
        has_page_image=bool(page.image_path),
        structure_provider=tree.get("analysis", {}).get("provider", "source"),
        visual=dict(
            status=visual.get("status", "not_analyzed"),
            objects=[],
            relations=[],
            text_links=[],
        ),
        status=tree.get("structure_status", "unavailable"),
    )
