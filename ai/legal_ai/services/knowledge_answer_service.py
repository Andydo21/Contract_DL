"""Generate an A2 answer from authorized retrieved knowledge, with evidence checks."""

from ai.ai_extract.services.contract_pipeline_service import (
    request_qwen,
    validate_answer,
    ungrounded_numbers,
    source_label,
    render_cited_claims,
    QwenGatewayError,
    QwenServerError,
    QwenContextLimitError,
    QwenIncompleteAnswerError,
)
from ai.retrieval.retrieval import source_excerpt
from shared.ai_provider import ContextPool
from .search_evidence_service import EXPERT_INSTRUCTION
import json
import re
import time
from django.conf import settings
from ai.ai_extract import SEMANTIC_EDGE_TYPES, RETRIEVAL_EDGE_TYPES, VISUAL_SOURCE_EDGE_TYPES

# Facts about a whole document, printed once in its header in the answer prompt.
DOCUMENT_FIELDS = ("legal_status", "legal_note")
DOCUMENT_FIELD_LABELS = dict(legal_status="Legal status", legal_note="Legal note")


# ========================================================================================
# BƯỚC 1: chọn và sắp xếp nguồn để trả lời
# ========================================================================================


# Được gọi bởi: answer_from_sources, knowledge_search_service.search_knowledge
def eligible_answer_sources(citations):
    """Bỏ các nguồn là dữ liệu mẫu, không cho dùng để trả lời.

    Synthetic demo records never become production answer evidence."""
    return [c for c in citations if not c.get("is_demo")]


# Được gọi bởi: answer_from_sources
def distinct_document_passages(sources):
    """Bỏ đoạn đã nằm trọn trong một đoạn dài hơn của cùng ngữ cảnh.

    Avoid separately citing a sentence already inside a fuller same-context source."""
    from ai.ai_extract.services.document_structure_service import table_context

    def context(source):
        return (
            source.get("version_id"),
            source.get("page_number"),
            tuple(source.get("heading_path", [])),
            json.dumps(table_context(source), sort_keys=True, ensure_ascii=False),
        )

    texts = [re.sub(r"\s+", " ", source.get("text", "")).strip() for source in sources]
    return [
        source
        for i, source in enumerate(sources)
        if not (
            source.get("version_id")
            and texts[i]
            and any(
                len(texts[i]) < len(texts[j])
                and texts[i] in texts[j]
                and context(source) == context(other)
                for j, other in enumerate(sources)
            )
        )
    ]


# Được gọi bởi: generate_checked_answer, answer_from_sources
def generation_coverage(coverage):
    """Chọn phần thông tin về phạm vi tìm kiếm cần cho Qwen biết.

    Send scope limits to Qwen, keeping verbose runtime diagnostics in the UI."""
    keys = (
        "mode",
        "access_scope",
        "partial",
        "indexed_only",
        "versions_total",
        "versions_scanned",
        "versions_deeply_searched",
        "latest_versions_only",
        "whole_contract_review",
        "omitted_expansions",
        "external_web_search",
        "requested_parts",
        "answer_parts",
    )
    compact = {key: coverage[key] for key in keys if key in coverage}
    details = [coverage] + [
        item.get("coverage", {}) for item in coverage.get("version_details", [])
    ]
    for key in ("unresolved_article_references", "unresolved_document_references"):
        compact[key] = list(dict.fromkeys(ref for detail in details for ref in detail.get(key, [])))
    compact["whole_contract_review"] = coverage.get("whole_contract_review", False)
    return compact


# Được gọi bởi: generate_checked_answer
def graph_source_order(contexts, evidence):
    """Xếp các nguồn theo đúng thứ tự đọc trong tài liệu gốc.

    Present sources in stored NEXT order where both bindings are unambiguous."""
    import heapq

    # An abstention does not refute native layout. Retain it as a provisional
    # presentation order, while refusing explicit model-disputed constraints.
    uncertain = {"model_disputed"}
    contested = any(
        e.get("type") == "NEXT" and e.get("review_status") in uncertain
        for c in contexts
        for e in c.get("edges", [])
    )
    if (
        evidence
        and not contested
        and all(
            type(s.get("reading_document_position")) is int
            and s.get("reading_stream_status") in {"model_predicted", "source_order"}
            for s in evidence
        )
    ):
        versions = {
            identity: i
            for i, identity in enumerate(dict.fromkeys(s.get("version_id") for s in evidence))
        }
        return sorted(
            evidence, key=lambda s: (versions[s.get("version_id")], s["reading_document_position"])
        )
    by_leaf = {
        (source.get("version_id"), source.get("chunk_id")): i for i, source in enumerate(evidence)
    }
    following = [set() for _ in evidence]
    incoming = [0] * len(evidence)
    for context in contexts:
        if context.get("state") != "ready":
            continue
        nodes = {
            node["id"]: {
                by_leaf[(context.get("version_id"), leaf)]
                for leaf in node.get("source_leaf_ids", [])
                if (context.get("version_id"), leaf) in by_leaf
            }
            for node in context.get("nodes", [])
        }
        for edge in context.get("edges", []):
            a, b = nodes.get(edge.get("from_id"), set()), nodes.get(edge.get("to_id"), set())
            if (
                edge.get("type") == "NEXT"
                and edge.get("review_status") not in uncertain
                and len(a) == len(b) == 1
            ):
                start, end = next(iter(a)), next(iter(b))
                if start != end and end not in following[start]:
                    following[start].add(end)
                    incoming[end] += 1
    ready = [i for i, count in enumerate(incoming) if not count]
    heapq.heapify(ready)
    ordered = []
    while ready:
        index = heapq.heappop(ready)
        ordered.append(evidence[index])
        for end in sorted(following[index]):
            incoming[end] -= 1
            if not incoming[end]:
                heapq.heappush(ready, end)
    return ordered if len(ordered) == len(evidence) else evidence


# ========================================================================================
# BƯỚC 2: nguồn nào cần gửi kèm ảnh
# ========================================================================================


# Được gọi bởi: needs_source_images, contract_pipeline_service._image_candidates,
#   contract_pipeline_service._image_source
def unresolved_table_image(source):
    """Kiểm tra bảng có cần gửi kèm ảnh gốc không, vì chưa đọc rõ hoặc có ô là hình.

    An unresolved table needs its original pixels, even when OCR produced text; so does a table holding image cells."""
    metadata = source.get("structure_metadata") or {}
    return (
        source.get("layout_type") == "table"
        and (
            metadata.get("table_structure_status")
            in {"unresolved", "unavailable", "rejected", "failed"}
            or bool(metadata.get("table_image_cells"))
        )
        and bool(source.get("image_path") or metadata.get("structure_image_path"))
    )


# Được gọi bởi: answer_from_sources, file pilot_mainflow, contract_search_service.search_contract
def needs_source_images(planning, evidence):
    """Quyết định có gửi ảnh nguồn cho Qwen không.

    Use the model's semantic plan; unreadable primary image hits need pixels."""
    visual = planning.get("intent", {}).get("needs_images") is True
    figures = {
        source["evidence_id"]
        for source in evidence
        if source.get("layout_type") == "figure" and source.get("image_path")
    }
    caption_context = any(
        link.get("kind") == "nearby_caption_candidate" and link.get("figure_evidence_id") in figures
        for source in evidence
        for link in source.get("visual_context", [])
    )
    matches = [
        source
        for source in evidence
        if source.get("evidence_kind") != "expert_opinion"
        and source.get("expansion_reason", "query_match") == "query_match"
    ]
    visual_hits = any(
        source.get("layout_type") == "figure"
        and source.get("image_path")
        and source.get("expansion_reason", "query_match") == "query_match"
        for source in evidence
    )
    return bool(
        visual_hits
        or caption_context
        or any(unresolved_table_image(source) for source in evidence)
        or (
            any(source.get("image_path") for source in evidence)
            and (
                visual or matches and not any(source.get("text", "").strip() for source in matches)
            )
        )
    )


# ========================================================================================
# BƯỚC 3: viết nguồn thành chữ và bảng cho mô hình đọc
# ========================================================================================


# Được gọi bởi: answer_source_pods
def split_title(text, title):
    """Tách tiêu đề ra khỏi đầu đoạn chữ để không bị lặp trong prompt.

    (title as written, the rest) when text opens with the stored title, compared without whitespace so a title the
    page wrapped over two lines still matches; (None, text) otherwise. The title is printed as a heading in the
    prompt, and nothing of the source text is dropped or reworded."""
    wanted = re.sub(r"\s+", "", title or "")
    if not wanted:
        return None, text
    seen = 0
    for index, char in enumerate(text):
        if char.isspace():
            continue
        if seen == len(wanted) or char != wanted[seen]:
            break
        seen += 1
        if seen == len(wanted):
            end = index + 1
            return " ".join(text[:end].split()), text[end:].lstrip()
    return None, text


