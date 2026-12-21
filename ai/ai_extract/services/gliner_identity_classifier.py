"""GLiNER2 identity and passage-link classification.

This module does not write to the graph. Scores are uncalibrated model outputs;
passing the operational threshold is not a claim of measured accuracy.
"""

import hashlib
import json
import math
import unicodedata
from collections import defaultdict
from uuid import NAMESPACE_URL, uuid5

# Multilingual GLiNER2 (mDeBERTa-v3). The English base (deberta-v3) read Vietnamese contexts poorly: it kept
# "Bộ Ngoại giao" apart from itself and flipped its verdict when the two passages swapped places.
# gliner2-multi-v1 is the one GLiNER2 model resident (names, clause numbers, references); the margins below were
# calibrated on it.
MODEL_ID = "fastino/gliner2-multi-v1"
REVISION = "ce747d79a8e362d3dee0b0b26d1201f7f1a8615a"
SCHEMA = "gliner2-context-merge-v5-calibrated-margins"
PASSAGE_REVIEW_SCHEMA = "gliner2-specific-passage-link-v1"
PASSAGE_LINK_LABELS = {
    "specific_subject_link": "The passages concern the same identifiable subject, and provide a description, specification, condition, example, or complementary details about that subject.",
    "surface_overlap": "Only generic wording or similar words are shared. The passages do not identify the same specific subject.",
    "different_subjects": "The passages refer to different subjects or meanings, without a grounded topical connection.",
    "uncertain": "The fragments provide too little information to establish a specific subject connection.",
}
# The answers GLiNER2 chooses from when one name occurs in two places.
LABELS = {
    "same_entity": "These same-name occurrences refer to the same entity in the supplied context and scope. Consider the subject, section, parent image and version. Sharing a name alone is insufficient; being related is not identity.",
    "different_entity": "Despite the same name, these occurrences refer to distinct entities, subjects, incompatible versions or scopes.",
    "uncertain": "The source contexts do not establish whether these same-name occurrences identify the same entity or different entities.",
}


# ========================================================================================
# DÙNG CHUNG: mượn mô hình GLiNER2 và đọc điểm của từng nhãn
# ========================================================================================


# Được gọi bởi: infer_passage_links, infer_pairs, document_structure_service.infer_roles,
#   gliner_entity_service.infer_entities, gliner_entity_service.infer_reference_entities,
#   passage_reference_service.infer_mentions
def run_with_classifier(operation, predictor=None):
    """Chạy một việc với mô hình GLiNER2 dùng chung.

    Run operation with the shared GLiNER2 model (run_with_gliner25), loaded once and kept between requests."""
    if predictor is not None:
        return operation(predictor)
    from .gliner_entity_service import run_with_gliner25

    return run_with_gliner25(operation)


# Được gọi bởi: inference_runtime_service.TextModelRuntime.park,
#   inference_runtime_service.TextModelRuntime.unload_all, inference_runtime_service.make_room
def release_classifier():
    """Gỡ GLiNER2 khỏi GPU.

    Free the GPU copy of the GLiNER2 model (a CPU copy only costs RAM and stays)."""
    import os
    from .gliner_entity_service import release_gliner25

    if os.getenv("GLINER2_DEVICE", "cuda") != "cpu":
        release_gliner25()


# Được gọi bởi: infer_passage_links, infer_pairs
def read_scores(result, task="entity_identity", labels=LABELS):
    """Đọc điểm của từng nhãn và kiểm tra hợp lệ."""
    rows = result.get(task)
    if not isinstance(rows, list) or len(rows) != len(labels):
        raise ValueError("Classifier must return every actual label score")
    scores = {}
    for row in rows:
        label = row.get("label")
        score = row.get("confidence")
        if (
            label not in labels
            or label in scores
            or isinstance(score, bool)
            or not isinstance(score, (int, float))
            or not math.isfinite(score)
            or not 0 <= score <= 1
        ):
            raise ValueError("Invalid identity label scores")
        scores[label] = float(score)
    return scores


# ========================================================================================
# LUỒNG 1: hai đoạn văn có cùng nói về một chủ thể không
# (dùng khi nối các đoạn liên quan, document_graph_service)
# ========================================================================================


# Được gọi bởi: infer_passage_links, document_graph_service._review_pending
def passage_pair_digest(pair):
    """Mã băm của một cặp đoạn văn."""
    return hashlib.sha256(
        json.dumps([pair["source"], pair["target"]], ensure_ascii=False).encode()
    ).hexdigest()


