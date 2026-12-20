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
from .search_evidence_service import EXPERT_INSTRUCTION
import json
import re
from django.conf import settings
from ai.ai_extract import SEMANTIC_EDGE_TYPES, RETRIEVAL_EDGE_TYPES, VISUAL_SOURCE_EDGE_TYPES

# Facts about a whole document, printed once in its header in the answer prompt.
DOCUMENT_FIELDS = ("legal_status", "legal_note")
DOCUMENT_FIELD_LABELS = dict(legal_status="Legal status", legal_note="Legal note")


# ========================================================================================
# BƯỚC 1: chọn và sắp xếp nguồn để trả lời
# ========================================================================================


# Được gọi bởi: answer_from_sources, knowledge_search_service._retrieve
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


# Được gọi bởi: answer_from_sources, file pilot_mainflow,
#   contract_search_service._answer_from_citations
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


# Được gọi bởi: _pod_record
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


# Được gọi bởi: answer_source_pods, render_source_pods
def _document_key(source):
    """Chuỗi nhận ra một tài liệu và phiên bản của nó."""
    return json.dumps(
        [source.get(k) for k in ("document_id", "version_id", "original_name")],
        ensure_ascii=False,
    )


# The table grid of a source in one of these states cannot be trusted.
UNREAD_TABLE_STATES = {"unresolved", "unavailable", "rejected", "failed"}


# Được gọi bởi: _pod_record
def _add_review_notes(record, source, metadata):
    """Ghi các cảnh báo: chữ OCR chưa đối chiếu, hình chỉ đứng gần, ô bảng có thể sai."""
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
    review = metadata.get("table_structure_review") or {}
    if review.get("structure_warnings"):
        record["table_structure_warnings"] = review["structure_warnings"]
        record["table_structure_warning_note"] = (
            "Table cell boundaries may be inaccurate; do not assume values within a merged cell belong to the same column. Check the original source when assigning values."
        )
    if metadata.get("table_structure_status") in UNREAD_TABLE_STATES:
        record["table_structure_status"] = metadata["table_structure_status"]
        record["table_structure_reason"] = review.get("reason", "")
        record["table_interpretation"] = (
            "Original OCR only; row/column associations are unverified. Consult the source image."
        )


# Được gọi bởi: _pod_record
def _add_figure(record, source, metadata):
    """Ghi chú thích, nhãn trong ảnh và mô tả nếu nguồn là hình."""

    def either(key):
        return metadata.get(key) or source.get(key)

    caption, labels = either("caption_text"), either("in_image_text")
    is_figure = "figure" in (source.get("layout_type"), metadata.get("layout_type"))
    if not (is_figure or caption or metadata.get("in_image_text")):
        return
    record["layout_type"] = "figure"
    if caption:
        record["caption_text"] = caption
    if labels:
        record["in_image_text"] = labels
    if either("summary_description"):
        record["summary_description"] = either("summary_description")
    if not record.get("text"):
        listed = ", ".join(labels) if isinstance(labels, list) else str(labels or "")
        record["text"] = f"[{caption or 'Hình ảnh kỹ thuật'}]" + (
            f"\nNhãn trong ảnh: {listed}" if listed else ""
        )


# Được gọi bởi: _pod_record
def _add_table_grid(record, text, metadata):
    """Bảng đã dựng đủ chữ như bản gốc thì gửi lưới hàng, cột thay cho chữ."""
    rows = metadata.get("table_rows")
    if metadata.get("table_structure_status") in UNREAD_TABLE_STATES:
        return
    if not isinstance(rows, list) or not rows or not all(isinstance(row, list) for row in rows):
        return
    flattened = " ".join(str(cell) for row in rows for cell in row if cell is not None)
    if re.sub(r"\s+", "", flattened) != re.sub(r"\s+", "", text):
        return
    record.pop("text")
    record["table_rows"] = rows
    cells = metadata.get("table_cells", [])
    headers = sorted({c["row"] for c in cells if c.get("header") and type(c.get("row")) is int})
    if headers:
        record["table_header_rows"] = headers
    spans = [
        {k: c[k] for k in ("row", "column", "rowspan", "colspan") if k in c}
        for c in cells
        if c.get("rowspan", 1) != 1 or c.get("colspan", 1) != 1
    ]
    if spans:
        record["merged_cells"] = spans


# Được gọi bởi: answer_source_pods
def _pod_record(source, opening, mixed):
    """Một nguồn trong prompt: chữ, tiêu đề, xuất xứ, cảnh báo, hình hoặc bảng."""
    from ai.ai_extract.services.document_structure_service import table_context

    text = source.get("text", "")
    metadata = source.get("structure_metadata") or {}
    record = dict(id=source["evidence_id"], text=text)
    if opening and not metadata.get("table_rows"):
        title, body = split_title(text, opening)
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
        if source.get(key) is not None and (key != "evidence_kind" or mixed):
            record[key] = source[key]
    _add_review_notes(record, source, metadata)
    _add_figure(record, source, metadata)
    _add_table_grid(record, text, metadata)
    context = table_context(source)
    if context:
        record["table_context"] = context
    return record


# Được gọi bởi: _source_links
def _source_link(edge, left, right, allowed, sources):
    """Đổi một cạnh đồ thị thành quan hệ giữa các mã nguồn; hai đầu không có nguồn khác nhau thì trả về None."""
    from_ids, to_ids = (set(n.get("evidence_ids", [])) & allowed for n in (left, right))
    if not from_ids or not to_ids:
        return None
    semantic = edge["type"] in SEMANTIC_EDGE_TYPES
    labels = left.get("label"), right.get("label")
    if from_ids == to_ids and not (semantic and all(labels) and labels[0] != labels[1]):
        return None
    link = dict(from_sources=sorted(from_ids), to_sources=sorted(to_ids))
    for key in (
        "type",
        "predicate",
        "review_status",
        "relation_semantics",
        "score_semantics",
        "dense_similarity",
        "rerank_logit",
        "retrieval_rank",
        "role",
        "direction_semantics",
        "mention",
    ):
        if edge.get(key) is not None:
            link[key] = edge[key]
    if edge["type"] in SPATIAL_EDGE_TYPES:
        link["meaning"] = edge.get("meaning", EDGE_ROLES[edge["type"]]["meaning"])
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
    for key in ("quote", "target_quote"):
        value = edge.get(key)
        if value and not any(value in s.get("text", "") for s in sources):
            link[key] = value
    return link