# Được gọi bởi: contract_pipeline_service._pod_messages, ablation_adapters.production_pods,
#   pilot_freeze.production_pods
def answer_source_pods(sources, graph, *, include_spatial=False):
    """Gom các nguồn theo tài liệu và mục để đưa vào prompt.

    Render factual sources by stored scope; never assign a requested subject as ownership.
    A document's legal status and note describe the whole document, so they are stated once per
    document rather than on each of its passages. evidence_kind tells sources apart only when the
    prompt mixes kinds, as a contract compared with law does."""
    pods = {}
    documents = {}
    mixed = len({s.get("evidence_kind") for s in sources} - {None}) > 1
    for source in sources:
        identity = json.dumps(
            [source.get(k) for k in ("document_id", "version_id", "original_name")],
            ensure_ascii=False,
        )
        facts = {k: source[k] for k in DOCUMENT_FIELDS if source.get(k)}
        if facts:
            documents.setdefault(identity, facts)
        heading = list(source.get("heading_path", []))
        text = source.get("text", "")
        # Some source trees use the start of a table as its node title. It is
        # source content, not an additional enclosing heading.
        opening = None
        if heading and text.startswith(heading[-1]):
            opening = heading.pop()
        opening = source.get("clause_title") or opening
        scope = {
            k: source[k]
            for k in ("document_id", "version_id", "original_name", "reading_stream_id")
            if source.get(k) is not None
        }
        scope["heading_path"] = heading
        pod = pods.setdefault(
            json.dumps(scope, sort_keys=True, ensure_ascii=False), dict(scope=scope, sources=[])
        )
        record = dict(id=source["evidence_id"], text=text)
        title, body = (
            split_title(text, opening)
            if opening and not (source.get("structure_metadata") or {}).get("table_rows")
            else (None, text)
        )
        if title:
            record.update(title=title, text=body)
        for key in (
            "source_location",
            "evidence_kind",
            "source_role",
            "review_status",
            "author",
            "revision",
            "applicability",
            "conditions",
            "polarity",
            "modality",
        ):
            if key == "evidence_kind" and not mixed:
                continue
            if source.get(key) is not None:
                record[key] = source[key]
        metadata = source.get("structure_metadata") or {}
        if metadata.get("ocr_validation") == "surya_single_pass_unverified":
            record["ocr_validation"] = "surya_single_pass_unverified"
            record["ocr_note"] = (
                "Text from a single Surya OCR pass; not independently verified against the image."
            )
        if source.get("visual_context"):
            record["visual_context"] = source["visual_context"]
            record["visual_context_note"] = (
                "Surya child is source containment. Nearby text and captions are unverified candidates; compare their locations and the actual image before associating them."
            )
        if source.get("visual_context") or source.get("layout_type") == "figure":
            record["page_number"] = source.get("page_number")
            record["bbox"] = source.get("bbox")
        warnings = (metadata.get("table_structure_review") or {}).get("structure_warnings") or []
        if warnings:
            record["table_structure_warnings"] = warnings
            record["table_structure_warning_note"] = (
                "Table cell boundaries may be inaccurate; do not assume values within a merged cell belong to the same column. Check the original source when assigning values."
            )
        if metadata.get("table_structure_status") in {
            "unresolved",
            "unavailable",
            "rejected",
            "failed",
        }:
            record["table_structure_status"] = metadata["table_structure_status"]
            record["table_structure_reason"] = metadata.get("table_structure_review", {}).get(
                "reason", ""
            )
            record["table_interpretation"] = (
                "Original OCR only; row/column associations are unverified. Consult the source image."
            )
        if (
            source.get("layout_type") == "figure"
            or metadata.get("layout_type") == "figure"
            or metadata.get("caption_text")
            or metadata.get("in_image_text")
            or source.get("caption_text")
        ):
            record["layout_type"] = "figure"
            caption = metadata.get("caption_text") or source.get("caption_text")
            labels = metadata.get("in_image_text") or source.get("in_image_text")
            summary = metadata.get("summary_description") or source.get("summary_description")
            if caption:
                record["caption_text"] = caption
            if labels:
                record["in_image_text"] = labels
            if summary:
                record["summary_description"] = summary
            if not record.get("text"):
                lbl_str = ", ".join(labels) if isinstance(labels, list) else str(labels or "")
                record["text"] = f"[{caption or 'Hình ảnh kỹ thuật'}]" + (
                    f"\nNhãn trong ảnh: {lbl_str}" if lbl_str else ""
                )
        rows = (
            metadata.get("table_rows")
            if metadata.get("table_structure_status")
            not in {"unresolved", "unavailable", "rejected", "failed"}
            else None
        )
        if isinstance(rows, list) and rows and all(isinstance(row, list) for row in rows):
            flattened = " ".join(str(cell) for row in rows for cell in row if cell is not None)
            if re.sub(r"\s+", "", flattened) == re.sub(r"\s+", "", text):
                record.pop("text")
                record["table_rows"] = rows
                headers = sorted(
                    {
                        c["row"]
                        for c in metadata.get("table_cells", [])
                        if c.get("header") and type(c.get("row")) is int
                    }
                )
                if headers:
                    record["table_header_rows"] = headers
                spans = [
                    {k: c[k] for k in ("row", "column", "rowspan", "colspan") if k in c}
                    for c in metadata.get("table_cells", [])
                    if c.get("rowspan", 1) != 1 or c.get("colspan", 1) != 1
                ]
                if spans:
                    record["merged_cells"] = spans
        from ai.ai_extract.services.document_structure_service import table_context

        context = table_context(source)
        if context:
            record["table_context"] = context
        pod["sources"].append(record)
    allowed = {s["evidence_id"] for s in sources}
    nodes = {n["id"]: n for n in graph.get("nodes", [])}
    links = []
    kinds = (
        set(SEMANTIC_EDGE_TYPES)
        | set(RETRIEVAL_EDGE_TYPES)
        | set(VISUAL_SOURCE_EDGE_TYPES)
        | {"REFERENCES", "HAS_CAPTION"}
    )
    if include_spatial:
        kinds.update({"LEFT_OF", "ABOVE", "NEAR"})
    for edge in graph.get("edges", []):
        if edge.get("type") not in kinds:
            continue
        left, right = nodes.get(edge.get("from_id"), {}), nodes.get(edge.get("to_id"), {})
        a, b = (set(n.get("evidence_ids", [])) & allowed for n in (left, right))
        if not a or not b:
            continue
        semantic = edge["type"] in SEMANTIC_EDGE_TYPES
        if a == b and not (
            semantic
            and left.get("label")
            and right.get("label")
            and left["label"] != right["label"]
        ):
            continue
        link = dict(
            from_sources=sorted(a),
            to_sources=sorted(b),
            **{
                k: edge[k]
                for k in (
                    "type",
                    "predicate",
                    "review_status",
                    "polarity",
                    "modality",
                    "condition_quotes",
                    "qualification_quote",
                    "relation_semantics",
                    "score_semantics",
                    "dense_similarity",
                    "rerank_logit",
                    "retrieval_rank",
                    "role",
                    "direction_semantics",
                    "mention",
                    "matched_title",
                )
                if edge.get(k) is not None
            },
        )
        if edge["type"] in {"LEFT_OF", "ABOVE", "NEAR"}:
            link["meaning"] = edge.get(
                "meaning", "bbox_position_only_not_reading_order_ownership_or_explanation"
            )
        if edge["type"] == "SAME_AS_UNCERTAIN":
            link["meaning"] = "possible_same_entity_not_verified_never_move_a_fact_on_this_edge_alone"
        if semantic:
            # Two entities may share the same passage. Keep the actual directed
            # proposition rather than dropping it or claiming the passages differ.
            for key, node in (("subject", left), ("target", right)):
                if node.get("kind") != "evidence" and node.get("label"):
                    link[key] = node["label"]
        support = sorted(set(edge.get("evidence_ids", [])) & allowed)
        if support:
            link["support_sources"] = support
        # Verbatim evidence already appears once in the source body. Point back
        # to it instead of repeating entire tables as quote/scope metadata.
        for key in ("quote", "scope_quote", "target_quote"):
            value = edge.get(key)
            if value and not any(value in s.get("text", "") for s in sources):
                link[key] = value
        if link not in links:
            links.append(link)
    return dict(pods=list(pods.values()), source_links=links, documents=documents)


# Được gọi bởi: render_source_pods
def _compact_merged_cells(spans):
    """Viết gọn thông tin các ô gộp của bảng."""
    out = []
    for span in spans:
        if isinstance(span, dict) and "row" in span and "column" in span:
            out.append(
                f"r{span['row']}c{span['column']}:{span.get('rowspan', 1)}x{span.get('colspan', 1)}"
            )
        else:
            out.append(span)
    return out


# Được gọi bởi: render_source_pods
def _fill_merged_cells(rows, spans):
    """Điền nội dung ô gộp vào mọi ô mà nó phủ lên, để mô hình đọc bảng dễ hơn.

    Write each merged cell's label directly into its spanned empty cells so models read the grid without
    mapping 1-based rXcY coordinates back onto rows."""
    width = max((len(row) for row in rows), default=0)
    grid = [
        [value if value is not None else "" for value in row] + [""] * (width - len(row))
        for row in rows
    ]
    for span in spans or []:
        if not isinstance(span, dict) or "row" not in span or "column" not in span:
            continue
        r0, c0 = int(span["row"]) - 1, int(span["column"]) - 1
        rowspan, colspan = max(1, int(span.get("rowspan", 1))), max(1, int(span.get("colspan", 1)))
        if not (0 <= r0 < len(grid) and 0 <= c0 < width):
            continue
        label = grid[r0][c0]
        if not str(label).strip():
            continue
        for r in range(r0, min(len(grid), r0 + rowspan)):
            for c in range(c0, min(width, c0 + colspan)):
                if not str(grid[r][c]).strip():
                    grid[r][c] = label
    return grid