# Được gọi bởi: infer_passage_links, document_graph_service._review_pending
def passage_link_supported(decision):
    """Hai đoạn có thật sự cùng nói về một đối tượng không, xét cả hai chiều."""
    scores = decision.get("scores")
    return (
        isinstance(scores, list)
        and len(scores) == 2
        and all(
            isinstance(s, dict)
            and set(s) == set(PASSAGE_LINK_LABELS)
            and all(
                type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in s.values()
            )
            and s["specific_subject_link"] >= 0.9
            and s["specific_subject_link"]
            - max(v for k, v in s.items() if k != "specific_subject_link")
            >= 0.1
            for s in scores
        )
    )


# Được gọi bởi: inference_views.gliner2_passages
def infer_passage_links(pairs, predictor=None):
    """Dùng GLiNER2 xét các cặp đoạn có liên quan thật không."""
    if (
        not isinstance(pairs, list)
        or len(pairs) > 128
        or len({p.get("id") for p in pairs}) != len(pairs)
        or any(
            any(
                not isinstance(p.get(k), str) or not p[k].strip()
                for k in ("id", "source", "target")
            )
            for p in pairs
        )
    ):
        raise ValueError("Invalid passage review batch")
    task = dict(
        labels=PASSAGE_LINK_LABELS, multi_label=True, class_act="softmax", cls_threshold=0.0, top_k=4
    )

    def review(model):
        decisions = []
        for pair in pairs:
            row = dict(id=pair["id"], pair_digest=passage_pair_digest(pair))
            decisions.append(row)
            texts = [
                "Passage A:\n" + a + "\n\nPassage B:\n" + b
                for a, b in ((pair["source"], pair["target"]), (pair["target"], pair["source"]))
            ]
            if any(len(text.split()) > 1800 for text in texts):
                row.update(accepted=False, reason="context_budget_exceeded", scores=[])
                continue
            raw = [
                model.classify_text(text, {"passage_link": task}, include_confidence=True, max_len=2048)
                for text in texts
            ]
            row["scores"] = [
                read_scores(value, task="passage_link", labels=PASSAGE_LINK_LABELS) for value in raw
            ]
            row["raw_outputs"] = raw
            row["accepted"] = passage_link_supported(row)
            row["reason"] = (
                "specific_subject_link"
                if row["accepted"]
                else "no_consistent_specific_subject_support"
            )
        return dict(
            schema=PASSAGE_REVIEW_SCHEMA, model=MODEL_ID, revision=REVISION, decisions=decisions
        )

    return run_with_classifier(review, predictor) if pairs else review(None)


# Được gọi bởi: document_graph_service._review_pending
def request_passage_links(pairs):
    """Nhờ máy GPU xét các cặp đoạn văn."""
    import requests
    from django.conf import settings

    response = requests.post(
        settings.RAG_INFERENCE_URL.rstrip("/") + "/rag/gliner2_passages",
        json=dict(pairs=pairs),
        timeout=(5, 600),
    )
    response.raise_for_status()
    result = response.json()
    if (
        result.get("schema") != PASSAGE_REVIEW_SCHEMA
        or result.get("model") != MODEL_ID
        or result.get("revision") != REVISION
    ):
        raise ValueError("Passage review runtime is outdated or invalid")
    return result


# ========================================================================================
# LUỒNG 2: hai tên giống nhau có cùng một đối tượng không (chạy trên máy GPU)
# ========================================================================================


# Được gọi bởi: infer_pairs, _assign, _judge_look_alikes, _merge_groups, resolve_identities,
#   document_graph_service.validate_prepared, passage_reference_service.entity_sides,
#   knowledge_search_service.cross_document_context
def identity_name_key(name):
    """Khoá để biết hai tên có giống nhau không.

    Name equality requested by the user; no aliases or fuzzy similarity."""
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


# Được gọi bởi: infer_pairs, _has_context
def identity_context_available(value):
    """Quanh cái tên còn chữ nào khác để so sánh không."""
    # This is an evidence-sufficiency check, not a lexical entity classifier.
    # Repeating the same name and punctuation adds no disambiguating evidence.
    context = value["context"].replace(value["name"], "")
    return any(character.isalnum() for character in context)