# Được gọi bởi: answer_source_pods
def _source_links(sources, graph, include_spatial):
    """Các quan hệ đồ thị nối hai nguồn trong prompt, mỗi quan hệ một lần."""
    kinds = {
        *SEMANTIC_EDGE_TYPES,
        *RETRIEVAL_EDGE_TYPES,
        *VISUAL_SOURCE_EDGE_TYPES,
        "REFERENCES",
        "HAS_CAPTION",
        *(SPATIAL_EDGE_TYPES if include_spatial else ()),
    }
    allowed = {s["evidence_id"] for s in sources}
    nodes = {n["id"]: n for n in graph.get("nodes", [])}
    links = []
    for edge in graph.get("edges", []):
        if edge.get("type") not in kinds:
            continue
        left, right = nodes.get(edge.get("from_id"), {}), nodes.get(edge.get("to_id"), {})
        link = _source_link(edge, left, right, allowed, sources)
        if link and link not in links:
            links.append(link)
    return links


# Được gọi bởi: contract_pipeline_service._pod_messages, ablation_adapters.production_pods,
#   pilot_freeze.production_pods
def answer_source_pods(sources, graph, *, include_spatial=False):
    """Gom các nguồn theo tài liệu và mục để đưa vào prompt.

    Render factual sources by stored scope; never assign a requested subject as ownership.
    A document's legal status and note describe the whole document, so they are stated once per
    document rather than on each of its passages. evidence_kind tells sources apart only when the
    prompt mixes kinds, as a contract compared with law does."""
    pods, documents = {}, {}
    mixed = len({s.get("evidence_kind") for s in sources} - {None}) > 1
    for source in sources:
        facts = {k: source[k] for k in DOCUMENT_FIELDS if source.get(k)}
        if facts:
            documents.setdefault(_document_key(source), facts)
        heading = list(source.get("heading_path", []))
        # Some source trees use the start of a table as its node title. It is
        # source content, not an additional enclosing heading.
        opening = None
        if heading and source.get("text", "").startswith(heading[-1]):
            opening = heading.pop()
        scope = {
            k: source[k]
            for k in ("document_id", "version_id", "original_name", "reading_stream_id")
            if source.get(k) is not None
        }
        scope["heading_path"] = heading
        pod = pods.setdefault(
            json.dumps(scope, sort_keys=True, ensure_ascii=False), dict(scope=scope, sources=[])
        )
        pod["sources"].append(_pod_record(source, source.get("clause_title") or opening, mixed))
    links = _source_links(sources, graph, include_spatial)
    return dict(pods=list(pods.values()), source_links=links, documents=documents)


# Được gọi bởi: _fields_line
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


# Được gọi bởi: _render_table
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