# Được gọi bởi: contract_pipeline_service._pod_messages, ablation_adapters.production_pods,
#   pilot_freeze.production_pods
def render_source_pods(pods):
    """Viết các nhóm nguồn thành văn bản dễ đọc cho Qwen.

    Readable source scopes and grids, without serializing graph machinery."""
    blocks = []
    identities = {}
    links_by_source = {}
    seen_texts = set()
    for link in pods["source_links"]:
        # Keep direction, evidence IDs and review status. A navigation proposal
        # is not proof that a nearby note qualifies a particular table value.
        # Emit each proposition once, next to its first available source.
        links_by_source.setdefault(link["from_sources"][0], []).append(link)
    documents = pods.get("documents", {})
    for ordinal, pod in enumerate(pods["pods"], 1):
        scope = pod["scope"]
        identity = tuple(scope.get(k) for k in ("document_id", "version_id", "original_name"))
        title = scope.get("original_name") or "Unnamed source"
        pod_blocks = []
        for source in pod["sources"]:
            # Deduplicate identical plain-text passages within the same prompt.
            if "table_rows" not in source and source.get("layout_type") != "figure":
                norm = " ".join((source.get("text") or "").split())
                if norm and norm in seen_texts:
                    continue
                if norm:
                    seen_texts.add(norm)
            pod_blocks.append("### [" + source["id"] + "]")
            # Internal locations and IDs stay in the trace/UI. Keep semantic
            # qualifiers, review state and table structure in the model input.
            fields = {
                k: v
                for k, v in source.items()
                if k
                not in {
                    "id",
                    "text",
                    "title",
                    "table_rows",
                    "source_location",
                    "caption_text",
                    "in_image_text",
                    "summary_description",
                    "layout_type",
                }
            }
            if fields.get("evidence_kind") == "document":
                fields.pop("evidence_kind", None)
            if "table_rows" in source and isinstance(fields.get("merged_cells"), list):
                # Merged spans are filled directly into the rendered grid below; omit coordinate metadata to save tokens.
                fields.pop("merged_cells", None)
            elif isinstance(fields.get("merged_cells"), list):
                fields["merged_cells"] = _compact_merged_cells(fields["merged_cells"])
            if fields:
                pod_blocks.append(json.dumps(fields, ensure_ascii=False, separators=(",", ":")))
            if source.get("title"):
                pod_blocks.append("#### " + source["title"])
            if "table_rows" in source:
                rows = (
                    _fill_merged_cells(source["table_rows"], source.get("merged_cells"))
                    if source.get("merged_cells")
                    else source["table_rows"]
                )
                width = max(len(row) for row in rows)
                first_header = 1 in source.get("table_header_rows", [])
                if not first_header:
                    pod_blocks.append(
                        "Column labels below indicate positions only; no source header has been inferred."
                    )
                    pod_blocks.append(
                        "| " + " | ".join(f"Column {i + 1}" for i in range(width)) + " |"
                    )
                    pod_blocks.append("| " + " | ".join(["---"] * width) + " |")
                for index, row in enumerate(rows):
                    cells = [
                        str(value if value is not None else "")
                        .replace("|", "\\|")
                        .replace("\n", "<br>")
                        for value in row
                    ]
                    pod_blocks.append("| " + " | ".join(cells + [""] * (width - len(cells))) + " |")
                    if index == 0 and first_header:
                        pod_blocks.append("| " + " | ".join(["---"] * width) + " |")
            elif source.get("layout_type") == "figure":
                caption = source.get("caption_text") or "Hình ảnh / Sơ đồ kỹ thuật"
                labels = source.get("in_image_text") or []
                desc = source.get("summary_description") or ""
                raw_text = source.get("text") or ""
                fig_parts = [f"**[HÌNH ẢNH / SƠ ĐỒ KỸ THUẬT: {caption}]**"]
                if caption and caption != "Hình ảnh / Sơ đồ kỹ thuật":
                    fig_parts.append(f"- Chú thích: {caption}")
                if labels:
                    labels_str = ", ".join(labels) if isinstance(labels, list) else str(labels)
                    fig_parts.append(f"- Nhãn/Thông số đọc được trong ảnh: {labels_str}")
                if desc and desc != caption:
                    fig_parts.append(f"- Mô tả nội dung sơ đồ: {desc}")
                elif (
                    not labels
                    and raw_text
                    and raw_text != caption
                    and not raw_text.startswith("[Hình ảnh kỹ thuật")
                ):
                    fig_parts.append(f"- Nội dung trích xuất: {raw_text}")
                pod_blocks.append("\n".join(fig_parts))
            else:
                pod_blocks.append(source.get("text", ""))
            if links_by_source.get(source["id"]):
                pod_blocks.append(
                    "Outgoing source links (proposals; source text takes precedence):"
                )
                for link in links_by_source[source["id"]]:
                    left = ", ".join("[" + i + "]" for i in link["from_sources"])
                    right = ", ".join("[" + i + "]" for i in link["to_sources"])
                    subject = (
                        json.dumps(link["subject"], ensure_ascii=False)
                        if "subject" in link
                        else left
                    )
                    target = (
                        json.dumps(link["target"], ensure_ascii=False)
                        if "target" in link
                        else right
                    )
                    qualifiers = {
                        k: v
                        for k, v in link.items()
                        if k not in {"from_sources", "to_sources", "subject", "target", "type"}
                    }
                    pod_blocks.append(
                        f"- {subject} --{link['type']}--> {target}; sources {left} -> {right}; "
                        + json.dumps(qualifiers, ensure_ascii=False, separators=(",", ":"))
                    )
        if not pod_blocks:
            continue
        if identity not in identities:
            identities[identity] = len(identities) + 1
            facts = dict(documents.get(json.dumps(list(identity), ensure_ascii=False), {}))
            if facts.get("legal_status") and facts["legal_status"] in facts.get("legal_note", ""):
                facts.pop("legal_status")
            blocks.append(
                f"# Document/version {identities[identity]}: {title}"
                + "".join(
                    f"\n{DOCUMENT_FIELD_LABELS[k]}: {facts[k]}"
                    for k in DOCUMENT_FIELDS
                    if facts.get(k)
                )
            )
        label = identities[identity]
        path = list(scope.get("heading_path", []))
        # The document header already names the document; its title opens most heading paths.
        if path and path[0] in title:
            path.pop(0)
        heading = " > ".join(path)
        blocks.append(
            f"## Source scope {ordinal} | Document/version {label}"
            + (f"\nHeading: {heading}" if heading else "")
        )
        blocks.extend(pod_blocks)
        blocks.append("--- End source scope ---")
    return "\n\n".join(blocks)


# ========================================================================================
# BƯỚC 4: quan hệ đồ thị gửi kèm nguồn
# ========================================================================================