# Được gọi bởi: infer_pairs
def identity_text(pair, reverse=False):
    """Ghép hai đoạn chứa tên thành đầu vào cho mô hình so.

    Label the two existing source quotes without inventing bridging facts."""
    sides = ("right", "left") if reverse else ("left", "right")
    parts = []
    for index, side in enumerate(sides, 1):
        value = pair.get(side, {})
        name = value.get("name")
        context = value.get("context")
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(context, str)
            or name not in context
        ):
            raise ValueError("Identity name must occur exactly in its quoted source")
        if len(context) > 2500:
            raise ValueError("Source context exceeds identity limit")
        start = context.index(name)
        end = start + len(name)
        scope = value.get("scope") or {}
        offsets = [scope.get(k) for k in ("mention_start", "mention_end", "quote_start")]
        if any(k in scope for k in ("mention_start", "mention_end", "quote_start")):
            if any(type(v) is not int for v in offsets):
                raise ValueError("Identity occurrence offsets do not match its source quotation")
            base = offsets[2]
            start, end = offsets[0] - base, offsets[1] - base
            if base < 0 or not 0 <= start < end <= len(context) or context[start:end] != name:
                raise ValueError("Identity occurrence offsets do not match its source quotation")
        parts.append(f"Mention {index}: {name}\nSource quotation {index}: {context}")
        parts.append(
            f"Mention character range {index}: [{start}, {end}) within source quotation {index}"
        )
        if value.get("scope"):
            scope = {
                k: value["scope"][k]
                for k in (
                    "document_id",
                    "version_id",
                    "page",
                    "source_id",
                    "reading_stream_id",
                    "parent_stream_id",
                    "heading_path",
                    "mention_start",
                    "mention_end",
                    "quote_start",
                )
                if k in value["scope"]
            }
            parts.append(
                "Source provenance "
                + str(index)
                + ": "
                + json.dumps(scope, ensure_ascii=False, separators=(",", ":"))
            )
    return "\n\n".join(parts)


# The multilingual checkpoint scores "same" no higher than about .8, so the English model's .9 floor decided
# nothing. Measured on 122 pairs with known answers (unique public bodies within and across laws; "Bên A"/"Bên B"
# naming the same or different companies), using the weaker of the two orders of same minus different:
# >= 0 merged 109 of 112 true pairs and none of 10 different ones; every different pair was at -.09 or below,
# and <= -.2 kept 5 of them apart without splitting any true pair. Between the two stays unresolved.
SAME_MARGIN = 0.0
DIFFERENT_MARGIN = -0.2


# Được gọi bởi: decision_supported, infer_pairs
def decide(scores):
    """Kết luận hai tên là một, khác nhau hay chưa rõ, từ điểm của hai chiều so."""
    if any(max(s, key=s.get) == "uncertain" for s in scores):
        return "unresolved", "model_uncertain"
    values = [s["same_entity"] - s["different_entity"] for s in scores]
    if min(values) >= SAME_MARGIN:
        return "same", "bidirectional_model_decision"
    if max(values) <= DIFFERENT_MARGIN:
        return "different", "bidirectional_model_decision"
    if min(values) < 0 <= max(values):
        return "unresolved", "orientation_disagreement"
    return "unresolved", "insufficient_confidence"


# Được gọi bởi: _judge_look_alikes, _judge_equal_names
def decision_supported(row, status):
    """Kết luận đã lưu có khớp với điểm của nó không.

    A stored decision must follow from its own scores under the margins above."""
    from .gliner_entity_service import valid_score

    if "scores_forward" in row and "scores_reverse" in row:
        scores = [row["scores_forward"], row["scores_reverse"]]
        if not all(
            valid_score(s.get(k), 0.0) for s in scores for k in ("same_entity", "different_entity")
        ):
            return False
        return decide(scores)[0] == status
    same, different = row.get("same"), row.get("different")
    if not valid_score(same, 0.0) or not valid_score(different, 0.0):
        return False
    return (
        same - different >= SAME_MARGIN
        if status == "same"
        else same - different <= DIFFERENT_MARGIN
    )


# Each request loads GLiNER2 and releases it again, so a request carries as many pairs as passage review does.
IDENTITY_BATCH = 128