# Internal locations and IDs stay in the trace/UI; these fields are printed apart or not at all.
NOT_PROMPT_FIELDS = {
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


# Được gọi bởi: _fields_line, _render_link, _shortest_groups, model_graph_context
def _compact_json(value):
    """JSON một dòng, không khoảng trắng thừa."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


# Được gọi bởi: _render_source
def _fields_line(source):
    """Dòng ghi các thông tin phụ của nguồn (xuất xứ, tình trạng duyệt, cảnh báo); không có thì trả về rỗng."""
    fields = {k: v for k, v in source.items() if k not in NOT_PROMPT_FIELDS}
    if fields.get("evidence_kind") == "document":
        fields.pop("evidence_kind")
    if isinstance(fields.get("merged_cells"), list):
        if "table_rows" in source:
            # Merged spans are filled directly into the rendered grid; omit coordinate metadata to save tokens.
            fields.pop("merged_cells")
        else:
            fields["merged_cells"] = _compact_merged_cells(fields["merged_cells"])
    return _compact_json(fields) if fields else ""


# Được gọi bởi: _render_source
def _render_table(source):
    """Viết bảng thành các dòng Markdown."""
    rows = source["table_rows"]
    if source.get("merged_cells"):
        rows = _fill_merged_cells(rows, source["merged_cells"])
    width = max(len(row) for row in rows)

    def line(cells):
        return "| " + " | ".join([*cells, *[""] * (width - len(cells))]) + " |"

    separator = line(["---"] * width)
    body = [
        line(
            [
                str(value if value is not None else "").replace("|", "\\|").replace("\n", "<br>")
                for value in row
            ]
        )
        for row in rows
    ]
    if 1 in source.get("table_header_rows", []):
        return [body[0], separator, *body[1:]]
    return [
        "Column labels below indicate positions only; no source header has been inferred.",
        line([f"Column {i + 1}" for i in range(width)]),
        separator,
        *body,
    ]


# Được gọi bởi: _render_source
def _render_figure(source):
    """Viết chú thích, nhãn và mô tả của hình thành chữ."""
    unnamed = "Hình ảnh / Sơ đồ kỹ thuật"
    caption = source.get("caption_text") or unnamed
    labels = source.get("in_image_text") or []
    described = source.get("summary_description") or ""
    text = source.get("text") or ""
    lines = [f"**[HÌNH ẢNH / SƠ ĐỒ KỸ THUẬT: {caption}]**"]
    if caption != unnamed:
        lines.append(f"- Chú thích: {caption}")
    if labels:
        listed = ", ".join(labels) if isinstance(labels, list) else str(labels)
        lines.append(f"- Nhãn/Thông số đọc được trong ảnh: {listed}")
    if described and described != caption:
        lines.append(f"- Mô tả nội dung sơ đồ: {described}")
    elif not labels and text and text != caption and not text.startswith("[Hình ảnh kỹ thuật"):
        lines.append(f"- Nội dung trích xuất: {text}")
    return "\n".join(lines)


# Được gọi bởi: _render_source
def _render_link(link):
    """Viết một quan hệ giữa hai nguồn thành một dòng."""
    left = ", ".join(f"[{i}]" for i in link["from_sources"])
    right = ", ".join(f"[{i}]" for i in link["to_sources"])
    subject = json.dumps(link["subject"], ensure_ascii=False) if "subject" in link else left
    target = json.dumps(link["target"], ensure_ascii=False) if "target" in link else right
    shown = {"from_sources", "to_sources", "subject", "target", "type"}
    qualifiers = {k: v for k, v in link.items() if k not in shown}
    return (
        f"- {subject} --{link['type']}--> {target}; sources {left} -> {right}; "
        + _compact_json(qualifiers)
    )


# Được gọi bởi: render_source_pods
def _render_source(source, links):
    """Viết một nguồn: mã E…, thông tin phụ, nội dung, rồi các quan hệ đi ra từ nó."""
    blocks = [f"### [{source['id']}]"]
    fields = _fields_line(source)
    if fields:
        blocks.append(fields)
    if source.get("title"):
        blocks.append("#### " + source["title"])
    if "table_rows" in source:
        blocks.extend(_render_table(source))
    elif source.get("layout_type") == "figure":
        blocks.append(_render_figure(source))
    else:
        blocks.append(source.get("text", ""))
    if links:
        blocks.append("Outgoing source links (proposals; source text takes precedence):")
        blocks.extend(_render_link(link) for link in links)
    return blocks


# Được gọi bởi: render_source_pods
def _document_header(number, title, facts):
    """Dòng đầu của một tài liệu, kèm tình trạng hiệu lực nếu là văn bản luật."""
    if facts.get("legal_status") and facts["legal_status"] in facts.get("legal_note", ""):
        facts = {k: v for k, v in facts.items() if k != "legal_status"}
    return f"# Document/version {number}: {title}" + "".join(
        f"\n{DOCUMENT_FIELD_LABELS[k]}: {facts[k]}" for k in DOCUMENT_FIELDS if facts.get(k)
    )


# Được gọi bởi: contract_pipeline_service._pod_messages, ablation_adapters.production_pods,
#   pilot_freeze.production_pods
def render_source_pods(pods):
    """Viết các nhóm nguồn thành văn bản dễ đọc cho Qwen.

    Readable source scopes and grids, without serializing graph machinery."""
    # Keep direction, evidence IDs and review status. A navigation proposal
    # is not proof that a nearby note qualifies a particular table value.
    # Emit each proposition once, next to its first available source.
    links_by_source = {}
    for link in pods["source_links"]:
        links_by_source.setdefault(link["from_sources"][0], []).append(link)
    blocks, numbers, seen_texts = [], {}, set()
    for ordinal, pod in enumerate(pods["pods"], 1):
        pod_blocks = []
        for source in pod["sources"]:
            # Deduplicate identical plain-text passages within the same prompt.
            if "table_rows" not in source and source.get("layout_type") != "figure":
                text = " ".join((source.get("text") or "").split())
                if text and text in seen_texts:
                    continue
                seen_texts.add(text)
            pod_blocks.extend(_render_source(source, links_by_source.get(source["id"])))
        if not pod_blocks:
            continue
        scope = pod["scope"]
        title = scope.get("original_name") or "Unnamed source"
        document = _document_key(scope)
        if document not in numbers:
            numbers[document] = len(numbers) + 1
            facts = pods.get("documents", {}).get(document, {})
            blocks.append(_document_header(numbers[document], title, facts))
        path = list(scope.get("heading_path", []))
        # The document header already names the document; its title opens most heading paths.
        if path and path[0] in title:
            path.pop(0)
        heading = " > ".join(path)
        blocks.append(
            f"## Source scope {ordinal} | Document/version {numbers[document]}"
            + (f"\nHeading: {heading}" if heading else "")
        )
        blocks.extend(pod_blocks)
        blocks.append("--- End source scope ---")
    return "\n\n".join(blocks)


# ========================================================================================
# BƯỚC 4: quan hệ đồ thị gửi kèm nguồn
# ========================================================================================


# What each relation means, sent with the graph so the model does not read more into it than it says.
RELATION_MEANINGS = {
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
# Smaller values come first in the prompt; this is not a factual-confidence score. Other types: 4.
RELATION_PRIORITIES = {
    "HAS_EVIDENCE": 0,
    "HAS_ROW": 0,
    "HAS_CELL": 0,
    "REFERENCES": 1,
    "EXPLAINS": 1,
    "CONTAINS": 2,
    "HAS_CAPTION": 2,
    "NEXT": 3,
    "RELATED_PASSAGE": 3,
    "HAS_VISUAL": 5,
    "APPEARS_IN": 5,
    "RELATED": 6,
}
# Edges whose position, similarity or order must not be read as a fact.
SPATIAL_EDGE_TYPES = ("LEFT_OF", "ABOVE", "NEAR")
EDGE_ROLES = {
    "NEXT": dict(
        meaning="reading_order_only_not_same_paragraph_or_semantic_relation", role="reading_order"
    ),
    "RELATED_PASSAGE": dict(
        role="retrieval_candidate",
        meaning="content_similarity_only_not_verified_reference_or_factual_support",
        direction_semantics="undirected_navigation_storage_direction_is_not_reference_direction",
    ),
    "HAS_FIGURE_TEXT": dict(
        role="source_structure", meaning="surya_parent_not_verified_semantic_reference"
    ),
    "FIGURE_CAPTION_CANDIDATE": dict(
        role="retrieval_candidate", meaning="layout_proximity_only_not_verified_caption"
    ),
    "REFERENCES_UNCERTAIN": dict(role="candidate", meaning="possible_reference_not_verified"),
    "SAME_AS_UNCERTAIN": dict(role="candidate", meaning="possible_same_entity_not_verified"),
    **{
        kind: dict(
            role="supplementary",
            meaning="bbox_position_only_not_reading_order_ownership_or_explanation",
        )
        for kind in SPATIAL_EDGE_TYPES
    },
}


# Được gọi bởi: _prompt_edge
def _edge_role(edge):
    """Vai trò và ý nghĩa của một cạnh: quan hệ chính, chỉ là ứng viên, hay chỉ là vị trí trên trang."""
    if edge.get("type") in EDGE_ROLES:
        return EDGE_ROLES[edge["type"]]
    if edge.get("origin") == "surya_heading_sequence":
        return dict(
            role="candidate",
            meaning="possible_section_scope_from_model_order_not_verified_ownership",
        )
    if edge.get("predicate") == "caption_candidate":
        return dict(role="candidate", meaning="possible_caption_not_verified_visual_description")
    return dict(role="primary")


# Được gọi bởi: _prompt_nodes, _prompt_edge
def _leaf_sources(item, version_id, by_leaf):
    """Mã nguồn (E…) của các đoạn mà một nút hoặc cạnh gắn vào."""
    return sorted(
        {
            evidence_id
            for leaf in item.get("source_leaf_ids", [])
            for evidence_id in by_leaf.get((version_id, leaf), [])
        }
    )


# Được gọi bởi: bind_graph_context
def _prompt_nodes(context, by_leaf, aliases):
    """Các nút của một tài liệu có gắn với nguồn được gửi, đánh số lại 1, 2, 3… cho ngắn."""
    version_id = context.get("version_id")
    nodes = {}
    for node in context.get("nodes", []):
        evidence_ids = _leaf_sources(node, version_id, by_leaf)
        if not evidence_ids:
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
        item["id"] = aliases.setdefault((version_id, node["id"]), len(aliases) + 1)
        if node.get("kind") == "evidence":
            item["label"] = " ".join(f"[{identifier}]" for identifier in evidence_ids)
        item["evidence_ids"] = evidence_ids
        nodes[node["id"]] = item
    return nodes


# Được gọi bởi: bind_graph_context
def _prompt_edge(edge, nodes, version_id, by_leaf):
    """Một cạnh kèm mã nguồn chứng minh nó; trả về None nếu cạnh trỏ tới phần không được gửi."""
    endpoints = [nodes.get(edge.get("from_id")), nodes.get(edge.get("to_id"))]
    own_ids = _leaf_sources(edge, version_id, by_leaf)
    if None in endpoints or (edge.get("source_leaf_ids") and not own_ids):
        return None
    item = dict(from_id=endpoints[0]["id"], to_id=endpoints[1]["id"])
    for key in (
        "type",
        "predicate",
        "origin",
        "quote",
        "target_quote",
        "relation_semantics",
        "score_semantics",
        "dense_similarity",
        "rerank_logit",
        "retrieval_rank",
        "mention",
        "review_status",
    ):
        is_score = key in {"dense_similarity", "rerank_logit", "retrieval_rank"}
        if edge.get(key) or is_score and edge.get(key) is not None:
            item[key] = edge[key]
    item.update(_edge_role(edge))
    # A shared page/parent can bind many leaves. Its other leaves are
    # not sources for this particular edge to a specific child.
    bound = [set(node["evidence_ids"]) for node in endpoints]
    item["evidence_ids"] = own_ids or sorted(set.intersection(*bound) or set.union(*bound))
    return item


# Được gọi bởi: bind_graph_context
def _prompt_order(edges):
    """Xếp cạnh: quan hệ ngữ nghĩa, rồi mỗi loại một cạnh, rồi theo độ ưu tiên, cuối cùng là vị trí trên trang."""

    def priority(edge):
        return RELATION_PRIORITIES.get(edge["type"], 4)

    spatial = [e for e in edges if e["role"] == "supplementary"]
    semantic = [e for e in edges if e["type"] in SEMANTIC_EDGE_TYPES]
    others = [e for e in edges if e["role"] != "supplementary" and e["type"] not in SEMANTIC_EDGE_TYPES]
    first = {}
    for edge in others:
        first.setdefault(edge["type"], edge)
    rest = [e for e in others if first[e["type"]] is not e]
    return [
        *semantic,
        *sorted(first.values(), key=lambda e: (priority(e), e["type"])),
        *sorted(rest, key=lambda e: 7 if e["role"] == "candidate" else priority(e)),
        *spatial,
    ]


# Được gọi bởi: generate_checked_answer, answer_from_sources,
#   contract_pipeline_service._graph_context, pilot_freeze.production_pods
def bind_graph_context(contexts, evidence):
    """Chỉ giữ phần đồ thị nối với các nguồn thật sự gửi cho Qwen.

    Send only graph endpoints bound to evidence actually delivered to Qwen."""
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
        scope="source_bound_subgraph",
        unavailable_contexts=[],
        spatial_policy="limited_supplement_not_reading_order_or_semantic_support",
        policy="graph_navigation_not_independent_factual_evidence",
    )
    aliases, bound_nodes, edges, present = {}, {}, [], set()
    for context in contexts:
        if context.get("state") != "ready":
            if context.get("state"):
                result["partial"] = True
                result["unavailable_contexts"].append(
                    {k: context[k] for k in ("state", "version_id", "run_id") if k in context}
                )
            continue
        result["partial"] |= context.get("partial", False)
        result["omitted_edges"] += context.get("omitted_edges", 0)
        nodes = _prompt_nodes(context, by_leaf, aliases)
        for node in nodes.values():
            # Every delivered passage is listed; other nodes only when an edge uses them, without geometry.
            if node.get("kind") == "evidence" and node["id"] not in present:
                present.add(node["id"])
                result["nodes"].append(node)
            bound_nodes[node["id"]] = {
                k: v for k, v in node.items() if k not in {"bbox", "image_path"}
            }
        for edge in sorted(
            context.get("edges", []), key=lambda e: RELATION_PRIORITIES.get(e.get("type"), 4)
        ):
            item = _prompt_edge(edge, nodes, context.get("version_id"), by_leaf)
            if item is None:
                result["omitted_edges"] += 1
            else:
                edges.append(item)
    result["edges"] = _prompt_order(edges)
    for edge in result["edges"]:
        for key in (edge["from_id"], edge["to_id"]):
            if key not in present:
                present.add(key)
                result["nodes"].append(bound_nodes[key])
    if result["edges"]:
        result["relation_legend"] = {
            edge["type"]: RELATION_MEANINGS.get(
                edge["type"], "Stored relationship; inspect its predicate and source."
            )
            for edge in result["edges"]
        }
    result["partial"] |= bool(result["omitted_edges"])
    return result


# Được gọi bởi: _table_grid, _records_table
def _common_fields(records, exclude):
    """Các trường có giá trị giống nhau ở mọi bản ghi."""
    if not records:
        return {}
    return {
        k: v
        for k, v in records[0].items()
        if k not in exclude and all(k in row and row[k] == v for row in records)
    }


# Được gọi bởi: _prompt_graph_tables
def _table_branch(table, nodes, edges):
    """Các hàng, ô và cạnh của một bảng trong đồ thị; trả về None nếu gộp lại sẽ mất thông tin.

    Folding must never erase a reference, semantic proposal or extra parent."""
    row_edges = [e for e in edges if e["type"] == "HAS_ROW" and e["from_id"] == table["id"]]
    row_ids = {e["to_id"] for e in row_edges}
    cell_edges = [e for e in edges if e["type"] == "HAS_CELL" and e["from_id"] in row_ids]
    cell_ids = {e["to_id"] for e in cell_edges}
    internal = row_ids | cell_ids
    if not row_ids or not cell_ids or not internal <= nodes.keys():
        return None
    branch = row_edges + cell_edges
    if any(e not in branch for e in edges if e["from_id"] in internal or e["to_id"] in internal):
        return None
    if len(row_edges) != len(row_ids) or len(cell_edges) != len(cell_ids):
        return None
    return [nodes[i] for i in row_ids], [nodes[i] for i in cell_ids], row_edges, cell_edges


# Được gọi bởi: _prompt_graph_tables
def _table_grid(table, rows, cells, row_edges, cell_edges):
    """Viết nhánh hàng, ô của bảng thành lưới ngắn; trả về None nếu có thông tin riêng không ghi vào lưới được."""
    row_fields, cell_fields = {"id", "row"}, {"id", "row", "column", "label", "rowspan", "colspan"}
    edge_fields = {"from_id", "to_id", "type"}
    owner = {e["to_id"]: e["from_id"] for e in cell_edges}
    row_numbers = {n["id"]: n.get("row") for n in rows}
    if (
        any(n.get("kind") != "table_row" for n in rows)
        or any(n.get("kind") != "table_cell" for n in cells)
        or any(set(n) - row_fields - {"kind", "label", "evidence_ids"} for n in rows)
        or any(set(n) - cell_fields - {"kind", "evidence_ids"} for n in cells)
        or any(type(n.get("row")) is not int for n in rows + cells)
        or any(type(n.get("column")) is not int for n in cells)
        or len(set(row_numbers.values())) != len(rows)
        or any(row_numbers[owner[c["id"]]] != c["row"] for c in cells)
    ):
        return None
    shared = []
    for records, own_fields in (
        (rows, row_fields),
        (cells, cell_fields),
        (row_edges, edge_fields),
        (cell_edges, edge_fields),
    ):
        common = _common_fields(records, own_fields)
        if any(set(record) - own_fields != set(common) for record in records):
            return None
        shared.append(common)
    grid = []
    for row in sorted(rows, key=lambda n: n["row"]):
        entries = []
        own_cells = [c for c in cells if owner[c["id"]] == row["id"]]
        for cell in sorted(own_cells, key=lambda n: n["column"]):
            spans = [cell.get("rowspan", 1), cell.get("colspan", 1)]
            entries.append(
                [cell["column"], cell.get("label", "")] + (spans if spans != [1, 1] else [])
            )
        grid.append([row["row"], entries])
    names = ("row_defaults", "cell_defaults", "HAS_ROW", "HAS_CELL")
    return dict(table_id=table["id"], **dict(zip(names, shared)), rows=grid)


# Được gọi bởi: model_graph_context
def _prompt_graph_tables(graph):
    """Gộp các hàng và ô rời trong đồ thị lại thành bảng.

    Fold isolated row/cell branches into grids; keep externally referenced cells explicit."""
    nodes = {node["id"]: node for node in graph.get("nodes", [])}
    edges = graph.get("edges", [])
    removed, grids = set(), []
    for table in nodes.values():
        branch = _table_branch(table, nodes, edges) if table.get("kind") == "table" else None
        grid = _table_grid(table, *branch) if branch else None
        if grid:
            grids.append(grid)
            removed.update(n["id"] for n in [*branch[0], *branch[1]])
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


# Được gọi bởi: _shortest_groups
def _records_table(records):
    """Viết nhiều bản ghi thành một bảng: giá trị chung ghi một lần, còn lại theo cột."""
    constants = _common_fields(records, {"id", "from_id", "to_id"})
    columns = [k for k in dict.fromkeys(k for row in records for k in row) if k not in constants]
    return dict(
        columns=columns,
        constants=constants,
        rows=[[row.get(key) for key in columns] for row in records],
    )


# Được gọi bởi: model_graph_context
def _shortest_groups(rows):
    """Thử vài cách chia nhóm bản ghi, lấy cách viết ra ngắn nhất."""
    groupings = [lambda row: 0]
    for keys in [
        ("evidence_ids",),
        ("origin", "review_status", "role", "meaning"),
        ("reading_stream_id",),
        ("evidence_ids", "reading_stream_id"),
        ("page_number", "kind"),
    ]:
        groupings.append(lambda row, keys=keys: _compact_json([row.get(key) for key in keys]))
    groupings.append(lambda row: tuple(sorted(row)))
    choices = []
    for signature in groupings:
        groups = {}
        for row in rows:
            groups.setdefault(signature(row), []).append(row)
        choices.append([_records_table(group) for group in groups.values()])
    return min(choices, key=lambda value: len(_compact_json(value)))


# Được gọi bởi: model_graph_context
def _adjacency(edges):
    """Viết các cạnh cùng thông tin thành danh sách: từ nút nào tới những nút nào."""
    groups = {}
    for edge in edges:
        fields = {k: v for k, v in edge.items() if k not in {"from_id", "to_id"}}
        signature = json.dumps(fields, ensure_ascii=False, sort_keys=True)
        constants, links = groups.setdefault(signature, (fields, {}))
        links.setdefault(edge["from_id"], []).append(edge["to_id"])
    return [
        dict(constants=constants, links=[[a, bs] for a, bs in links.items()])
        for constants, links in groups.values()
    ]


# Được gọi bởi: model_graph_context
def _drop_implied_sources(graph):
    """Bỏ danh sách nguồn của cạnh khi suy ra được từ hai đầu; trả về (đồ thị, có bỏ cạnh nào không)."""
    nodes = {node["id"]: node for node in graph.get("nodes", [])}
    edges, dropped = [], False
    for edge in graph.get("edges", []):
        bindings = [set(nodes.get(edge.get(k), {}).get("evidence_ids", [])) for k in ("from_id", "to_id")]
        implied = sorted(set.intersection(*bindings) or set.union(*bindings))
        if implied and edge.get("evidence_ids") == implied:
            edge = {k: v for k, v in edge.items() if k != "evidence_ids"}
            dropped = True
        edges.append(edge)
    return dict(graph, edges=edges), dropped


# Được gọi bởi: model_graph_context
def _point_to_sources(value, sources):
    """Thay các câu dài chép từ nguồn bằng chỉ dẫn tới đúng đoạn trong nguồn đó."""
    if isinstance(value, dict):
        return {k: _point_to_sources(v, sources) for k, v in value.items()}
    if isinstance(value, list):
        return [_point_to_sources(v, sources) for v in value]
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


# Được gọi bởi: contract_pipeline_service._review_messages
def model_graph_context(graph, sources):
    """Viết gọn phần đồ thị gửi cho Qwen mà không mất giá trị hay cạnh nào.

    Group repeated provenance and field names; preserve all values and edges."""
    graph, grids = _prompt_graph_tables(graph)
    graph, inferred_bindings = _drop_implied_sources(graph)
    referenced = _point_to_sources(graph, sources)
    encoded = bool(grids) or referenced != graph
    graph = referenced
    edges_by_type = {}
    for edge in graph.get("edges", []):
        edges_by_type.setdefault(edge["type"], []).append(
            {key: value for key, value in edge.items() if key != "type"}
        )
    relations = {}
    for kind, edges in edges_by_type.items():
        relations[kind], linked = _shortest_groups(edges), _adjacency(edges)
        if len(_compact_json(linked)) < len(_compact_json(relations[kind])):
            relations[kind] = linked
            encoded = True
    nodes_by_kind = {}
    for node in graph.get("nodes", []):
        nodes_by_kind.setdefault(node.get("kind"), []).append(node)
    result = dict(
        nodes=dict(groups=[g for rows in nodes_by_kind.values() for g in _shortest_groups(rows)]),
        relations=relations,
        relation_legend=graph.get("relation_legend", {}),
        coverage={
            k: v for k, v in graph.items() if k not in {"nodes", "edges", "relation_legend"}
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
    return _share_graph_values(result)


# ========================================================================================
# BƯỚC 5: chia nhỏ nguồn và hỏi lại khi quá dài
# ========================================================================================


# Được gọi bởi: _batch_payload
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


# Được gọi bởi: _answer_in_batches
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


# Được gọi bởi: _answer_batch, _draft_and_check, file pilot_mainflow
def request_answer_with_context_retry(request_model, payload):
    """Gọi Qwen trả lời; quá dài thì xin câu trả lời ngắn hơn, vẫn quá hoặc máy chủ lỗi thì chia đôi nguồn rồi gộp.

    Reducing output cannot fit a prompt larger than the entire context. In that
    case split passages, never truncate them or substitute fabricated answers."""
    can_split = len(payload.get("evidence", [])) >= 2
    try:
        return request_model("contract_qa", payload)
    except QwenContextLimitError as error:
        overflow = error
    except QwenServerError:
        depth = int(payload.get("_server_split_depth", 0))
        if depth >= 2 or not can_split:
            raise
        # A smaller source-bound request may avoid a server-side failure. Do
        # not assume the cause is context length or retry indefinitely.
        limit = payload.get("max_output_tokens", getattr(settings, "QWEN_ANSWER_MAX_TOKENS", 8192))
        return _answer_in_batches(
            request_model, dict(payload, _server_split_depth=depth + 1, max_output_tokens=limit)
        )
    shorter = dict(
        payload,
        answer_detail="concise",
        max_output_tokens=max(64, min(2048, overflow.output_tokens // 2)),
    )
    if not getattr(overflow, "preflight", False):
        try:
            return request_model("contract_qa", shorter)
        except QwenContextLimitError as error:
            overflow = error
    if not can_split:
        raise overflow
    return _answer_in_batches(request_model, shorter)


BATCH_INSTRUCTION = (
    " This is one source batch of a larger retrieval. Return only claims supported by this batch. "
    "Do not claim that information is absent from the whole document or other batches. "
    "Leave parts unsupported by this batch unanswered; other batches will be read separately."
)


# Được gọi bởi: _answer_in_batches
def _batch_payload(payload, batch, parts):
    """Yêu cầu gửi Qwen cho một nhóm nguồn, chỉ kèm phần đồ thị và những ý còn chưa trả lời."""
    evidence_ids = [s["evidence_id"] for s in batch]
    graph, _ = claim_verification_context(
        payload.get("graph_context") or {}, payload["evidence"], [dict(evidence_ids=evidence_ids)]
    )
    child = dict(
        payload,
        evidence=batch,
        graph_context=dict(graph, partial=True),
        coverage=dict(payload.get("coverage", {}), partial=True),
        instruction=payload.get("instruction", "") + BATCH_INSTRUCTION,
    )
    if parts:
        child["answer_parts"] = parts
        child["coverage"]["requested_parts"] = [p["question"] for p in parts]
    return child


# Được gọi bởi: _answer_in_batches
def _answer_batch(request_model, payload):
    """Hỏi Qwen trên một nhóm nguồn; lỗi thì trả về kết quả rỗng kèm ghi chú nhóm này chưa đọc được."""
    evidence_ids = [s["evidence_id"] for s in payload["evidence"]]
    try:
        response = request_answer_with_context_retry(request_model, payload)
    except QwenGatewayError as error:
        return dict(
            _error=error,
            qwen_outputs=getattr(error, "qwen_outputs", []),
            answer_notes=[
                dict(
                    text="Một nhóm nguồn chưa đọc được do lỗi dịch vụ; phần trả lời có thể chưa đầy đủ.",
                    evidence_ids=evidence_ids,
                )
            ],
            generation_input=dict(
                state="batch_failed", processed_source_ids=[], error_type=type(error).__name__
            ),
        )
    for claim in response.get("citation_claims", []):
        if not set(claim.get("evidence_ids", [])) <= set(evidence_ids):
            raise QwenGatewayError("A source batch cited evidence outside its assigned source group.")
    return response


# Được gọi bởi: request_answer_with_context_retry
def _answer_in_batches(request_model, payload):
    """Chia nguồn làm hai nhóm, hỏi lần lượt rồi gộp các ý trả lời; đủ mọi ý thì không đọc nhóm còn lại."""
    sources = payload["evidence"]
    parts = payload.get("answer_parts", [])
    middle = len(sources) // 2
    batches = [sources[:middle], sources[middle:]]
    if payload.get("use_images"):
        batches = split_linked_visual_sources(sources) or batches
    responses, claims = [], []
    for batch in batches:
        answered = {p for claim in claims for p in claim.get("part_ids", [])}
        pending = [p for p in parts if p["id"] not in answered]
        if parts and not pending:
            break
        response = _answer_batch(request_model, _batch_payload(payload, batch, pending))
        responses.append(response)
        for claim in response.get("citation_claims", []):
            if claim not in claims:
                claims.append(claim)
    if all("_error" in response for response in responses):
        raise responses[0]["_error"]
    processed = []
    for batch, response in zip(batches, responses):
        read = response.get("generation_input", {}).get("processed_source_ids")
        processed.extend([s["evidence_id"] for s in batch] if read is None else read)

    def joined(key):
        return [item for response in responses for item in response.get(key, [])]

    combined = dict(claims=claims)
    answer = render_cited_claims(combined, sources) if claims else ""
    claims = combined["claims"]
    answered = {p for claim in claims for p in claim.get("part_ids", [])}
    return dict(
        answer=answer,
        citation_claims=claims,
        insufficient_evidence=not claims,
        answer_part_coverage=[
            dict(part, status="answered" if part["id"] in answered else "unavailable")
            for part in parts
        ],
        citation_analysis=joined("citation_analysis"),
        answer_notes=joined("answer_notes"),
        qwen_outputs=joined("qwen_outputs"),
        generation_input=dict(
            evidence_ids=[s["evidence_id"] for s in sources],
            context_retry="shorter_output_then_source_batches",
            requested_output_tokens=payload["max_output_tokens"],
            processed_source_ids=processed,
            unread_source_ids=[
                s["evidence_id"] for s in sources if s["evidence_id"] not in processed
            ],
            batches=[r.get("generation_input", {}) for r in responses],
        ),
    )


# ========================================================================================
# CẢ LUỒNG: sinh câu trả lời và kiểm tra con số, nguồn
# ========================================================================================


NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


# Được gọi bởi: _accepted_answer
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


# Được gọi bởi: generate_checked_answer
def _has_content(source, use_images):
    """Nguồn có gì để đọc không: có chữ, có mô tả hình, hoặc có ảnh sẽ được gửi."""
    meta = source.get("structure_metadata") or {}
    described = source.get("caption_text") or any(
        meta.get(k) for k in ("caption_text", "in_image_text", "summary_description")
    )
    return bool(
        source.get("text", "").strip()
        or (source.get("layout_type") == "figure" and described)
        or (use_images and source.get("image_path"))
    )


# Được gọi bởi: generate_checked_answer, answer_from_sources
def _graph_contexts(coverage):
    """Các phần đồ thị đã đọc khi tìm nguồn, của cả kho và của từng tài liệu."""
    return [
        item.get("graph_context", {})
        for item in [coverage, *(d.get("coverage", {}) for d in coverage.get("version_details", []))]
    ]


# Được gọi bởi: generate_checked_answer
def _answer_parts(coverage, evidence):
    """Các ý của câu hỏi, đánh số P1, P2…, mỗi ý kèm mã nguồn tìm được cho nó theo thứ hạng."""
    planned = coverage.get("answer_parts") or [
        dict(question=q) for q in dict.fromkeys(coverage.get("requested_parts", []))
    ]
    parts = []
    for ordinal, planned_part in enumerate(planned, 1):
        part = dict(planned_part, id=f"P{ordinal}")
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
        parts.append(part)
    return parts


# Được gọi bởi: _draft_and_check
def _unsupported_claims(model, claims, evidence, qwen_outputs):
    """Cho Qwen đọc lại từng đoạn trả lời cùng đúng các nguồn nó trích; trả về những đoạn nguồn không nói tới.

    On 51 evaluation questions the answer cited Điều 39 for what Điều 42 says, and gave a reason
    ("vì chúng vẫn còn hiệu lực") no passage states; matching numbers caught neither."""
    if not getattr(settings, "A2_VERIFY_CLAIMS", True):
        return []
    by_id = {s["evidence_id"]: s for s in evidence}
    unsupported = []
    for claim in claims:
        passages = [
            dict(label=source_label(by_id[i]), text=by_id[i].get("text", ""))
            for i in claim["evidence_ids"]
            if i in by_id
        ]
        verdict = model("verify_claim", dict(claim=claim["text"], passages=passages))
        qwen_outputs.extend(
            dict(item, stage="verification") for item in verdict.get("qwen_outputs", [])
        )
        if not verdict.get("supported"):
            unsupported.append(dict(claim=claim["text"], reason=verdict.get("reason", "")))
    return unsupported


# Được gọi bởi: _draft_and_check
def _repair_feedback(numbers, unsupported):
    """Lời nhắc Qwen sửa: số nào không có trong nguồn, đoạn nào nguồn không nói tới."""
    feedback = []
    if numbers:
        feedback.append(
            "Every number you write must appear in a passage that sentence cites, including article numbers: "
            + ", ".join(numbers)
            + " do not. Correct them from the cited passage or leave them out."
        )
    if unsupported:
        feedback.append(
            "These paragraphs are not supported by the passages they cite: "
            + "; ".join(f'"{u["claim"][:300]}" ({u["reason"]})' for u in unsupported)
            + ". Cite the passage that actually states each fact, or remove what no passage states. "
            "Add no reason, legal status or condition the passages do not state."
        )
    return " ".join(feedback)


# Được gọi bởi: _withheld_answer, _accepted_answer
def _cited_ids(claims):
    """Mã các nguồn được trích, theo thứ tự xuất hiện."""
    return list(dict.fromkeys(identity for claim in claims for identity in claim["evidence_ids"]))


# Được gọi bởi: _draft_and_check
def _withheld_answer(claims, evidence, numbers, unsupported):
    """Câu trả lời sửa rồi vẫn sai thì không hiện, thay bằng nguyên văn các điều luật liên quan.

    Retrieval ranked the right article first in 40 of 40 evaluation questions; Qwen's own choice of
    article was wrong in several, so the best-ranked articles lead and Qwen's citations follow."""

    def rank(source):
        # E1, E2… follow retrieval rank; graph ordering may have moved them.
        number = source["evidence_id"][1:]
        return int(number) if number.isdigit() else 10**6

    cited = _cited_ids(claims)
    ranked = sorted(evidence, key=rank)
    leading = [*ranked[:3], *(s for s in ranked if s["evidence_id"] in cited)]
    shown = list({s["evidence_id"]: s for s in leading}.values())[:5]
    return dict(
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


# Được gọi bởi: _draft_and_check
def _accepted_answer(response, claims, evidence):
    """Gói câu trả lời đạt kiểm tra: chữ hiển thị kèm tên nguồn, trích dẫn và các cảnh báo còn lại."""
    labels = {s["evidence_id"]: source_label(s) for s in evidence}

    def labelled(claim):
        names = [n for n in dict.fromkeys(labels.get(i) for i in claim["evidence_ids"]) if n]
        return claim["text"].strip() + (f" ({'; '.join(names)})" if names else "")

    coverage = response.get("answer_part_coverage", [])
    notes = response.get("answer_notes", [])
    diagnostics = dict(
        state="generated",
        self_review="inline_model_uncertainty_not_verified",
        claim_support="checked_by_model"
        if getattr(settings, "A2_VERIFY_CLAIMS", True)
        else "not_checked",
    )
    missing = [p["question"] for p in coverage if p.get("status") != "answered"]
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
    quotes = {(q["evidence_id"], q["quote"]): q for c in claims for q in c.get("quotes", [])}
    cited = _cited_ids(claims)
    return dict(
        answer=response["answer"],
        answer_text="\n\n".join(labelled(c) for c in claims)
        if claims
        else re.sub(r"\s*\[E\d+\]", "", response["answer"]),
        generation_status="generated",
        generation_diagnostics=diagnostics,
        answer_notes=notes,
        citation_analysis=response.get("citation_analysis", []),
        answer_quotes=list(quotes.values()),
        answer_source_ids=cited,
        answer_source_labels={i: labels[i] for i in cited if i in labels},
        answer_part_coverage=coverage,
    )


# Được gọi bởi: generate_checked_answer
def _failure_diagnostics(error):
    """Ghi lý do không có câu trả lời: mất kết nối, quá dài, hay Qwen trả lời sai khuôn."""
    if isinstance(error, QwenIncompleteAnswerError):
        state = "output_limit_reached"
    elif isinstance(error, QwenContextLimitError):
        state = "context_limit_exceeded"
    elif getattr(error, "qwen_outputs", []):
        state = "response_rejected"
    else:
        state = "gateway_unavailable"
    diagnostics = dict(state=state, error_type=type(error).__name__, reason=str(error)[:500])
    if isinstance(error, QwenContextLimitError):
        diagnostics.update(
            context_capacity=error.capacity,
            prompt_tokens=error.prompt_tokens,
            requested_output_tokens=error.output_tokens,
        )
    return diagnostics


# Được gọi bởi: generate_checked_answer
def _draft_and_check(model, payload, result, progress):
    """Cho Qwen viết câu trả lời, kiểm tra trích dẫn, con số và nội dung; chưa đạt thì cho sửa một lần.

    Ghi lượt gọi vào result và trả về phần kết quả cần cập nhật."""
    evidence = payload["evidence"]
    feedback = ""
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
        delivered = response.get(
            "generation_input", dict(evidence_ids=[s["evidence_id"] for s in evidence])
        )
        result["generation_calls"].append(dict(delivered, stage=stage))
        answer = response["answer"]
        if response.get("insufficient_evidence"):
            if attempt or not evidence:
                return dict(
                    answer=answer,
                    answer_text=answer,
                    generation_status="abstained",
                    generation_diagnostics=dict(state="insufficient_evidence"),
                )
            feedback = "Re-examine the supplied passages and table headers. If the exact entity, metric, or premise asked about is absent, keep claims=[] instead of substituting a different entity; otherwise answer only supported parts and state the remaining gaps."
            continue
        check = validate_answer(answer, evidence)
        if not check["valid"]:
            failures = check.get("failures", [])
            feedback = "Repair source IDs/citation format only: " + ", ".join(failures)
            continue
        claims = response.get("citation_claims", [])
        numbers = ungrounded_numbers(answer, evidence)
        unsupported = (
            [] if numbers else _unsupported_claims(model, claims, evidence, result["qwen_outputs"])
        )
        if not (numbers or unsupported):
            break
        feedback = _repair_feedback(numbers, unsupported)
    result["citation_check"] = check
    if not check["valid"]:
        return dict(
            generation_diagnostics=dict(state="citation_validation_failed", failures=failures)
        )
    if numbers or unsupported:
        return _withheld_answer(claims, evidence, numbers, unsupported)
    return _accepted_answer(response, claims, evidence)


# Được gọi bởi: answer_from_sources, contract_search_service._answer_from_citations
def generate_checked_answer(payload, request_model=None, progress=None):
    """Cho Qwen viết câu trả lời rồi kiểm tra trích dẫn, số liệu và nội dung; chưa đạt thì sửa một lần, vẫn sai thì chỉ hiện nguồn."""
    coverage = payload.get("coverage", {})
    contexts = _graph_contexts(coverage)
    evidence = [s for s in payload["evidence"] if _has_content(s, payload.get("use_images"))]
    evidence = graph_source_order(contexts, evidence)
    graph = payload.get("graph_context")
    if graph is None:
        graph = bind_graph_context(contexts, evidence)
    payload = dict(
        payload,
        evidence=evidence,
        coverage=generation_coverage(coverage),
        graph_context=graph,
        answer_parts=_answer_parts(coverage, evidence),
        answer_format="cited_claims",
        answer_detail=payload.get("answer_detail", "explanatory"),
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
    try:
        result.update(_draft_and_check(request_model or request_qwen, payload, result, progress))
    except (QwenGatewayError, KeyError, TypeError) as error:
        result["qwen_outputs"].extend(
            dict(item, stage="failed") for item in getattr(error, "qwen_outputs", [])
        )
        result["generation_diagnostics"] = _failure_diagnostics(error)
    return result


ANSWER_INSTRUCTION = "Answer each requested part with the relevant source-supported explanation and conditions. For a visual question, first read the text linked to each figure, including OCR, captions and nearby explanation, to understand the subject and answer in full; then check that the actual image supports the visual claim and the requested subject. Cite supporting text for factual details and the observed figure for visual claims. Keep documents, versions and subjects distinct; describe disagreements rather than merging them into one assertion. Nearby text and captions are only candidates; compare their positions and the actual source image and state uncertainty if unclear. RELATED_PASSAGE is similarity, not a proven reference. For a requested image cite its figure source ID; a text passage is not proof that an image was selected. Use the graph internally to interpret the sources; keep retrieval details out of the answer."


# Được gọi bởi: file pilot_mainflow, pilot_mainflow.retrieve,
#   knowledge_search_service._generate_answer
def answer_from_sources(query, citations, coverage, progress=None, instruction=None):
    """Từ các đoạn đã tìm được, chuẩn bị prompt và lấy câu trả lời có trích dẫn."""
    # Retrieval already selected relevant, source-bound chunks and expansions.
    # Do not cut away their conditions again for generation.
    evidence = [
        dict(c, text=c.get("text", ""))
        for c in distinct_document_passages(eligible_answer_sources(citations))
    ]
    result = dict(
        generation_status="abstained",
        generation_diagnostics={"state": "insufficient_evidence"},
        quality_gate=dict(
            accepted=bool(evidence), scope="source_availability_not_semantic_verification"
        ),
        citation_check={"valid": False},
        generation_calls=[],
    )
    if not evidence:
        return dict(result, answer="Chưa tìm thấy bằng chứng trong kho tài liệu đã trích xuất.")
    kinds = {c.get("evidence_kind") for c in evidence}
    if kinds == {"expert_question"}:
        return dict(
            result,
            answer="Chỉ tìm thấy câu hỏi đã lưu, chưa có câu trả lời hoặc bằng chứng để kết luận.",
        )
    graph = bind_graph_context(_graph_contexts(coverage), evidence)
    payload = dict(
        query=query,
        evidence=evidence,
        coverage=generation_coverage(coverage),
        graph_context=graph,
        use_images=needs_source_images(coverage.get("query_planning", {}), evidence),
        instruction=instruction or ANSWER_INSTRUCTION,
    )
    if kinds & {"expert_opinion", "expert_question", "expert_unit"}:
        payload["expert_policy"] = EXPERT_INSTRUCTION
    return dict(
        result, graph_context=graph, **generate_checked_answer(payload, progress=progress)
    )