# Được gọi bởi: generate_checked_answer, answer_from_sources,
#   contract_pipeline_service._graph_context, pilot_freeze.production_pods
def bind_graph_context(contexts, evidence, max_chars=None, query=""):
    """Chỉ giữ phần đồ thị nối với các nguồn thật sự gửi cho Qwen.

    Send only graph endpoints bound to evidence actually delivered to Qwen."""
    import json

    by_leaf = {}
    for source in evidence:
        if source.get("evidence_kind") != "expert_opinion":
            by_leaf.setdefault((source.get("version_id"), source.get("chunk_id")), []).append(
                source["evidence_id"]
            )
    result = dict(
        nodes=[],
        edges=[],
        partial=False,
        omitted_edges=0,
        filtered_spatial_edges=0,
        scope="source_bound_subgraph",
        unavailable_contexts=[],
        spatial_policy="limited_supplement_not_reading_order_or_semantic_support",
        policy="graph_navigation_not_independent_factual_evidence",
    )
    meanings = {
        "CONTAINS": "Structural parent to child; not reading order.",
        "HAS_EVIDENCE": "Node to its source evidence; read the passage to establish facts.",
        "APPEARS_IN": "Element to the page where it occurs.",
        "NEXT": "Order within one reading stream only; not semantic continuation. Child-region streams and supplementary streams are separate.",
        "HAS_VISUAL": "Link to the source visual region.",
        "MENTIONS": "Source passage mentions the entity; not a predicate between entities.",
        "HAS_ROW": "Table to a source row.",
        "HAS_CELL": "Row or table to a source cell.",
        "HAS_CAPTION": "Visual element to its caption; respect candidate/review status.",
        "HAS_FIGURE_TEXT": "Surya-supplied figure-to-child text structure, unreviewed; not proof of a reference.",
        "FIGURE_CAPTION_CANDIDATE": "Nearby caption or text is a layout candidate, not a verified caption for this image.",
        "REFERENCES": "Source mention (quote) points to the target labelled target_quote, matched by kind and number only; "
        'if the mention names a different item (e.g. "Figure 1 parts 2 & 3" vs "Fig. 3"), ignore the edge.',
        "REFERENCES_UNCERTAIN": "Source may point to the target (matched by wording or similarity, no shared number); "
        "not verified, may be wrong; do not rely on it unless the passages themselves agree.",
        "SAME_AS_UNCERTAIN": "The two entity names look alike (spelling, accents, abbreviation) and may name the same "
        "thing, but this was not verified. Treat them as different unless the passages that mention them show they "
        "are the same; never move a fact from one to the other on this edge alone.",
        "EXPLAINS": "Source proposes an explanation of the visual target; verify its cited passage.",
        "RELATED": "Unspecified association; does not establish a specific predicate.",
        "RELATED_PASSAGE": "Content similarity from retrieval only. Storage direction is not a reference direction. Read both passages; this is not a verified reference, entailment, identity or permission to transfer facts.",
        "LEFT_OF": "Left-to-right spatial position only; not ownership or reading order.",
        "ABOVE": "Vertical spatial position only; not ownership or reading order.",
        "NEAR": "Spatial proximity only; does not prove the elements describe each other.",
    }
    present, pending, primary, aliases = {}, [], [], {}
    # Smaller values admit edges earlier; this is not a factual-confidence score.
    priorities = {
        "HAS_EVIDENCE": 0,
        "HAS_ROW": 0,
        "HAS_CELL": 0,
        "REFERENCES": 1,
        "EXPLAINS": 1,
        "CONTAINS": 2,
        "HAS_CAPTION": 2,
        "NEXT": 3,
        "MENTIONS": 4,
        "HAS_VISUAL": 5,
        "APPEARS_IN": 5,
        "RELATED": 6,
        "RELATED_PASSAGE": 3,
        "LEFT_OF": 8,
        "ABOVE": 8,
        "NEAR": 8,
    }

    def append(item, nodes, budget, count_omitted=True):
        endpoints = [item["from_id"], item["to_id"]]
        added = [nodes[key] for key in dict.fromkeys(endpoints) if key not in present]
        candidate = dict(result, nodes=result["nodes"] + added, edges=result["edges"] + [item])
        candidate["relation_legend"] = {
            edge["type"]: meanings.get(
                edge["type"], "Stored relationship; inspect its predicate and source."
            )
            for edge in candidate["edges"]
        }
        if budget is not None and len(json.dumps(candidate, ensure_ascii=False)) > budget:
            if count_omitted:
                result["omitted_edges"] += 1
            return False
        result["nodes"].extend(added)
        present.update({node["id"]: node for node in added})
        result["edges"].append(item)
        result["relation_legend"] = candidate["relation_legend"]
        return True

    for context in contexts:
        if context.get("state") != "ready":
            if context.get("state"):
                result["partial"] = True
                result["unavailable_contexts"].append(
                    {
                        key: context[key]
                        for key in ("state", "version_id", "run_id")
                        if key in context
                    }
                )
            continue
        result["partial"] |= context.get("partial", False)
        result["omitted_edges"] += context.get("omitted_edges", 0)
        nodes = {}
        for node in context.get("nodes", []):
            identifiers = sorted(
                {
                    identifier
                    for leaf in node.get("source_leaf_ids", [])
                    for identifier in by_leaf.get((context.get("version_id"), leaf), [])
                }
            )
            if not identifiers:
                continue
            item = {
                key: node[key]
                for key in (
                    "id",
                    "kind",
                    "label",
                    "bbox",
                    "page_number",
                    "image_path",
                    "row",
                    "column",
                    "rowspan",
                    "colspan",
                    "reading_stream_id",
                    "reading_stream_kind",
                    "reading_stream_status",
                    "reading_stream_position",
                    "parent_reading_stream_id",
                    "reading_document_position",
                )
                if key in node
            }
            # Prompt-local aliases preserve the actual graph topology without
            # spending the context window repeating opaque database IDs.
            key = (context.get("version_id"), node["id"])
            item["id"] = aliases.setdefault(key, len(aliases) + 1)
            if node.get("kind") == "evidence":
                item["label"] = " ".join(f"[{identifier}]" for identifier in identifiers)
            item["evidence_ids"] = identifiers
            nodes[node["id"]] = item
        if max_chars is None:
            for item in nodes.values():
                if item.get("kind") == "evidence" and item["id"] not in present:
                    result["nodes"].append(item)
                    present[item["id"]] = item
        for edge in sorted(
            context.get("edges", []), key=lambda e: priorities.get(e.get("type"), 4)
        ):
            endpoints = [edge.get("from_id"), edge.get("to_id")]
            if any(key not in nodes for key in endpoints):
                result["omitted_edges"] += 1
                continue
            own_ids = sorted(
                {
                    identifier
                    for leaf in edge.get("source_leaf_ids", [])
                    for identifier in by_leaf.get((context.get("version_id"), leaf), [])
                }
            )
            if edge.get("source_leaf_ids") and not own_ids:
                result["omitted_edges"] += 1
                continue
            item = {
                key: edge[key]
                for key in (
                    "from_id",
                    "to_id",
                    "type",
                    "predicate",
                    "origin",
                    "quote",
                    "polarity",
                    "modality",
                    "condition_quotes",
                    "scope_quote",
                    "qualification_quote",
                    "target_quote",
                    "confidence",
                    "reading_stream_id",
                    "from_char_start",
                    "from_char_end",
                    "to_char_start",
                    "to_char_end",
                    "relation_semantics",
                    "score_semantics",
                    "dense_similarity",
                    "rerank_logit",
                    "retrieval_rank",
                    "mention",
                    "matched_title",
                )
                if edge.get(key)
                or key
                in {
                    "from_char_start",
                    "from_char_end",
                    "to_char_start",
                    "to_char_end",
                    "dense_similarity",
                    "rerank_logit",
                    "retrieval_rank",
                }
                and edge.get(key) is not None
            }
            if edge.get("review_status"):
                item["review_status"] = edge["review_status"]
            if edge.get("type") == "NEXT":
                item["meaning"] = "reading_order_only_not_same_paragraph_or_semantic_relation"
                item["role"] = "reading_order"
            elif edge.get("type") == "RELATED_PASSAGE":
                item.update(
                    role="retrieval_candidate",
                    meaning="content_similarity_only_not_verified_reference_or_factual_support",
                    direction_semantics="undirected_navigation_storage_direction_is_not_reference_direction",
                )
            elif edge.get("type") == "HAS_FIGURE_TEXT":
                item.update(
                    role="source_structure", meaning="surya_parent_not_verified_semantic_reference"
                )
            elif edge.get("type") == "FIGURE_CAPTION_CANDIDATE":
                item.update(
                    role="retrieval_candidate", meaning="layout_proximity_only_not_verified_caption"
                )
            elif edge.get("type") in {"LEFT_OF", "ABOVE", "NEAR"}:
                item.update(
                    role="supplementary",
                    meaning="bbox_position_only_not_reading_order_ownership_or_explanation",
                )
            elif edge.get("origin") == "surya_heading_sequence":
                item.update(
                    role="candidate",
                    meaning="possible_section_scope_from_model_order_not_verified_ownership",
                )
            elif edge.get("type") == "REFERENCES_UNCERTAIN":
                item.update(role="candidate", meaning="possible_reference_not_verified")
            elif edge.get("type") == "SAME_AS_UNCERTAIN":
                item.update(role="candidate", meaning="possible_same_entity_not_verified")
            elif edge.get("predicate") == "caption_candidate":
                item.update(
                    role="candidate", meaning="possible_caption_not_verified_visual_description"
                )
            else:
                item["role"] = "primary"
            endpoint_sources = [set(nodes[key]["evidence_ids"]) for key in endpoints]
            # A shared page/parent can bind many leaves. Its other leaves are
            # not sources for this particular edge to a specific child.
            item["evidence_ids"] = own_ids or sorted(
                set.intersection(*endpoint_sources) or set.union(*endpoint_sources)
            )
            item["from_id"], item["to_id"] = [nodes[key]["id"] for key in endpoints]
            compact_nodes = {
                node["id"]: {k: v for k, v in node.items() if k not in {"bbox", "image_path"}}
                for node in nodes.values()
            }
            if item.get("role") == "supplementary":
                pending.append((item, compact_nodes))
            else:
                primary.append(
                    (
                        7 if item.get("role") == "candidate" else priorities.get(item["type"], 4),
                        item,
                        compact_nodes,
                    )
                )
    # Reserve a small allowance only when valid supplementary geometry exists.
    # Across documents, hierarchy/table/source bindings get the first slots.
    primary_budget = max_chars * 85 // 100 if pending and max_chars is not None else max_chars
    # Direct source-backed semantic links must not be crowded out by a long
    # heading tree. Reserve up to one third, then fill the remaining budget.
    admitted = set()
    for _, item, nodes in primary:
        if item["type"] in SEMANTIC_EDGE_TYPES and append(
            item,
            nodes,
            primary_budget // 3 if primary_budget is not None else None,
            count_omitted=False,
        ):
            admitted.add(id(item))
    # Give every available primary relation type a turn before filling the
    # remaining graph budget. Unknown types are preserved, never remapped.
    kinds = sorted(
        {item["type"] for _, item, _ in primary}, key=lambda kind: (priorities.get(kind, 4), kind)
    )
    for relation in kinds:
        for _, item, nodes in primary:
            if item["type"] == relation and id(item) not in admitted:
                if append(item, nodes, primary_budget, count_omitted=False):
                    admitted.add(id(item))
                    break
    for _, item, nodes in sorted(primary, key=lambda row: row[0]):
        if id(item) not in admitted:
            append(item, nodes, primary_budget)
    # Across ALL documents, primary edges are admitted before geometry. The
    # supplemental additions may use at most 20% of the total graph budget.
    spatial_budget = (
        min(max_chars, len(json.dumps(result, ensure_ascii=False)) + max_chars // 5)
        if max_chars is not None
        else None
    )
    for item, nodes in pending:
        if not append(item, nodes, spatial_budget):
            result["filtered_spatial_edges"] += 1
    result["partial"] |= bool(result["omitted_edges"])
    return result


# Được gọi bởi: model_graph_context
def _prompt_graph_tables(graph):
    """Gộp các hàng và ô rời trong đồ thị lại thành bảng.

    Fold isolated row/cell branches into grids; keep externally referenced cells explicit."""
    nodes = {node["id"]: node for node in graph.get("nodes", [])}
    edges = graph.get("edges", [])
    removed = set()
    grids = []

    def common(records, exclude):
        return (
            {
                k: v
                for k, v in records[0].items()
                if k not in exclude and all(k in row and row[k] == v for row in records)
            }
            if records
            else {}
        )

    for table in nodes.values():
        if table.get("kind") != "table":
            continue
        row_edges = [e for e in edges if e["type"] == "HAS_ROW" and e["from_id"] == table["id"]]
        row_ids = {e["to_id"] for e in row_edges}
        cell_edges = [e for e in edges if e["type"] == "HAS_CELL" and e["from_id"] in row_ids]
        cell_ids = {e["to_id"] for e in cell_edges}
        internal = row_ids | cell_ids
        if not row_ids or not cell_ids or internal & removed or not internal <= nodes.keys():
            continue
        branch = row_edges + cell_edges
        # Folding must never erase a reference, semantic proposal or extra parent.
        if any(
            e not in branch for e in edges if e["from_id"] in internal or e["to_id"] in internal
        ):
            continue
        if len(row_edges) != len(row_ids) or len(cell_edges) != len(cell_ids):
            continue
        rows = [nodes[i] for i in row_ids]
        cells = [nodes[i] for i in cell_ids]
        if any(
            n.get("kind") != "table_row" or set(n) - {"id", "kind", "label", "row", "evidence_ids"}
            for n in rows
        ):
            continue
        if any(
            n.get("kind") != "table_cell"
            or set(n)
            - {"id", "kind", "label", "row", "column", "rowspan", "colspan", "evidence_ids"}
            for n in cells
        ):
            continue
        if any(type(n.get("row")) is not int for n in rows + cells):
            continue
        if len({n["row"] for n in rows}) != len(rows):
            continue
        if any(type(n.get("column")) is not int for n in cells):
            continue
        row_defaults = common(rows, {"id", "row"})
        cell_defaults = common(cells, {"id", "row", "column", "label", "rowspan", "colspan"})
        if any(set(n) - {"id", "row"} != set(row_defaults) for n in rows):
            continue
        if any(
            set(n) - {"id", "row", "column", "label", "rowspan", "colspan"} != set(cell_defaults)
            for n in cells
        ):
            continue
        row_relation = common(row_edges, {"from_id", "to_id", "type"})
        cell_relation = common(cell_edges, {"from_id", "to_id", "type"})
        if any(set(e) - {"from_id", "to_id", "type"} != set(row_relation) for e in row_edges):
            continue
        if any(set(e) - {"from_id", "to_id", "type"} != set(cell_relation) for e in cell_edges):
            continue
        cell_owner = {e["to_id"]: e["from_id"] for e in cell_edges}
        if any(nodes[cell_owner[c["id"]]]["row"] != c["row"] for c in cells):
            continue
        grid = []
        for row in sorted(rows, key=lambda n: n["row"]):
            entries = []
            for cell in sorted(
                (c for c in cells if cell_owner[c["id"]] == row["id"]), key=lambda n: n["column"]
            ):
                spans = [cell.get("rowspan", 1), cell.get("colspan", 1)]
                entries.append(
                    [cell["column"], cell.get("label", "")] + (spans if spans != [1, 1] else [])
                )
            grid.append([row["row"], entries])
        grids.append(
            dict(
                table_id=table["id"],
                row_defaults=row_defaults,
                cell_defaults=cell_defaults,
                HAS_ROW=row_relation,
                HAS_CELL=cell_relation,
                rows=grid,
            )
        )
        removed.update(internal)
    return dict(
        graph,
        nodes=[n for n in nodes.values() if n["id"] not in removed],
        edges=[e for e in edges if e["from_id"] not in removed and e["to_id"] not in removed],
    ), grids


# Được gọi bởi: model_graph_context
def _share_graph_values(graph):
    """Gom các thông tin lặp lại trong đồ thị để prompt ngắn hơn.

    Factor repeated metadata, preserving every node, relation and field value."""
    from collections import Counter

    counts = Counter()
    values = {}

    def signature(value):
        if (
            isinstance(value, (str, dict))
            or isinstance(value, list)
            and value
            and all(isinstance(v, (str, int, float, bool, type(None))) for v in value)
        ):
            encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            return encoded if len(encoded) >= 32 else None

    def visit(value):
        key = signature(value)
        if key:
            counts[key] += 1
            values[key] = value
        if isinstance(value, dict):
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(graph)
    selected = {}
    for key, count in counts.items():
        if count >= 2 and (count - 1) * len(key) > count * 18 + 40:
            selected[key] = len(selected)
    if not selected:
        return graph

    def replace(value):
        key = signature(value)
        if key in selected:
            return {"shared": selected[key]}
        if isinstance(value, dict):
            return {k: replace(v) for k, v in value.items()}
        if isinstance(value, list):
            return [replace(v) for v in value]
        return value

    packed = replace(graph)
    packed["shared_values"] = [values[key] for key in selected]
    packed["encoding"] = (
        packed.get("encoding", "")
        + " Objects {shared:n} reuse shared_values[n] exactly; expand them before interpreting fields or links."
    )
    return (
        packed
        if len(json.dumps(packed, ensure_ascii=False)) < len(json.dumps(graph, ensure_ascii=False))
        else graph
    )


# Được gọi bởi: contract_pipeline_service._review_messages
def model_graph_context(graph, sources=None):
    """Viết gọn phần đồ thị gửi cho Qwen mà không mất giá trị hay cạnh nào.

    Group repeated provenance and field names; preserve all values and edges."""

    def table(records):
        columns = list(dict.fromkeys(key for row in records for key in row))
        constants = (
            {
                key: records[0][key]
                for key in columns
                if key not in {"id", "from_id", "to_id"}
                and key in records[0]
                and all(key in row and row[key] == records[0][key] for row in records)
            }
            if records
            else {}
        )
        columns = [key for key in columns if key not in constants]
        return dict(
            columns=columns,
            constants=constants,
            rows=[[row.get(key) for key in columns] for row in records],
        )

    def shortest_groups(rows):
        choices = [[table(rows)]]
        for keys in [
            ("evidence_ids",),
            ("origin", "review_status", "role", "meaning"),
            ("reading_stream_id",),
            ("evidence_ids", "reading_stream_id"),
            ("page_number", "kind"),
        ]:
            groups = {}
            for row in rows:
                signature = json.dumps(
                    [row.get(key) for key in keys], ensure_ascii=False, sort_keys=True
                )
                groups.setdefault(signature, []).append(row)
            choices.append([table(group) for group in groups.values()])
        sparse = {}
        for row in rows:
            sparse.setdefault(tuple(sorted(row)), []).append(row)
        choices.append([table(group) for group in sparse.values()])
        return min(
            choices,
            key=lambda value: len(json.dumps(value, ensure_ascii=False, separators=(",", ":"))),
        )

    grids = []
    encoded = False
    inferred_bindings = False
    if sources is not None:
        graph, grids = _prompt_graph_tables(graph)
        nodes_by_id = {node["id"]: node for node in graph.get("nodes", [])}
        edges = []
        for edge in graph.get("edges", []):
            endpoints = [nodes_by_id.get(edge.get(k), {}) for k in ("from_id", "to_id")]
            bindings = [set(node.get("evidence_ids", [])) for node in endpoints]
            implied = sorted(set.intersection(*bindings) or set.union(*bindings))
            if implied and edge.get("evidence_ids") == implied:
                edge = {k: v for k, v in edge.items() if k != "evidence_ids"}
                inferred_bindings = True
            edges.append(edge)
        graph = dict(graph, edges=edges)

        def source_reference(value):
            if isinstance(value, dict):
                return {k: source_reference(v) for k, v in value.items()}
            if isinstance(value, list):
                return [source_reference(v) for v in value]
            if isinstance(value, str) and len(value) > 80:
                for source in sources:
                    text = source.get("text", "")
                    start = text.find(value)
                    if start < 0:
                        continue
                    reference = dict(source=source["evidence_id"])
                    if value != text:
                        reference["span"] = [start, start + len(value)]
                    if len(json.dumps(reference)) < len(json.dumps(value, ensure_ascii=False)):
                        return reference
            return value

        referenced = source_reference(graph)
        encoded = bool(grids) or referenced != graph
        graph = referenced
    by_kind = {}
    for edge in graph.get("edges", []):
        by_kind.setdefault(edge["type"], []).append(
            {key: value for key, value in edge.items() if key != "type"}
        )
    relations = {kind: shortest_groups(edges) for kind, edges in by_kind.items()}
    if sources is not None:
        for kind, edges in by_kind.items():
            groups = {}
            for edge in edges:
                fields = {k: v for k, v in edge.items() if k not in {"from_id", "to_id"}}
                signature = json.dumps(fields, ensure_ascii=False, sort_keys=True)
                constants, links = groups.setdefault(signature, (fields, {}))
                links.setdefault(edge["from_id"], []).append(edge["to_id"])
            adjacency = [
                dict(constants=constants, links=[[a, bs] for a, bs in links.items()])
                for constants, links in groups.values()
            ]
            size = lambda value: len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
            if size(adjacency) < size(relations[kind]):
                relations[kind] = adjacency
                encoded = True
    node_groups = {}
    for node in graph.get("nodes", []):
        node_groups.setdefault(node.get("kind"), []).append(node)
    packed = []
    for rows in node_groups.values():
        packed.extend(shortest_groups(rows))
    result = dict(
        nodes=dict(groups=packed),
        relations=relations,
        relation_legend=graph.get("relation_legend", {}),
        coverage={
            key: value
            for key, value in graph.items()
            if key not in {"nodes", "edges", "relation_legend"}
        },
    )
    if grids:
        result["table_grids"] = grids
    if inferred_bindings:
        result["edge_source_default"] = (
            "An edge without evidence_ids inherits the nonempty intersection of endpoint node evidence_ids; if the intersection is empty, use their union. Explicit evidence_ids override this default."
        )
    if encoded:
        result["encoding"] = (
            "Group constants apply to every row/link. links are [from_id,[to_ids]]. "
            "A value {source:E1} reuses that source passage verbatim; span:[start,end] selects its "
            "zero-based Unicode character interval, end exclusive. These are text references, not new facts. "
            "table_grids replace isolated HAS_ROW/HAS_CELL branches: rows are [row_number,cells]; "
            "cells are [column_number,text,rowspan?,colspan?], spans default to 1. "
            "Keep the native row/column numbers and merged cells. Row/cell defaults and HAS_ROW/HAS_CELL "
            "metadata apply throughout that grid. All other graph links remain explicit."
        )
    result = _share_graph_values(result) if sources is not None else result
    return result


# ========================================================================================
# BƯỚC 5: chia nhỏ nguồn và hỏi lại khi quá dài
# ========================================================================================


# Được gọi bởi: focus_answer_sources, request_answer_with_context_retry
def claim_verification_context(graph, sources, claims):
    """Lấy phần đồ thị và nguồn liên quan tới các ý cần kiểm tra lại.

    Scope a review to cited sources, without traversing shared page hubs."""
    selected = {identity for claim in claims for identity in claim.get("evidence_ids", [])}
    passages = [source for source in sources if source["evidence_id"] in selected]
    nodes = {node["id"]: node for node in graph.get("nodes", [])}
    if not any(item.get("evidence_ids") for item in [*nodes.values(), *graph.get("edges", [])]):
        return graph, passages  # Legacy contexts without bindings cannot be safely narrowed.
    edges = []
    for edge in graph.get("edges", []):
        endpoints = [
            set(nodes.get(edge.get(key), {}).get("evidence_ids", []))
            for key in ("from_id", "to_id")
        ]
        bound = [ids for ids in endpoints if ids]
        # Shared page/section parents aggregate many sources. Their bindings
        # must not admit every sibling edge when just one leaf is requested.
        structural = edge.get("type") in {
            "CONTAINS",
            "HAS_EVIDENCE",
            "HAS_ROW",
            "HAS_CELL",
            "NEXT",
            "HAS_VISUAL",
            "APPEARS_IN",
            "LEFT_OF",
            "ABOVE",
            "NEAR",
        }
        bindings = set(edge.get("evidence_ids", []))
        if bound and (structural or not bindings):
            include = all(ids.intersection(selected) for ids in bound)
        else:
            include = not bindings or bool(bindings.intersection(selected))
        if include:
            edges.append(edge)
    keep = {key for edge in edges for key in (edge["from_id"], edge["to_id"])}
    keep.update(
        node["id"]
        for node in nodes.values()
        if node.get("kind") == "evidence" and selected.intersection(node.get("evidence_ids", []))
    )
    kinds = {edge["type"] for edge in edges}
    focused = dict(
        graph,
        nodes=[node for key, node in nodes.items() if key in keep],
        edges=edges,
        relation_legend={k: v for k, v in graph.get("relation_legend", {}).items() if k in kinds},
        verification_scope=dict(
            source_ids=sorted(selected),
            original_nodes=len(nodes),
            original_edges=len(graph.get("edges", [])),
        ),
    )
    return focused, passages


# Được gọi bởi: answer_source_packets
def focus_answer_sources(payload, parts, previous_claims=()):
    """Khi sửa câu trả lời, chỉ giữ các nguồn cần cho phần đang sửa.

    Limit a repair to its ranked sources and direct semantic dependencies."""
    wanted = {identity for part in parts for identity in part.get("source_ids", [])}
    part_ids = {part["id"] for part in parts}
    wanted.update(
        identity
        for claim in previous_claims
        if part_ids.intersection(claim.get("part_ids", []))
        for identity in claim.get("evidence_ids", [])
    )
    if not wanted:
        return payload
    graph = payload.get("graph_context") or {}
    nodes = {node["id"]: node for node in graph.get("nodes", [])}
    seeds = set(wanted)
    for edge in graph.get("edges", []):
        if edge.get("type") not in set(SEMANTIC_EDGE_TYPES) | set(RETRIEVAL_EDGE_TYPES) | set(
            VISUAL_SOURCE_EDGE_TYPES
        ) | {"HAS_CAPTION"}:
            continue
        a = nodes.get(edge.get("from_id"), {}).get("evidence_ids", [])
        b = nodes.get(edge.get("to_id"), {}).get("evidence_ids", [])
        if seeds.intersection(a):
            wanted.update(b)
        if seeds.intersection(b):
            wanted.update(a)
    focused, sources = claim_verification_context(
        graph, payload["evidence"], [dict(evidence_ids=sorted(wanted))]
    )
    if not sources:
        return payload
    return dict(payload, evidence=sources, graph_context=focused)


# Được gọi bởi: request_answer_with_context_retry
def split_linked_visual_sources(sources):
    """Chia nguồn thành hai phần, giữ hình và chữ liên quan ở cùng một phần; không chia được thì trả về None.

    Keep figure sources and their linked text together when splitting context."""
    parent = {s["evidence_id"]: s["evidence_id"] for s in sources}

    def root(identity):
        while parent[identity] != identity:
            identity = parent[identity]
        return identity

    for source in sources:
        for link in source.get("visual_context", []):
            target = link.get("figure_evidence_id")
            if target in parent:
                parent[root(source["evidence_id"])] = root(target)
    groups = {}
    for source in sources:
        groups.setdefault(root(source["evidence_id"]), []).append(source)
    if len(groups) < 2:
        return None
    batches = [[], []]
    sizes = [0, 0]
    for group in groups.values():
        index = 0 if sizes[0] <= sizes[1] else 1
        batches[index].extend(group)
        sizes[index] += sum(len(s.get("text", "")) + 180 for s in group)
    return batches if all(batches) else None


# Được gọi bởi: request_answer_with_context_retry, generate_checked_answer
def answer_source_packets(sources, parts, graph):
    """Đóng gói nguồn cho từng ý của câu hỏi, nguồn dùng chung chỉ ghi một lần.

    Share source scopes once; question facets are requests, never source facts."""
    scopes = []
    by_scope = {}
    source_scope = {}
    nodes = {n["id"]: n for n in graph.get("nodes", [])}
    owners = {}
    for edge in graph.get("edges", []):
        owner = nodes.get(edge.get("from_id"), {})
        if (
            not owner
            or edge.get("type") != "HAS_EVIDENCE"
            or owner.get("kind") in {"document", "page", "evidence"}
        ):
            continue
        for identity in nodes.get(edge.get("to_id"), {}).get("evidence_ids", []):
            owners.setdefault(identity, []).append(owner["id"])
    for source in sources:
        fields = {
            k: source[k]
            for k in (
                "document_id",
                "version_id",
                "original_name",
                "heading_path",
                "reading_stream_id",
                "reading_stream_kind",
                "parent_reading_stream_id",
            )
            if source.get(k) is not None
        }
        if owners.get(source["evidence_id"]):
            fields["owner_node_ids"] = owners[source["evidence_id"]]
        # Missing structural ownership must not group all blocks on one page.
        if not fields.get("heading_path") and not fields.get("reading_stream_id"):
            fields["unresolved_source_scope"] = source.get("chunk_id", source["evidence_id"])
        identity = json.dumps(fields, sort_keys=True, ensure_ascii=False)
        if identity not in by_scope:
            by_scope[identity] = len(scopes)
            scopes.append(dict(id=f"S{len(scopes) + 1}", scope=fields, source_ids=[]))
        scope = scopes[by_scope[identity]]
        scope["source_ids"].append(source["evidence_id"])
        source_scope[source["evidence_id"]] = scope["id"]
    packets = []
    available = set(source_scope)
    for part in parts:
        direct = [identity for identity in part.get("source_ids", []) if identity in available]
        focused = (
            focus_answer_sources(
                dict(evidence=sources, graph_context=graph), [dict(part, source_ids=direct)]
            )
            if direct
            else {}
        )
        related = [
            s["evidence_id"] for s in focused.get("evidence", []) if s["evidence_id"] not in direct
        ]
        packets.append(
            dict(
                part_id=part["id"],
                query_scope=part.get("query_scope", {}),
                direct_source_ids=direct,
                related_source_ids=related,
                scope_ids=list(dict.fromkeys(source_scope[i] for i in [*direct, *related])),
            )
        )
    documents = []
    contexts = []

    def reference(records, fields, prefix):
        for record in records:
            if record["fields"] == fields:
                return record["id"]
        identity = f"{prefix}{len(records) + 1}"
        records.append(dict(id=identity, fields=fields))
        return identity

    compact = []
    for scope in scopes:
        fields = scope["scope"]
        document = {
            k: fields[k] for k in ("document_id", "version_id", "original_name") if k in fields
        }
        context = {
            k: fields[k]
            for k in (
                "heading_path",
                "reading_stream_id",
                "reading_stream_kind",
                "parent_reading_stream_id",
            )
            if k in fields
        }
        item = dict(
            id=scope["id"],
            document_ref=reference(documents, document, "D"),
            context_ref=reference(contexts, context, "C"),
            source_ids=scope["source_ids"],
        )
        if fields.get("owner_node_ids"):
            item["owner_node_ids"] = fields["owner_node_ids"]
        if "unresolved_source_scope" in fields:
            item["scope_unknown"] = True
        compact.append(item)
    return dict(parts=packets, documents=documents, contexts=contexts, source_scopes=compact)


# Được gọi bởi: generate_checked_answer, file pilot_mainflow
def request_answer_with_context_retry(request_model, payload, *, parallel=True, synthesize=True):
    """Gọi Qwen trả lời; quá dài hoặc máy chủ lỗi thì rút ngắn, rồi chia nguồn thành nhóm và gộp kết quả.

    Retry shorter output, then map source-bound groups with bounded concurrency.

    Reducing output cannot fit a prompt larger than the entire context. In that
    case split passages, never truncate them or substitute fabricated answers.
    Reduce synthesizes mapped findings against their original cited sources.
    """
    try:
        return request_model("contract_qa", payload)
    except QwenContextLimitError as error:
        overflow = error
        retry = dict(
            payload,
            answer_detail="concise",
            max_output_tokens=max(64, min(2048, error.output_tokens // 2)),
        )
        if not getattr(error, "preflight", False):
            try:
                return request_model("contract_qa", retry)
            except QwenContextLimitError as second_error:
                overflow = second_error
        sources = retry["evidence"]
        if len(sources) < 2:
            raise overflow
    except QwenServerError:
        depth = int(payload.get("_server_split_depth", 0))
        if depth >= 2 or len(payload.get("evidence", [])) < 2:
            raise
        # A smaller source-bound request may avoid a server-side failure. Do
        # not assume the cause is context length or retry indefinitely.
        retry = dict(
            payload,
            _server_split_depth=depth + 1,
            max_output_tokens=payload.get(
                "max_output_tokens", getattr(settings, "QWEN_ANSWER_MAX_TOKENS", 8192)
            ),
        )
        sources = retry["evidence"]
    enabled = getattr(settings, "A2_MAP_REDUCE_ENABLED", False)
    # Keep independent documents apart: a condition in one document must not
    # become a missing property of another simply because both share a keyword.
    documents = {}
    for source in sources:
        identity = (
            source.get("document_id") or source.get("version_id") or source.get("submission_id")
        )
        documents.setdefault(identity, []).append(source)
    middle = len(sources) // 2
    visual_batches = split_linked_visual_sources(sources) if retry.get("use_images") else None
    batches = (
        list(documents.values())
        if enabled and len(documents) > 1
        else (visual_batches or [sources[:middle], sources[middle:]])
    )
    children = []
    for batch in batches:
        graph, _ = claim_verification_context(
            retry.get("graph_context") or {},
            sources,
            [dict(evidence_ids=[s["evidence_id"] for s in batch])],
        )
        child = dict(
            retry,
            evidence=batch,
            graph_context=dict(graph, partial=True),
            coverage=dict(retry.get("coverage", {}), partial=True),
            instruction=retry.get("instruction", "")
            + (
                " This is one source batch of a larger retrieval. Return only claims supported by this batch. "
                "Do not claim that information is absent from the whole document or other batches. "
                "Leave parts unsupported by this batch unanswered; other batches will be read separately."
            ),
        )
        available = {s["evidence_id"] for s in batch}
        parts = retry.get("answer_parts", [])
        relevant = [
            p for p in parts if not p.get("source_ids") or available.intersection(p["source_ids"])
        ]
        if parts:
            child = dict(
                child,
                answer_parts=relevant,
                coverage=dict(child["coverage"], requested_parts=[p["question"] for p in relevant]),
            )
        child["source_packets"] = answer_source_packets(batch, child.get("answer_parts", []), graph)
        children.append(child)
    # Only this level owns a pool. Recursive splits run inside these workers,
    # so a long document cannot create unbounded requests or nested executors.
    workers = (
        min(len(children), max(1, int(getattr(settings, "A2_MAP_WORKERS", 2))))
        if enabled and parallel
        else 1
    )

    def read(child):
        started = time.perf_counter()
        try:
            response = request_answer_with_context_retry(
                request_model, child, parallel=False, synthesize=False
            )
        except QwenGatewayError as error:
            return dict(
                answer="",
                citation_claims=[],
                _error=error,
                qwen_outputs=getattr(error, "qwen_outputs", []),
                answer_notes=[
                    dict(
                        text="Một nhóm nguồn chưa đọc được do lỗi dịch vụ; phần trả lời có thể chưa đầy đủ.",
                        evidence_ids=[s["evidence_id"] for s in child["evidence"]],
                    )
                ],
                generation_input=dict(
                    state="map_failed",
                    processed_source_ids=[],
                    map_elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
                    error_type=type(error).__name__,
                ),
            )
        allowed = {s["evidence_id"] for s in child["evidence"]}
        if any(
            not set(c.get("evidence_ids", [])) <= allowed
            for c in response.get("citation_claims", [])
        ):
            raise QwenGatewayError("A source map cited evidence outside its assigned source group.")
        return dict(
            response,
            generation_input=dict(
                response.get("generation_input", {}),
                map_elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
            ),
        )

    if workers > 1:
        with ContextPool(max_workers=workers, thread_name_prefix="a2-source-map") as pool:
            responses = list(pool.map(read, children))
    else:
        responses = []
        for child in children:
            if not enabled and retry.get("answer_parts"):
                covered = {
                    p
                    for response in responses
                    for claim in response.get("citation_claims", [])
                    for p in claim.get("part_ids", [])
                }
                pending = [p for p in retry["answer_parts"] if p["id"] not in covered]
                if not pending:
                    break
                child = dict(
                    child,
                    answer_parts=pending,
                    source_packets=answer_source_packets(
                        child["evidence"], pending, child["graph_context"]
                    ),
                )
            responses.append(read(child))
    if all("_error" in response for response in responses):
        raise responses[0]["_error"]
    processed = list(
        dict.fromkeys(
            identity
            for batch, response in zip(batches, responses)
            for identity in response.get("generation_input", {}).get(
                "processed_source_ids", [s["evidence_id"] for s in batch]
            )
        )
    )
    claims = []
    for response in responses:
        for claim in response.get("citation_claims", []):
            if claim not in claims:
                claims.append(claim)
    combined = dict(claims=claims)
    answer = render_cited_claims(combined, sources) if claims else ""
    claims = combined["claims"]
    combined_result = dict(
        answer=answer,
        citation_claims=claims,
        insufficient_evidence=not claims,
        answer_part_coverage=[
            dict(
                part,
                status="answered"
                if any(part["id"] in c.get("part_ids", []) for c in claims)
                else "unavailable",
            )
            for part in retry.get("answer_parts", [])
        ],
        citation_analysis=[item for r in responses for item in r.get("citation_analysis", [])],
        answer_notes=[item for r in responses for item in r.get("answer_notes", [])],
        qwen_outputs=[item for r in responses for item in r.get("qwen_outputs", [])],
        generation_input=dict(
            evidence_ids=[s["evidence_id"] for s in sources],
            context_retry="parallel_source_maps"
            if enabled
            else "shorter_output_then_source_batches",
            map_workers=workers,
            reduce="source_bound_claim_merge",
            requested_output_tokens=retry["max_output_tokens"],
            processed_source_ids=processed,
            unread_source_ids=[
                s["evidence_id"] for s in sources if s["evidence_id"] not in processed
            ],
            batches=[r.get("generation_input", {}) for r in responses],
        ),
    )
    if enabled and synthesize and claims and payload.get("check_completeness"):
        graph, selected = claim_verification_context(
            payload.get("graph_context") or {}, sources, claims
        )
        reduction = dict(
            retry,
            evidence=selected,
            graph_context=graph,
            mapped_findings=claims,
            source_packets=answer_source_packets(selected, retry.get("answer_parts", []), graph),
            instruction=payload.get("instruction", "")
            + (
                " Synthesize the mapped findings against the original passages. Mapped findings are "
                "unverified proposals, not evidence. Retain only details the cited source establishes "
                "for the requested subject. Do not transfer a fact between documents without an explicit "
                "applicability link. Reconcile duplicate findings and preserve source conditions. "
                "For unsupported details, answer the supported portion and state what remains unknown."
            ),
        )
        result = request_answer_with_context_retry(
            request_model, reduction, parallel=False, synthesize=False
        )
        return dict(
            result,
            answer_notes=combined_result["answer_notes"] + result.get("answer_notes", []),
            qwen_outputs=combined_result["qwen_outputs"] + result.get("qwen_outputs", []),
            generation_input=dict(
                combined_result["generation_input"],
                reduce="model_synthesis_with_original_sources",
                reduce_input=result.get("generation_input", {}),
            ),
        )
    return combined_result


# ========================================================================================
# CẢ LUỒNG: sinh câu trả lời và kiểm tra con số, nguồn
# ========================================================================================


NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


# Được gọi bởi: generate_checked_answer
def unsupported_values(claims, evidence):
    """Tìm các số trong câu trả lời không có trong nguồn được trích.

    Numbers in a claim that appear in none of the sources it cites."""

    def forms(text):
        found = NUMBER.findall(text)
        return {n.replace(",", ".") for n in found} | {re.sub("[.,]", "", n) for n in found}

    texts = {}
    for source in evidence:
        meta = source.get("structure_metadata") or {}
        parts = (
            source.get("text"),
            source.get("caption_text"),
            meta.get("caption_text"),
            meta.get("in_image_text"),
        )
        texts[source["evidence_id"]] = " ".join(
            p if isinstance(p, str) else " ".join(map(str, p)) for p in parts if p
        )
    flagged = []
    for claim in claims:
        known = set().union(
            *(forms(texts.get(identity, "")) for identity in claim.get("evidence_ids", [])), set()
        )
        missing = [
            n
            for n in dict.fromkeys(NUMBER.findall(re.sub(r"\[E\d+\]", "", claim.get("text", ""))))
            if n.replace(",", ".") not in known and re.sub("[.,]", "", n) not in known
        ]
        if missing:
            flagged.append(
                dict(
                    text=claim.get("text", ""),
                    evidence_ids=claim.get("evidence_ids", []),
                    values=missing,
                )
            )
    return flagged


# Được gọi bởi: answer_from_sources, contract_search_service.search_contract
def generate_checked_answer(payload, request_model=None, progress=None):
    """Cho Qwen viết câu trả lời rồi kiểm tra trích dẫn, số liệu và nội dung; chưa đạt thì sửa một lần, vẫn sai thì chỉ hiện nguồn.

    One generation with inline caveats; validate source bindings without a judge call."""
    model = request_model or request_qwen
    evidence = [
        s
        for s in payload["evidence"]
        if s.get("text", "").strip()
        or (
            s.get("layout_type") == "figure"
            and (
                s.get("caption_text")
                or (s.get("structure_metadata") or {}).get("caption_text")
                or (s.get("structure_metadata") or {}).get("in_image_text")
                or (s.get("structure_metadata") or {}).get("summary_description")
            )
        )
        or (payload.get("use_images") and s.get("image_path"))
    ]
    coverage = payload.get("coverage", {})
    contexts = (
        [coverage.get("graph_context", {})]
        + coverage.get("graph_contexts", [])
        + [
            item.get("coverage", {}).get("graph_context", {})
            for item in coverage.get("version_details", [])
        ]
    )
    evidence = graph_source_order(contexts, evidence)
    graph = payload.get("graph_context")
    if graph is None:
        graph = bind_graph_context(contexts, evidence, query=payload.get("query", ""))
    planned = coverage.get("answer_parts") or [
        dict(question=q) for q in dict.fromkeys(coverage.get("requested_parts", []))
    ]
    parts = [dict(p, id=f"P{i}") for i, p in enumerate(planned, 1)]
    for ordinal, part in enumerate(parts, 1):
        ranked = []
        for source in evidence:
            ranks = [
                h["rank"]
                for h in source.get("retrieval_hints", [])
                if h.get("part") == ordinal and type(h.get("rank")) is int
            ]
            if ranks:
                ranked.append((min(ranks), source["evidence_id"]))
        if ranked:
            part["source_ids"] = [identity for _, identity in sorted(ranked)]
    payload = dict(
        payload,
        evidence=evidence,
        coverage=generation_coverage(coverage),
        graph_context=graph,
        answer_parts=parts,
        source_packets=answer_source_packets(evidence, parts, graph),
        answer_format="cited_claims",
        answer_detail=payload.get("answer_detail", "explanatory"),
        analyze_citations=False,
        check_completeness=True,
        inline_review=True,
        source_pods=True,
    )
    result = dict(
        answer=source_excerpt(evidence),
        answer_text="Chưa tổng hợp được; bạn có thể đối chiếu các đoạn nguồn bên dưới.",
        generation_status="source_excerpt",
        citation_check=dict(valid=False),
        generation_calls=[],
        qwen_outputs=[],
        generation_diagnostics=dict(state="requested"),
    )

    def support_check(response):
        """Qwen checks each paragraph against only the passages it cites. On 51 evaluation questions the
        answer cited Điều 39 for what Điều 42 says, and gave a reason ("vì chúng vẫn còn hiệu lực") no
        passage states; matching numbers caught neither."""
        claims = response.get("citation_claims", [])
        if not getattr(settings, "A2_VERIFY_CLAIMS", True) or not claims:
            return []
        by_id = {s["evidence_id"]: s for s in evidence}
        unsupported = []
        for claim in claims:
            verdict = model(
                "verify_claim",
                dict(
                    claim=claim["text"],
                    passages=[
                        dict(label=source_label(by_id[i]), text=by_id[i].get("text", ""))
                        for i in claim["evidence_ids"]
                        if i in by_id
                    ],
                ),
            )
            result["qwen_outputs"].extend(
                dict(item, stage="verification") for item in verdict.get("qwen_outputs", [])
            )
            if not verdict.get("supported"):
                unsupported.append(dict(claim=claim["text"], reason=verdict.get("reason", "")))
        return unsupported

    try:
        # Malformed citations, a number absent from the cited sources or a paragraph its cited passages do
        # not support get one repair. What survives the repair is withheld and the law itself is shown.
        feedback = ""
        numbers = []
        unsupported = []
        response = {}
        for attempt in range(2):
            stage = "citation_repair" if attempt else "answer"
            if progress:
                progress("repairing_citations" if attempt else "generating")
            sent = dict(payload, repair_feedback=feedback)
            if attempt:
                sent["previous_answer"] = response.get("answer", "")
            response = request_answer_with_context_retry(model, sent)
            result["qwen_outputs"].extend(
                dict(item, stage=stage) for item in response.get("qwen_outputs", [])
            )
            result["generation_calls"].append(
                dict(
                    response.get(
                        "generation_input", dict(evidence_ids=[s["evidence_id"] for s in evidence])
                    ),
                    stage=stage,
                )
            )
            answer = response["answer"]
            if response.get("insufficient_evidence"):
                if not attempt and evidence:
                    feedback = "Re-examine the supplied passages and table headers. If the exact entity, metric, or premise asked about is absent, keep claims=[] instead of substituting a different entity; otherwise answer only supported parts and state the remaining gaps."
                    continue
                result.update(
                    answer=answer,
                    answer_text=answer,
                    generation_status="abstained",
                    generation_diagnostics=dict(state="insufficient_evidence"),
                )
                return result
            check = validate_answer(answer, evidence)
            if not check["valid"]:
                if attempt:
                    break
                feedback = "Repair source IDs/citation format only: " + ", ".join(
                    check.get("failures", [])
                )
                continue
            numbers = ungrounded_numbers(answer, evidence)
            unsupported = [] if numbers else support_check(response)
            if attempt or not (numbers or unsupported):
                break
            feedback = " ".join(
                part
                for part in (
                    "Every number you write must appear in a passage that sentence cites, including article numbers: "
                    + ", ".join(numbers)
                    + " do not. Correct them from the cited passage or leave them out."
                    if numbers
                    else "",
                    "These paragraphs are not supported by the passages they cite: "
                    + "; ".join(f'"{u["claim"][:300]}" ({u["reason"]})' for u in unsupported)
                    + ". Cite the passage that actually states each fact, or remove what no passage states. "
                    "Add no reason, legal status or condition the passages do not state."
                    if unsupported
                    else "",
                )
                if part
            )
        result["citation_check"] = check
        if not check["valid"]:
            result["generation_diagnostics"] = dict(
                state="citation_validation_failed", failures=check.get("failures", [])
            )
            return result
        claims = response.get("citation_claims", [])
        cited = list(dict.fromkeys(identity for c in claims for identity in c["evidence_ids"]))
        if numbers or unsupported:
            # Content the cited sources do not hold survived one repair: show the law itself, not the prose.
            # Retrieval ranked the right article first in 40 of 40 evaluation questions; Qwen's own choice of
            # article was wrong in several, so the best-ranked articles lead and Qwen's citations follow.
            # E1, E2… follow retrieval rank; graph ordering may have moved them.
            ranked = sorted(
                evidence,
                key=lambda s: (
                    int(s["evidence_id"][1:]) if s["evidence_id"][1:].isdigit() else 10**6
                ),
            )
            shown = list(
                {
                    s["evidence_id"]: s
                    for s in [*ranked[:3], *(s for s in ranked if s["evidence_id"] in cited)]
                }.values()
            )[:5]
            result.update(
                answer=source_excerpt(shown),
                answer_text="Câu trả lời tổng hợp có nội dung không tìm thấy trong nguồn được trích nên không được hiển thị. "
                "Nguyên văn các điều luật liên quan:\n\n"
                + "\n\n".join(f"{source_label(s)}\n{s.get('text', '')}" for s in shown),
                generation_status="source_excerpt",
                answer_source_ids=[s["evidence_id"] for s in shown],
                generation_diagnostics=dict(
                    state="unsupported_content_withheld",
                    numbers=numbers,
                    unsupported=[u["reason"] for u in unsupported],
                ),
            )
            return result
        by_id = {s["evidence_id"]: s for s in evidence}

        def labelled(claim):
            labels = [
                label
                for label in dict.fromkeys(
                    source_label(by_id[i]) for i in claim["evidence_ids"] if i in by_id
                )
                if label
            ]
            return claim["text"].strip() + (" (" + "; ".join(labels) + ")" if labels else "")

        notes = response.get("answer_notes", [])
        diagnostics = dict(
            state="generated",
            self_review="inline_model_uncertainty_not_verified",
            claim_support="checked_by_model"
            if getattr(settings, "A2_VERIFY_CLAIMS", True)
            else "not_checked",
        )
        missing = [
            p["question"]
            for p in response.get("answer_part_coverage", [])
            if p.get("status") != "answered"
        ]
        if missing:
            diagnostics["completeness_warning"] = dict(complete=False, missing_parts=missing)
        values = unsupported_values(claims, evidence)
        if values:
            diagnostics["value_warning"] = dict(
                claims=values, scope="numbers_not_found_in_cited_sources"
            )
        if notes:
            diagnostics["review_warning"] = dict(
                reason="\n".join(n["text"] for n in notes),
                claim_checks=[],
                unavailable=False,
                scope="inline_model_uncertainty_not_proof_of_truth",
            )
        result.update(
            answer=answer,
            answer_text="\n\n".join(labelled(c) for c in claims)
            if claims
            else re.sub(r"\s*\[E\d+\]", "", answer),
            generation_status="generated",
            generation_diagnostics=diagnostics,
            answer_notes=notes,
            citation_analysis=response.get("citation_analysis", []),
            answer_quotes=list(
                {
                    (q["evidence_id"], q["quote"]): q for c in claims for q in c.get("quotes", [])
                }.values()
            ),
            answer_source_ids=cited,
            answer_source_labels={i: source_label(by_id[i]) for i in cited if i in by_id},
            answer_part_coverage=response.get("answer_part_coverage", []),
        )
    except (QwenGatewayError, KeyError, TypeError) as error:
        result["qwen_outputs"].extend(
            dict(item, stage="failed") for item in getattr(error, "qwen_outputs", [])
        )
        state = "gateway_unavailable"
        if isinstance(error, QwenIncompleteAnswerError):
            state = "output_limit_reached"
        elif isinstance(error, QwenContextLimitError):
            state = "context_limit_exceeded"
        elif getattr(error, "qwen_outputs", []):
            state = "response_rejected"
        result["generation_diagnostics"] = dict(
            state=state, error_type=type(error).__name__, reason=str(error)[:500]
        )
        if isinstance(error, QwenContextLimitError):
            result["generation_diagnostics"].update(
                context_capacity=error.capacity,
                prompt_tokens=error.prompt_tokens,
                requested_output_tokens=error.output_tokens,
            )
    return result


# Được gọi bởi: file pilot_mainflow, pilot_mainflow.retrieve,
#   knowledge_search_service.search_knowledge
def answer_from_sources(query, citations, coverage, progress=None, instruction=None):
    """Từ các đoạn đã tìm được, chuẩn bị prompt và lấy câu trả lời có trích dẫn."""
    eligible = eligible_answer_sources(citations)
    # Retrieval already selected relevant, source-bound chunks and expansions.
    # Do not cut away their conditions again for generation.
    evidence = [dict(c, text=c.get("text", "")) for c in distinct_document_passages(eligible)]
    prompt_coverage = generation_coverage(coverage)
    quality = dict(accepted=bool(evidence), scope="source_availability_not_semantic_verification")
    result = dict(
        answer=source_excerpt(evidence)
        if evidence
        else "Chưa tìm thấy bằng chứng trong kho tài liệu đã trích xuất.",
        generation_status="source_excerpt" if evidence else "abstained",
        generation_diagnostics={"state": "insufficient_evidence"},
        quality_gate=quality,
        citation_check={"valid": False},
        generation_calls=[],
    )
    if not evidence:
        return result
    if all(c.get("evidence_kind") == "expert_question" for c in evidence):
        result.update(
            answer="Chỉ tìm thấy câu hỏi đã lưu, chưa có câu trả lời hoặc bằng chứng để kết luận.",
            generation_status="abstained",
        )
        return result
    payload = dict(
        query=query,
        evidence=evidence,
        coverage=prompt_coverage,
        answer_format="cited_claims",
        answer_detail="explanatory",
        use_images=needs_source_images(coverage.get("query_planning", {}), evidence),
        instruction="Answer each requested part with the relevant source-supported explanation and conditions. For a visual question, first read the text linked to each figure, including OCR, captions and nearby explanation, to understand the subject and answer in full; then check that the actual image supports the visual claim and the requested subject. Cite supporting text for factual details and the observed figure for visual claims. Keep documents, versions and subjects distinct; describe disagreements rather than merging them into one assertion. Nearby text and captions are only candidates; compare their positions and the actual source image and state uncertainty if unclear. RELATED_PASSAGE is similarity, not a proven reference. For a requested image cite its figure source ID; a text passage is not proof that an image was selected. Use the graph internally to interpret the sources; keep retrieval details out of the answer.",
    )
    if instruction:
        payload["instruction"] = instruction
    if any(
        c.get("evidence_kind") in {"expert_opinion", "expert_question", "expert_unit"}
        for c in evidence
    ):
        payload["expert_policy"] = EXPERT_INSTRUCTION
    graph_contexts = (
        [coverage.get("graph_context", {})]
        + coverage.get("graph_contexts", [])
        + [
            item.get("coverage", {}).get("graph_context", {})
            for item in coverage.get("version_details", [])
        ]
    )
    result["graph_context"] = payload["graph_context"] = bind_graph_context(
        graph_contexts, evidence, query=query
    )
    result.update(generate_checked_answer(payload, progress=progress))
    return result