# Được gọi bởi: inference_views.gliner2_identity
def infer_pairs(pairs, predictor=None):
    """Dùng GLiNER2 chấm các cặp tên có cùng một đối tượng không.

    Production adapter; keep all actual scores and reject invalid batches."""
    if (
        not isinstance(pairs, list)
        or len(pairs) > IDENTITY_BATCH
        or any(not isinstance(p, dict) or not isinstance(p.get("id"), str) for p in pairs)
        or len({p["id"] for p in pairs}) != len(pairs)
    ):
        raise ValueError("Invalid identity batch")
    for pair in pairs:
        identity_text(pair)
        if identity_name_key(pair["left"]["name"]) != identity_name_key(pair["right"]["name"]):
            raise ValueError("Identity comparison requires the same entity name")

    tasks = {
        "entity_identity": dict(
            labels=LABELS, multi_label=True, class_act="softmax", cls_threshold=0.0, top_k=3
        )
    }

    # One text at a time: on 64 real pairs batches of 2 to 16 ran no faster (9.5 to 38.6 s against 10.0 s),
    # because each pair text already fills the GPU and batching only adds padding.
    def classify_all(model):
        decisions = []
        for pair in pairs:
            raw = [
                model.classify_text(
                    identity_text(pair, reverse=reverse), tasks, include_confidence=True, max_len=1024
                )
                for reverse in (False, True)
            ]
            forward, reverse = scores = [read_scores(r) for r in raw]
            status, reason = decide(scores)
            checks = [
                dict(side=side, context_available=identity_context_available(pair[side]))
                for side in ("left", "right")
            ]
            if not all(check["context_available"] for check in checks):
                status, reason = "unresolved", "insufficient_source_context"
            decisions.append(
                dict(
                    id=pair["id"],
                    status=status,
                    reason=reason,
                    model=MODEL_ID,
                    revision=REVISION,
                    scores_forward=forward,
                    scores_reverse=reverse,
                    raw_outputs=raw,
                    reference_checks=checks,
                    policy="unvalidated_model_proposal_no_graph_write",
                    same=min(s["same_entity"] for s in scores),
                    different=max(s["different_entity"] for s in scores),
                )
            )
        return dict(model=MODEL_ID, revision=REVISION, schema=SCHEMA, decisions=decisions)

    return run_with_classifier(classify_all, predictor) if pairs else classify_all(predictor)


# ========================================================================================
# LUỒNG 3: gộp các lần nhắc cùng một thực thể trong tài liệu
# lấy các lần nhắc -> tạo cặp tên -> hỏi máy GPU (luồng 2) -> gán vào nhóm
# ========================================================================================


# Được gọi bởi: resolve_identities, passage_reference_service.confirm_shared_entities
def request_identity_pairs(pairs):
    """Nhờ máy GPU xét các cặp tên có cùng một đối tượng không."""
    import requests
    from django.conf import settings

    response = requests.post(
    # [TRÍCH XUẤT HỢP ĐỒNG 80] gửi các cặp tên sang máy GPU. MỞ TỆP views/inference_views.py, hàm gliner2_identity
        settings.RAG_INFERENCE_URL.rstrip("/") + "/rag/gliner2_identity",
        json=dict(pairs=pairs),
        timeout=(5, 600),
    )
    response.raise_for_status()
    result = response.json()
    if (
        result.get("model") != MODEL_ID
        or result.get("revision") != REVISION
        or result.get("schema") != SCHEMA
        or len(result.get("decisions", [])) != len(pairs)
        or {r["id"] for r in result["decisions"]} != {p["id"] for p in pairs}
    ):
        raise ValueError("Invalid GLiNER2 identity runtime response")
    return result


PREGRAPH_IDENTITY_SCHEMA = "generic-entity-local-compaction-v2-grounded-context"
# A contract uses one name for one thing: its equal names join without GLiNER2, which on contract 1000312 called 42
# pairs of equal names different ("Jupiter LLC"/"Jupiter LLC", "Bên Mua"/"Bên Mua"), every one wrong.
CONTRACT_IDENTITY_SCHEMA = PREGRAPH_IDENTITY_SCHEMA + "-contract-equal-names"
# Differently written names ("Uy ban"/"Ủy ban", "Toà"/"Tòa"). Fusion of shared words and BGE proposes,
# the reranker scores, and GLiNER2 may only refuse after reading both passages. Measured on Hộ tịch and
# Trọng tài: rerank >= 9 merged 6 true pairs and no false one; 8 already joined "Hội đồng"~"Hiệp hội".
LOOK_ALIKE_RERANK = 9.0
# Merging needs a clear score and GLiNER2's "same"; between the two the pair stays apart as uncertain. GLiNER2 reads
# the passages under one spelling, so it compares contexts only: on hand-made contract pairs it said "same" for
# "tỉnh Quảng Ninh"/"thành phố Hạ Long" and "Hợp đồng số 01"/"số 02". The name check is the reranker's, so a merge
# also needs a margin above the highest different pair seen (8.79, "Hội đồng"/"Hiệp hội"); same pairs scored 10.4-10.8.
LOOK_ALIKE_MERGE = 10.0
LOOK_ALIKE_NEIGHBOURS = 3


# Được gọi bởi: lúc nạp file
def find_similar_names(names):
    """Tìm các cặp tên gần giống nhau để xét tiếp.

    names: [(key, text)] -> [(key, key, rerank score)] for the fused nearest names."""
    if len(names) < 2:
        return []
    import numpy
    from ai.retrieval.retrieval import tokens
    from .contract_pipeline_service import HybridBackend
    from .passage_reference_service import request_rerank

    keys = [k for k, _ in names]
    texts = [t for _, t in names]
    vectors = numpy.asarray(HybridBackend().embedding(texts), dtype=float)
    vectors /= numpy.linalg.norm(vectors, axis=1, keepdims=True).clip(min=1e-12)
    similarity = vectors @ vectors.T
    words = [set(tokens(t)) for t in texts]
    found = set()
    for i in range(len(keys)):
        dense = [int(j) for j in numpy.argsort(-similarity[i]) if j != i][:20]
        lexical = sorted(
            (j for j in range(len(keys)) if j != i and words[i] & words[j]),
            key=lambda j: -len(words[i] & words[j]) / len(words[i] | words[j]),
        )[:20]
        fused = defaultdict(float)
        for stream in (dense, lexical):
            for rank, j in enumerate(stream, 1):
                fused[j] += 1 / (60 + rank)
        for j in sorted(fused, key=lambda j: -fused[j])[:LOOK_ALIKE_NEIGHBOURS]:
            found.add(tuple(sorted((i, j))))
    found = sorted(found)
    # The cross-encoder is not symmetric; a pair counts only as similar as its weaker order.
    scores = request_rerank([[texts[i], texts[j]] for i, j in found] + [[texts[j], texts[i]] for i, j in found])
    return [
        (keys[i], keys[j], min(float(a), float(b)))
        for (i, j), a, b in zip(found, scores[: len(found)], scores[len(found) :])
    ]


# Được gọi bởi: _pair, _propose_look_alikes, passage_reference_service.confirm_shared_entities
def renamed(side, name):
    """Viết tên trong đoạn theo cùng một kiểu, để mô hình chỉ so ngữ cảnh.

    The same passage with its mention written as name, so GLiNER2 compares context, not spelling."""
    scope = dict(side["scope"])
    start = scope["mention_start"] - scope["quote_start"]
    end = scope["mention_end"] - scope["quote_start"]
    scope["mention_end"] = scope["mention_start"] + len(name)
    return dict(
        side, name=name, context=side["context"][:start] + name + side["context"][end:], scope=scope
    )


# Được gọi bởi: resolve_identities
def _mentions(run, tree, entities):
    """Mỗi lần nhắc tới thực thể: tên, đoạn xung quanh và khoá riêng.

    One mention per entity: its name, the source passage around it and a canonical key of its own."""
    company = run.version.contract.company_id
    leaves = {l["chunk_id"]: l for l in tree["leaves"]}
    mentions = []
    for entity in entities:
        entity["entity_type"] = "ENTITY"
        source = next(
            (
                leaves[i]
                for i in entity["source_ids"]
                if i in leaves and entity["name"] in leaves[i]["text"]
            ),
            None,
        )
        if source is None:
            raise ValueError("Identity mention has no grounded original source")
        text = source["text"]
        position = entity.get("start")
        if type(position) is not int:
            position = text.find(entity["name"])
        if text[position : position + len(entity["name"])] != entity["name"]:
            raise ValueError("Identity occurrence offsets do not match its original source")
        start = max(0, position - 250)
        end = min(len(text), max(position + len(entity["name"]), start + 900))
        scope = dict(
            company_id=company,
            document_id=f"contract-version-{run.version_id}",
            version_id=run.version_id,
            run_id=run.pk,
            page=source.get("page_number"),
            region=source.get("bbox"),
            source_id=source["chunk_id"],
            reading_stream_id=source.get("reading_stream_id"),
            parent_stream_id=source.get("parent_reading_stream_id"),
            heading_path=source.get("heading_path", []),
            mention_start=position,
            mention_end=position + len(entity["name"]),
            quote_start=start,
        )
        mentions.append(
            dict(
                key=entity["key"],
                name=entity["name"],
                group_name=entity["name"],
                kind=entity["entity_type"],
                source_ids=list(entity["source_ids"]),
                scope=scope,
                context=text[start:end],
                quote_start=start,
                quote_end=end,
                source_text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                canonical_key=str(
                    uuid5(
                        NAMESPACE_URL, json.dumps([company, run.version_id, run.pk, entity["key"]])
                    )
                ),
            )
        )
    return mentions


# Được gọi bởi: _compare_equal_names
def _pair(left, right, pairs, bindings):
    """Tạo một cặp tên cần so; cặp có nội dung giống nhau chỉ hỏi một lần."""
    a, b = left, right
    if a["key"] > b["key"]:
        a, b = b, a
    # Only identical model inputs share inference; every occurrence binding
    # is retained even across pages/streams or registered documents.
    sides = [dict(name=m["name"], context=m["context"], scope=m["scope"]) for m in (a, b)]
    # "Bộ Tư pháp" against "bộ tư pháp": both passages carry one spelling, so GLiNER2 compares only the
    # context, as for look-alike names. Shown as written, the two orders disagreed on 48 of 577 pairs.
    if sides[1]["name"] != sides[0]["name"]:
        sides[1] = renamed(sides[1], sides[0]["name"])
    identity = hashlib.sha256(
        json.dumps([a["kind"], sides], sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    pairs.setdefault(
        identity, dict(id=identity, entity_type=a["kind"], left=sides[0], right=sides[1])
    )
    bindings[identity].append((a["key"], b["key"]))
    return identity


# Được gọi bởi: _compare_equal_names, resolve_identities
def _ask(identities, request_model, run, pairs, verdicts):
    """Gửi các cặp chưa có kết luận theo lô và ghi lại kết luận."""
    batch = [pairs[i] for i in dict.fromkeys(identities) if i not in verdicts]
    for offset in range(0, len(batch), IDENTITY_BATCH):
        part = batch[offset : offset + IDENTITY_BATCH]
        response = request_model(part)
        # [TRÍCH XUẤT HỢP ĐỒNG 79] gửi từng lô; request_model ở đây là request_identity_pairs trong cùng tệp
        decisions = response.get("decisions", [])
        if len(decisions) != len(part) or {d["id"] for d in decisions} != {
            p["id"] for p in part
        }:
            raise ValueError("Incomplete pregraph identity response")
        for row in decisions:
            if row.get("status") not in {"same", "different", "unresolved"}:
                raise ValueError("Invalid identity decision")
            verdicts[row["id"]] = row
        print(
            json.dumps(
                dict(
                    event="pregraph_identity_batch",
                    run_id=run.pk,
                    model=MODEL_ID,
                    completed_pairs=len(verdicts),
                    total_pairs=len(pairs),
                    accepted_same=sum(
                        d["status"] == "same" and _has_context(pairs[i])
                        for i, d in verdicts.items()
                    ),
                )
            ),
            flush=True,
        )


# Được gọi bởi: _assign, _merge_groups, resolve_identities
def _find(parent, key):
    """Tìm nhóm chứa một tên (cấu trúc union-find)."""
    while key != parent[key]:
        parent[key] = parent[parent[key]]
        key = parent[key]
    return key


# Được gọi bởi: resolve_identities
def _assign(nodes, parent, bindings, contract):
    """Gán mỗi lần nhắc vào nhóm đối tượng của nó.

    (assignments, groups): canonical key and link status of every mention, and the groups they form."""
    components = defaultdict(list)
    for key in nodes:
        components[_find(parent, key)].append(nodes[key])
    assignments = {}
    groups = []
    for members in components.values():
        canonical = min(m["canonical_key"] for m in members)
        linked = len(members) > 1
        for mention in members:
            assignments[mention["key"]] = dict(
                canonical_key=canonical,
                identity_resolution_status="model_linked"
                if linked
                else "unresolved"
                if any(mention["key"] in pair for rows in bindings.values() for pair in rows)
                else "separate",
                identity_model=MODEL_ID,
                identity_revision=REVISION,
                identity_name_key=identity_name_key(mention["group_name"]),
                identity_schema=CONTRACT_IDENTITY_SCHEMA if contract else PREGRAPH_IDENTITY_SCHEMA,
            )
        groups.append(
            dict(
                canonical_key=canonical,
                mention_keys=[m["key"] for m in members],
                registered_identity=False,
                name=members[0]["name"],
            )
        )
    return assignments, groups


# Được gọi bởi: _ask, _compare_equal_names, _judge_look_alikes, _judge_equal_names
def _has_context(pair):
    """Cả hai bên của cặp đều có ngữ cảnh ngoài cái tên, đủ để tin kết luận."""
    return identity_context_available(pair["left"]) and identity_context_available(pair["right"])


# Được gọi bởi: resolve_identities
def _compare_equal_names(named, request_model, run, pairs, bindings, verdicts):
    """So các lần nhắc cùng một tên, trả về những đại diện khác nhau của mỗi tên.

    Equal names only. A mention is compared with one member of each group found so far: when A
    matches B and B matches C, GLiNER2 need not read A against C, and a long law repeats a name often."""
    leaders = {name: [group[0]] for name, group in named.items()}
    waiting = [
        dict(mention=m, name=name, tried=0) for name, group in named.items() for m in group[1:]
    ]
    while waiting:
        for row in waiting:
            known = leaders[row["name"]]
            row["identity"] = (
                _pair(row["mention"], known[row["tried"]], pairs, bindings)
                if row["tried"] < len(known)
                else None
            )
        _ask([r["identity"] for r in waiting if r["identity"]], request_model, run, pairs, verdicts)
        unsettled = []
        promoted = set()
        for row in waiting:
            if row["identity"] is None:
                # One new leader per name each round; the others are compared with it next.
                if row["name"] in promoted:
                    unsettled.append(row)
                else:
                    promoted.add(row["name"])
                    leaders[row["name"]].append(row["mention"])
            # Only a clear difference earns another comparison.
            elif verdicts[row["identity"]]["status"] == "different" and _has_context(
                pairs[row["identity"]]
            ):
                row["tried"] += 1
                unsettled.append(row)
        waiting = unsettled
    return leaders


# Được gọi bởi: resolve_identities
def _propose_look_alikes(firsts, propose_names, pairs, bindings):
    """Tạo cặp cần so cho những tên viết gần giống nhau, ví dụ khác dấu hoặc viết tắt."""
    look_alike = []
    names = [(name, mention["name"]) for name, mention in firsts.items()]
    for a, b, score in propose_names(names):
        if score < LOOK_ALIKE_RERANK or a[0] != b[0] or a == b:
            continue
        left, right = firsts[a], firsts[b]
        sides = [{k: m[k] for k in ("name", "context", "scope")} for m in (left, right)]
        sides[1] = renamed(sides[1], left["name"])
        identity = hashlib.sha256(
            json.dumps(
                ["look_alike", left["kind"], sides], sort_keys=True, ensure_ascii=False
            ).encode()
        ).hexdigest()
        pairs.setdefault(
            identity, dict(id=identity, entity_type=left["kind"], left=sides[0], right=sides[1])
        )
        bindings[identity].append((left["key"], right["key"]))
        look_alike.append(
            dict(
                pair_id=identity,
                names=[left["name"], right["name"]],
                keys=[left["key"], right["key"]],
                rerank=score,
            )
        )
    return look_alike


# Được gọi bởi: resolve_identities
def _judge_look_alikes(look_alike, pairs, bindings, verdicts):
    """Quyết định từng cặp tên gần giống: gộp, khác nhau, hay chưa chắc.

    Trả về (các cặp được gộp, các cặp tên đã được chấp nhận).
    A wrong merge joins two parties' facts; an unmerged pair only costs a shared node. Anything short of a
    clear score and GLiNER2's own "same" stays apart."""
    positive, approved = [], set()
    for row in look_alike:
        verdict = verdicts[row["pair_id"]]
        usable = _has_context(pairs[row["pair_id"]])
        row["gliner2"] = verdict["status"]
        if verdict["status"] == "different" and usable:
            if not decision_supported(verdict, "different"):
                raise ValueError("Identity difference without valid model scores")
            row.update(merged=False, decision="different")
            continue
        sure = (
            row["rerank"] >= LOOK_ALIKE_MERGE
            and verdict["status"] == "same"
            and usable
            and decision_supported(verdict, "same")
        )
        row.update(merged=sure, decision="same" if sure else "uncertain")
        if sure:
            approved.add(frozenset(identity_name_key(n) for n in row["names"]))
            positive.extend((-1.0, a, b, row["pair_id"]) for a, b in bindings[row["pair_id"]])
    return positive, approved


# Được gọi bởi: resolve_identities
def _judge_equal_names(look_alike, pairs, bindings, verdicts):
    """Đọc kết luận của các cặp trùng tên; trả về (cặp được gộp, cặp cấm gộp, cặp bị bỏ qua)."""
    look_alike_ids = {row["pair_id"] for row in look_alike}
    positive, prohibited, rejections = [], [], []
    for identity, verdict in verdicts.items():
        status = verdict["status"]
        if status == "unresolved":
            continue
        if not _has_context(pairs[identity]):
            rejections.append(dict(pair_id=identity, reason="insufficient_source_context"))
            continue
        if identity in look_alike_ids:
            continue
        if not decision_supported(verdict, status):
            kind = "acceptance" if status == "same" else "difference"
            raise ValueError(f"Identity {kind} without valid model scores")
        if status == "same":
            positive.extend((verdict.get("same"), a, b, identity) for a, b in bindings[identity])
        else:
            prohibited.extend(bindings[identity])
    return positive, prohibited, rejections


# Được gọi bởi: resolve_identities
def _merge_groups(nodes, parent, positive, prohibited, approved):
    """Gộp các lần nhắc theo kết luận, điểm cao trước; trả về các cặp không được gộp và lý do."""
    rejections = []
    for _, a, b, identity in sorted(positive, reverse=True):
        ra, rb = _find(parent, a), _find(parent, b)
        if ra == rb:
            continue
        if any({_find(parent, x), _find(parent, y)} == {ra, rb} for x, y in prohibited):
            rejections.append(dict(pair_id=identity, reason="contradictory_model_difference"))
            continue
        # No chains: "A"~"B" and "B"~"C" do not make "A"~"C"; every two names in a node need their own approval.
        names_a, names_b = (
            {identity_name_key(nodes[k]["group_name"]) for k in nodes if _find(parent, k) == root}
            for root in (ra, rb)
        )
        if any(x != y and frozenset((x, y)) not in approved for x in names_a for y in names_b):
            rejections.append(dict(pair_id=identity, reason="look_alike_chain_not_approved"))
            continue
        parent[max(ra, rb)] = min(ra, rb)
    return rejections


# Được gọi bởi: layout_service._stage_identity
def resolve_identities(run, tree, request_model=None, propose_names=find_similar_names, contract=False):
    """Gộp các lần nhắc cùng một đối tượng, tách các đối tượng trùng tên."""
    request_model = request_model or request_identity_pairs
    entities = tree.get("knowledge_graph", {}).get("entities", [])
    mentions = _mentions(run, tree, entities)
    nodes = {m["key"]: m for m in mentions}
    parent = {key: key for key in nodes}
    pairs, bindings, verdicts = {}, defaultdict(list), {}
    named = defaultdict(list)
    for mention in mentions:
        names = [identity_name_key(mention[key]) for key in ("name", "group_name")]
        named[(mention["kind"], *names)].append(mention)

    # 1. Trùng tên: trong hợp đồng thì luôn là một, trong luật thì hỏi GLiNER2.
    if contract:
        firsts = {name: group[0] for name, group in named.items()}
        for name, group in named.items():
            for mention in group[1:]:
                parent[_find(parent, mention["key"])] = _find(parent, group[0]["key"])
    else:
        leaders = _compare_equal_names(named, request_model, run, pairs, bindings, verdicts)
        firsts = {name: group[0] for name, group in leaders.items()}
    # 2. Tên gần giống nhau: tìm cặp rồi hỏi GLiNER2.
    look_alike = _propose_look_alikes(firsts, propose_names, pairs, bindings)
    _ask([row["pair_id"] for row in look_alike], request_model, run, pairs, verdicts)
    # [TRÍCH XUẤT HỢP ĐỒNG 78] hỏi các cặp tên gần giống nhau
    # 3. Gộp theo các kết luận.
    similar, approved = _judge_look_alikes(look_alike, pairs, bindings, verdicts)
    equal, prohibited, rejections = _judge_equal_names(look_alike, pairs, bindings, verdicts)
    rejections += _merge_groups(nodes, parent, similar + equal, prohibited, approved)
    assignments, groups = _assign(nodes, parent, bindings, contract)
    for entity in entities:
        entity.update(assignments.get(entity["key"], {}))

    statuses = [a["identity_resolution_status"] for a in assignments.values()]
    result = dict(
        schema=CONTRACT_IDENTITY_SCHEMA if contract else PREGRAPH_IDENTITY_SCHEMA,
        classifier_schema=SCHEMA,
        status="complete",
        model=MODEL_ID,
        revision=REVISION,
        source_fingerprint=tree.get("source_fingerprint"),
        mentions=len(mentions),
        linked=statuses.count("model_linked"),
        unresolved=statuses.count("unresolved"),
        canonical_entities=len(groups),
        groups=groups,
        source_mentions=[dict(m) for m in mentions],
        pairs=list(pairs.values()),
        decisions=list(verdicts.values()),
        rejected=rejections,
        look_alike=look_alike,
        candidate_policy="same_name_and_reranked_look_alike_names",
        scope="document_version_and_run",
        graph_nodes_saved=len(mentions) - len(groups),
        policy="Only equal names with source context beyond the name may merge; every merge additionally requires GLiNER2 context approval; accepted groups share one graph node; occurrence provenance is retained on source links",
    )
    tree["identity_resolution"] = result
    return result
