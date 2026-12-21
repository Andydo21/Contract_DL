"""Project model/parser source labels into document structure without heuristic inference.

No keyword, numbering, column, spacing, or punctuation rules decide hierarchy.
Unknown levels remain explicit; native/model provenance and source text survive.
"""

import json
import hashlib
import re

VISUAL = {"figure", "picture", "image", "diagram", "chart"}
FURNITURE = {"page_header", "page_footer", "footnote"}
HEADING_KINDS = {"section", "article", "chapter", "clause", "point", "appendix", "part"}


# ========================================================================================
# BƯỚC 1: dựng cây mục ban đầu từ các khối chữ
# ========================================================================================


# Được gọi bởi: _source_kind, _streams, _seed_headings, _leads_to_heading, continue_outline_numbers,
#   _names_open_heading, apply_heading_hierarchy, process_hierarchical_chunks,
#   gliner_entity_service.source_layout_excluded, layout_extractor.page_records,
#   layout_service.extract_page_tables, surya_inference_service._figure_roots,
#   surya_inference_service._layout_ocr_page, surya_inference_service._page_text_boxes,
#   surya_inference_service._read_figure_children, surya_inference_service.surya_page
def normalize_layout(label):
    """Đưa các tên loại khối khác nhau về một tên chung."""
    key = re.sub(r"[-_\s]", "", str(label or "")).lower()
    return {
        "sectionheader": "title",
        "heading": "title",
        "text": "paragraph",
        "picture": "figure",
        "image": "figure",
        "diagram": "figure",
        "chart": "figure",
        "caption": "figure_caption",
        "figurecaption": "figure_caption",
        "tablecaption": "table_caption",
        "pageheader": "page_header",
        "pagefooter": "page_footer",
        "listitem": "list_item",
        "listgroup": "list_group",
        "equation": "formula",
    }.get(key, key or "paragraph")


# Được gọi bởi: _source_leaves
def _segments(line, maximum):
    """Cắt dòng dài ở chỗ hết câu hoặc hết từ.

    Split at word/sentence boundaries while retaining exact source offsets."""
    offset = 0
    while offset < len(line):
        end = min(offset + maximum, len(line))
        if end < len(line):
            candidates = list(re.finditer(r"(?<=[.!?;])\s+|\s+", line[offset:end]))
            if candidates and candidates[-1].end() >= maximum // 2:
                end = offset + candidates[-1].end()
        yield offset, line[offset:end]
        offset = end


# Được gọi bởi: build_document_structure
def order_source_regions(records):
    """Sắp các khối theo thứ tự đọc của Surya.

    Sort native model ranks within each scope, then attach image text to its parent."""
    groups = {}
    for row in records:
        groups.setdefault((row.get("page_number", 1), row.get("image_path", "")), []).append(row)
    ordered = []
    for _, rows in sorted(groups.items(), key=lambda pair: pair[0][0]):
        identities = {
            (r.get("structure_metadata") or {}).get("surya_region_id"): r
            for r in rows
            if (r.get("structure_metadata") or {}).get("surya_region_id")
        }
        children = {}
        for region, row in identities.items():
            seen = {region}
            parent = (row.get("structure_metadata") or {}).get("surya_parent_region_id")
            while parent:
                if parent not in identities or parent in seen:
                    row["structure_metadata"].update(
                        source_parent_status="unresolved", reading_order_unresolved=True
                    )
                    break
                seen.add(parent)
                parent = (identities[parent].get("structure_metadata") or {}).get(
                    "surya_parent_region_id"
                )
        for row in rows:
            parent = (row.get("structure_metadata") or {}).get("surya_parent_region_id")
            children.setdefault(parent if parent in identities else None, []).append(row)
        for siblings in children.values():
            metadata = [(r.get("structure_metadata") or {}) for r in siblings]
            if not any(
                m.get("reading_order_source") in {"surya_layout_model", "surya_full_page_model"}
                for m in metadata
            ):
                continue
            ranks = [m.get("reading_order") for m in metadata]
            valid = all(type(rank) is int and rank >= 0 for rank in ranks)
            valid = (
                valid
                and len(set(ranks)) == len(ranks)
                and not any(m.get("reading_order_unresolved") for m in metadata)
            )
            if valid:
                siblings.sort(key=lambda r: r["structure_metadata"]["reading_order"])
            else:
                for m in metadata:
                    m.update(reading_order_unresolved=True, reading_order_status="unresolved")
        visited = set()

        def visit(row):
            identity = id(row)
            if identity in visited:
                return
            visited.add(identity)
            ordered.append(row)
            region = (row.get("structure_metadata") or {}).get("surya_region_id")
            for child in children.get(region, []):
                visit(child)

        for row in children.get(None, []):
            visit(row)
        for row in rows:
            visit(row)
    return ordered


# Được gọi bởi: build_document_structure
def _pack_leaves(leaves, child_chars):
    """Gộp các dòng của một khối thành đoạn có độ dài giới hạn.

    Join the lines of one source block into leaves of at most child_chars."""
    packed = []
    for leaf in leaves:
        previous = packed[-1] if packed else None
        same_line = (
            previous
            and previous.get("source_line_end", previous["source_line"]) == leaf["source_line"]
        )
        separator = "" if same_line else "\n"
        if (
            previous
            and previous["node_id"] == leaf["node_id"]
            and previous["source_chunk_id"] == leaf["source_chunk_id"]
            and previous["layout_type"] not in VISUAL
            and len(previous["text"]) + len(separator) + len(leaf["text"]) <= child_chars
        ):
            previous["text"] += separator + leaf["text"]
            previous["source_line_end"] = leaf["source_line"]
            previous["content_hash"] = hashlib.sha256(previous["text"].encode()).hexdigest()
        else:
            packed.append(leaf)
    return packed


# Được gọi bởi: build_document_structure
def annotate_page_content(records):
    """Sao chép thông tin nguồn của khối, bỏ phần suy đoán cột và nhóm đoạn.

    Copy source metadata without inferring columns, paragraph groups or order."""
    rows = []
    for record in records:
        metadata = dict(record.get("structure_metadata") or {})
        for key in list(metadata):
            if (
                key.startswith(("paragraph_group_", "layout_column"))
                or key == "layout_region_source"
            ):
                metadata.pop(key)
        if metadata.get("reading_order_source") == "bbox_column_bands":
            metadata.update(
                reading_order=None,
                reading_order_unresolved=True,
                reading_order_status="unresolved",
                reading_order_source="legacy_geometry_removed",
            )
        rows.append(dict(record, structure_metadata=metadata))
    return rows


# Được gọi bởi: build_document_structure
def _source_kind(source):
    """Loại khối, chữ và thông tin kèm theo của một khối nguồn; khối chỉ để hiển thị thì không có chữ."""
    metadata = {
        key: source[key]
        for key in ("heading_level", "heading_source", "image_path", "visual_status")
        if key in source
    }
    metadata.update(source.get("structure_metadata") or {})
    kind = normalize_layout(source.get("layout_type"))
    content = source.get("text", "") or ""
    if kind in VISUAL and metadata.get("ocr_status") == "skipped":
        metadata.update(display_only=True, display_text=content)
    if metadata.get("display_only") or metadata.get("text_source") == "visual_display_label":
        content = ""
    return kind, content, metadata


# Được gọi bởi: build_document_structure
def _region_node(kind, content, metadata, ancestors, ordinal):
    """Tạo node cho một vùng của Surya (bảng, hình, đầu/chân trang) nằm trong vùng cha của nó."""
    return dict(
        id=f"n{ordinal}",
        parent_id=ancestors[-1][1]["id"],
        kind=kind,
        title=content[:120] if content else kind,
        level=ancestors[-1][0] + 1,
        ordinal=ordinal,
        structure_source="surya_source_parent",
        hierarchy_status=metadata.get("source_parent_status", "source_supplied"),
    )


# Được gọi bởi: _supplied_heading
def _supplied_level(source, metadata):
    """Cấp tiêu đề mà mô hình hoặc tệp gốc cho sẵn, từ 1 tới 12; None nếu không có."""
    level = metadata.get(
        "heading_level", metadata.get("section_level", source.get("section_level"))
    )
    # Older chunkers wrote a fabricated default level of 1.
    if metadata.get("hierarchy_level_status") == "unspecified_by_layout":
        return None
    return level if type(level) is int and 1 <= level <= 12 else None


# Được gọi bởi: build_document_structure
def _supplied_heading(source, content, metadata, stack, ordinal):
    """Tạo node tiêu đề và mở nó trong stack; tiêu đề cùng cấp hoặc thấp hơn đang mở thì đóng lại."""
    supplied = _supplied_level(source, metadata)
    # Without a supplied level the heading sits under the document; that is a display depth, not an inferred level.
    level = supplied or 1
    while len(stack) > 1 and (supplied is None or stack[-1][0] >= level):
        stack.pop()
    kind = metadata.get("structure_kind", "section")
    if kind not in {"section", "article", "chapter", "clause", "point", "appendix"}:
        kind = "section"
    if supplied is None:
        status = "unspecified_by_model"
    elif metadata.get("heading_source") == "surya_html":
        status = "model_supplied"
    else:
        status = "source_supplied"
    node = dict(
        id=f"n{ordinal}",
        parent_id=stack[-1][1]["id"],
        kind=kind,
        title=content.strip(),
        level=level,
        ordinal=ordinal,
        heading_level=supplied,
        hierarchy_level_status=status,
        structure_source=metadata.get("heading_source")
        or metadata.get("layout_source")
        or "source_layout_label",
    )
    stack.append((level, node))
    return node


# Được gọi bởi: build_document_structure
def _source_leaves(source, kind, content, metadata, owner_stack, atomic, child_chars):
    """Cắt chữ của một khối thành các đoạn và gắn vào mục đang mở.

    Splitting controls input size only; it does not classify text or join source regions."""
    keeps_empty = kind in VISUAL or bool(metadata.get("image_path"))
    if atomic:
        lines = [content]
    else:
        lines = content.splitlines() or ([""] if keeps_empty else [])
    leaves = []
    for line_number, line in enumerate(lines, 1):
        if not line.strip() and not (atomic or keeps_empty):
            continue
        segments = [(0, line)] if atomic or not line else _segments(line, child_chars)
        for offset, text in segments:
            leaf = dict(
                source,
                text=text,
                chunk_id=f"{source.get('chunk_id', 'source')}:{line_number}:{offset}",
                source_chunk_id=source.get("chunk_id"),
                node_id=owner_stack[-1][1]["id"],
                ancestor_ids=[n["id"] for _, n in owner_stack],
                heading_path=[n["title"] for _, n in owner_stack],
                source_line=line_number,
                source_offset=offset,
                image_path=metadata.get("image_path") or source.get("image_path", ""),
                page_image_path=source.get("image_path", ""),
                layout_type=kind,
                content_hash=hashlib.sha256(text.encode()).hexdigest(),
                retrieval_excluded=metadata.get("visual_ocr_status") == "failed"
                or metadata.get("ocr_status")
                in {"skipped", "failed", "rejected", "empty", "unresolved"},
                structure_metadata=metadata,
                related_chunk_ids=[],
            )
            leaves.append(leaf)
    return leaves


# Được gọi bởi: structure_for_version, analyze_document_structure,
#   contract_pipeline_service._leaves_to_index
def build_document_structure(records, title="Document", child_chars=900):
    """Dựng cây mục từ các khối chữ.

    Use supplied labels/levels; preserve model order and source containment."""
    if child_chars < 64:
        raise ValueError("Chunk budget must be at least 64 characters.")
    identities = [r["chunk_id"] for r in records if "chunk_id" in r]
    if len(set(identities)) != len(identities):
        raise ValueError("Duplicate structure source IDs")
    records = order_source_regions(annotate_page_content(records))
    root = dict(id="root", parent_id=None, kind="document", title=title, ordinal=0, level=0)
    nodes, leaves = [root], []
    stack = [(0, root)]  # (level, node) of the headings open at this point of the document
    region_owners = {}  # Surya region -> the stack its own children hang from
    for source in records:
        kind, content, metadata = _source_kind(source)
        atomic = metadata.get("chunk_policy") == "surya_layout_region"
        unresolved = metadata.get("reading_order_unresolved", False)
        if unresolved:
            stack = [(0, root)]
        owner_stack = [(0, root)] if kind in FURNITURE else stack
        page = (source.get("page_number", 1), source.get("image_path", ""))
        parent = metadata.get("surya_parent_region_id")
        if atomic and (parent or kind in VISUAL | FURNITURE | {"table"}):
            ancestors = owner_stack
            if parent and metadata.get("source_parent_status") != "unresolved":
                ancestors = region_owners.get((*page, parent)) or [(0, root)]
            node = _region_node(kind, content, metadata, ancestors, len(nodes))
            nodes.append(node)
            owner_stack = ancestors + [(node["level"], node)]
            region_owners[(*page, metadata.get("surya_region_id"))] = owner_stack
        elif not unresolved and (kind == "title" or metadata.get("heading_level") is not None):
            nodes.append(_supplied_heading(source, content, metadata, stack, len(nodes)))
            owner_stack = stack
        leaves += _source_leaves(source, kind, content, metadata, owner_stack, atomic, child_chars)
        # [TRÍCH XUẤT HỢP ĐỒNG 54] CHIA ĐOẠN (chunk): mỗi khối Surya là một đoạn; file Word, văn bản thì cắt tối đa 900 ký tự
    tree = dict(
        schema="document-structure-v2",
        nodes=nodes,
        leaves=_pack_leaves(leaves, child_chars),
        structure_status="structured" if len(nodes) > 1 else "unstructured",
        structure_method="model_or_native_labels_and_supplied_levels",
        unsupported_heading_inference=False,
    )
    return attach_reading_streams(tree)
    # [TRÍCH XUẤT HỢP ĐỒNG 55] THỨ TỰ ĐỌC CẢ TÀI LIỆU, làm ngay sau khi chia đoạn


# ========================================================================================
# BƯỚC 2: thứ tự đọc của tài liệu
# ========================================================================================


# Được gọi bởi: find_headings, continue_outline_numbers, apply_heading_hierarchy
def reading_order(tree):
    """Các đoạn theo đúng thứ tự đọc của tài liệu.

    Leaves in the document's reading sequence; the heading tree is built walking it, so an article running
    over a page break stays one article and a page number read at the foot of a page interrupts nothing."""
    rank = {chunk: i for i, chunk in enumerate(tree.get("reading_sequence") or [])}
    return sorted(tree["leaves"], key=lambda leaf: rank.get(leaf["chunk_id"], len(rank)))


# Được gọi bởi: attach_reading_streams
def _streams(tree):
    """Chia các khối thành từng luồng đọc theo trang.

    (streams, regions, sources): one stream per page scope and channel, with its items in source order."""
    streams = {}
    regions = {}
    sources = {}
    for leaf in tree.get("leaves", []):
        meta = leaf.get("structure_metadata") or {}
        page = leaf.get("page_number", 1)
        frame = leaf.get("page_image_path") or leaf.get("image_path", "")
        parent = meta.get("surya_parent_region_id")
        scope = parent or meta.get("reading_order_scope") or "page"
        kind = normalize_layout(leaf.get("layout_type"))
        channel = kind if kind in {"page_header", "page_footer", "footnote"} else "content"
        signature = (page, frame, str(scope), channel)
        identity = "reading:" + hashlib.sha256(json.dumps(signature).encode()).hexdigest()[:20]
        stream = streams.setdefault(
            identity,
            dict(
                id=identity,
                page_number=page,
                frame=frame,
                scope=str(scope),
                kind="region" if parent else channel if channel != "content" else "page",
                parent_stream_id=None,
                parent_source_id=None,
                items=[],
                status="source_order",
            ),
        )
        source = str(leaf.get("source_chunk_id") or leaf["chunk_id"])
        item = next((i for i in stream["items"] if i["source_id"] == source), None)
        if item is None:
            item = dict(
                source_id=source,
                leaf_ids=[],
                node_id=leaf.get("node_id"),
                kind=kind,
                reading_order=meta.get("reading_order"),
                order_source=meta.get("reading_order_source", ""),
                unresolved=bool(meta.get("reading_order_unresolved")),
                child_stream_ids=[],
            )
            stream["items"].append(item)
        item["leaf_ids"].append(leaf["chunk_id"])
        sources[(identity, source)] = item
        if meta.get("surya_region_id"):
            regions[(page, frame, str(meta["surya_region_id"]))] = (identity, source)
        leaf.update(reading_stream_id=identity, reading_stream_kind=stream["kind"])
    return streams, regions, sources


# Được gọi bởi: attach_reading_streams
def _link_region_streams(streams, regions, sources):
    """Gắn luồng đọc của bảng, hình vào khối cha.

    Order each stream's items, hang region streams under their parent item, and mark broken ones unresolved."""
    for stream in streams.values():
        items = stream["items"]
        native = any(
            i["order_source"] in {"surya_layout_model", "surya_full_page_model"} for i in items
        )
        ranks = [i["reading_order"] for i in items]
        valid = not any(i["unresolved"] for i in items)
        if native:
            valid &= all(type(r) is int and r >= 0 for r in ranks) and len(set(ranks)) == len(ranks)
        stream["status"] = (
            "unresolved" if not valid else "model_predicted" if native else "source_order"
        )
        if native and valid:
            items.sort(key=lambda i: i["reading_order"])
        if stream["kind"] == "region":
            owner = regions.get((stream["page_number"], stream["frame"], stream["scope"]))
            if owner and owner[0] != stream["id"]:
                stream["parent_stream_id"], stream["parent_source_id"] = owner
                sources[owner]["child_stream_ids"].append(stream["id"])
            else:
                stream["status"] = "unresolved"
    # Reject cyclic parent scopes rather than manufacturing a reading chain.
    for stream in streams.values():
        seen = set()
        current = stream
        while current:
            if current["id"] in seen:
                for identity in seen:
                    streams[identity]["status"] = "unresolved"
                break
            seen.add(current["id"])
            current = streams.get(current["parent_stream_id"])


# Được gọi bởi: attach_reading_streams
def _reading_sequence(tree, streams):
    """Danh sách mã đoạn theo thứ tự đọc.

    Leaf ids in document reading order, walking parent streams before the streams they own."""
    leaves = {l["chunk_id"]: l for l in tree.get("leaves", [])}
    visited = set()
    sequence = []

    def visit(stream):
        if stream["id"] in visited:
            return
        visited.add(stream["id"])
        for position, item in enumerate(stream["items"]):
            for identity in item["leaf_ids"]:
                leaf = leaves[identity]
                leaf.update(
                    reading_stream_position=position,
                    reading_stream_status=stream["status"],
                    parent_reading_stream_id=stream["parent_stream_id"],
                    reading_document_position=len(sequence),
                )
                sequence.append(identity)
            for child in item["child_stream_ids"]:
                visit(streams[child])

    roots = [s for s in streams.values() if not s["parent_stream_id"]]
    for stream in sorted(roots, key=lambda s: (s["page_number"], s["kind"] != "page")):
        visit(stream)
    for stream in streams.values():
        visit(stream)
    return sequence


# Được gọi bởi: build_document_structure, prepare_reading, apply_heading_hierarchy,
#   structure_for_version, sync_document_graph.Command.handle, layout_service.enrich_entity_graph
def attach_reading_streams(tree):
    """Gắn thông tin luồng đọc vào cây.

    Project source scopes into separate streams; never infer semantic continuation."""
    streams, regions, sources = _streams(tree)
    # [TRÍCH XUẤT HỢP ĐỒNG 56] chia các đoạn theo trang, tách riêng đầu trang, chân trang, chú thích
    _link_region_streams(streams, regions, sources)
    # [TRÍCH XUẤT HỢP ĐỒNG 57] sắp theo số thứ tự Surya, gắn chữ trong hình vào khối hình
    sequence = _reading_sequence(tree, streams)
    # [TRÍCH XUẤT HỢP ĐỒNG 58] nối thành một danh sách đoạn theo thứ tự đọc. Xong thì quay lại _extract_version (contract_pipeline_service.py)
    tree.update(
        reading_structure_schema="source-reading-streams-v1",
        reading_streams=list(streams.values()),
        reading_sequence=sequence,
        reading_policy="scope_order_not_semantic_continuation",
    )
    return tree


READING_ANALYSIS_SCHEMA = "surya-source-reading-v3"


# Được gọi bởi: layout_service._stage_reading
def prepare_reading(run):
    """Chuẩn bị thứ tự đọc từ kết quả của Surya.

    Keep supplied Surya streams and order without a semantic model review."""
    tree = run.structure
    tree.pop("reading_analysis", None)
    attach_reading_streams(tree)
    tree["reading_analysis"] = dict(
        schema=READING_ANALYSIS_SCHEMA,
        status="complete",
        source_fingerprint=tree.get("source_fingerprint"),
        provider="surya_source",
        semantic_review="disabled",
        source_ids=[l["chunk_id"] for l in tree["leaves"]],
        source_order_preserved=True,
        new_reading_edges=0,
        policy="Preserve Surya source order and containment without GLiNER review",
    )
    return tree


# ========================================================================================
# BƯỚC 3: tìm tiêu đề phần, chương, mục, điều (GLiNER2)
# ========================================================================================


# Measured exactly as written: the classifier reads these descriptions, so rewording them moves its scores
# ("Mục 2" fell from a section at .88 to a chapter at .54 when examples were added to the descriptions).
LABELS = {
    "part_heading": "Heading of a part or book of a code, the largest division (Phần, Part, Book, 编).",
    "chapter_heading": "Heading of a chapter (Chương, Chapter, 章, 장, Глава), with or without its title.",
    "section_heading": "Heading of a section inside a chapter or a numbered work item heading (Mục, Section, 节, 절).",
    "article_heading": "Heading of a single article or clause with its number and title (Điều 5. ..., Article 5, 第五条, 제5조, Статья 5).",
    "list_item": "A numbered paragraph or lettered point inside an article: 1. ..., a) ..., (i) ...",
    "body_text": "Ordinary sentence or paragraph of running text, a signature, date or address line.",
}
SCHEMA = "gliner2-heading-roles-v3"
# Second question for a block found as a part, chapter or section: is it a heading line at all? On the Civil Code the
# role labels took four sentences holding the word "phần" for parts ("Khi nhiều người ... một phần nghĩa vụ"); asked
# this, they scored .06 to .56 while every true part and chapter scored .75 or more.
LINE_LABELS = {
    "heading": "A title line that names a part, chapter or section of a document; not a sentence.",
    "sentence": "A sentence or numbered provision of running text that states a rule, with a verb.",
}
LINE_HEADING = 0.6
# Per kind: chapters and parts scored 1.00 when right; a work item "1.1. Thành phần công việc" scored .9 as a part.
# Sections: across the library (610 lines: every Phần/Chương/Mục/Tiểu mục line, its name line, page furniture and a
# sample of running text) only true section and sub-section lines took the section label, "Tiểu mục 3" as low as .45
# and "Mục 4" at .55; the heading-or-sentence check then scored each of them .97 or more.
THRESHOLDS = {"part_heading": 0.95, "chapter_heading": 0.9, "section_heading": 0.4}
KINDS = {"part_heading": "part", "chapter_heading": "chapter", "section_heading": "section"}
RANK = {"part": 1, "chapter": 2, "section": 3, "article": 4}
# The three Civil Code sub-sections and one section the role labels missed scored .53 to .85 as chapters.
WEAK_HEADING = 0.4
MAX_CHARS = 220


# Được gọi bởi: find_headings
def candidate(leaf):
    """Khối này đủ ngắn để có thể là tiêu đề không.

    Short text blocks: a heading is a line or two, never a table or figure. Page headers and footers are read too:
    the layout called "MỤC 2" at the foot of a page a footer, and the classifier puts real page numbers far below
    every threshold (chapter at most .45 against .9 across the library)."""
    return (
        leaf.get("layout_type") not in {"table", "figure"}
        and 0 < len(leaf.get("text", "").strip()) <= MAX_CHARS
        and leaf["text"].count("\n") <= 2
    )


# Được gọi bởi: inference_views.heading_roles
def infer_roles(units, predictor=None, task="role"):
    """Phần chạy trên máy GPU: đoán vai trò của từng dòng chữ.

    Runtime side: the best role and its confidence for each unit's text; task='line' asks heading or sentence."""
    from .gliner_identity_classifier import run_with_classifier

    if not isinstance(units, list) or any(
        not isinstance(u, dict)
        or not isinstance(u.get("id"), str)
        or not isinstance(u.get("text"), str)
        for u in units
    ):
        raise ValueError("Invalid heading units")
    if task not in ("role", "line"):
        raise ValueError("Invalid heading task")
    name = "block_role" if task == "role" else "line_kind"
    spec = {
        name: dict(
            labels=LABELS if task == "role" else LINE_LABELS,
            multi_label=False,
            class_act="softmax",
            cls_threshold=0.0,
            top_k=1,
        )
    }

    def read(model):
        rows = []
        for unit in units:
            out = model.classify_text(unit["text"], spec, include_confidence=True, max_len=256)[
                name
            ]
            best = out[0] if isinstance(out, list) else out
            rows.append(
                dict(id=unit["id"], role=best["label"], confidence=float(best["confidence"]))
            )
        return rows

    return dict(schema=SCHEMA, units=run_with_classifier(read, predictor) if units else [])


# Được gọi bởi: find_headings
def request_roles(units, task="role"):
    """Gọi máy GPU để phân loại dòng là tiêu đề hay nội dung."""
    from django.conf import settings
    from .contract_pipeline_service import runtime_post

    rows = []
    for offset in range(0, len(units), 256):
        # Waits while the GPU serves another request, as every other runtime call does.
        response = runtime_post(
        # [TRÍCH XUẤT HỢP ĐỒNG 86] gửi các dòng sang máy GPU. MỞ TỆP views/inference_views.py, hàm heading_roles
            settings.RAG_INFERENCE_URL.rstrip("/") + "/rag/heading_roles",
            dict(units=units[offset : offset + 256], task=task),
            timeout=(5, 600),
        )
        response.raise_for_status()
        result = response.json()
        if result.get("schema") != SCHEMA or len(result.get("units", [])) != len(
            units[offset : offset + 256]
        ):
            raise ValueError("Heading role runtime is outdated or invalid")
        rows.extend(result["units"])
    return rows


# Được gọi bởi: find_headings
def is_heading_line(row):
    """Dòng này có đủ chắc chắn là tiêu đề không."""
    if not row:
        return False
    return (
        row["confidence"] >= LINE_HEADING
        if row["role"] == "heading"
        else 1 - row["confidence"] >= LINE_HEADING
    )


# Được gọi bởi: find_headings
def accepted(row):
    """Vai trò mô hình đoán có vượt ngưỡng tin cậy không."""
    return row["role"] in THRESHOLDS and row["confidence"] >= THRESHOLDS[row["role"]]


# Được gọi bởi: layout_service._stage_headings
def find_headings(tree, requester=None):
    """Tìm tiêu đề phần, chương, mục và điều trong tài liệu.

    {leaf id: (kind, title)} for parts, chapters and sections (this model) and articles (the clause split).
    A heading split over two blocks ("CHƯƠNG I" / "NHỮNG QUY ĐỊNH CHUNG") is read again as one text, and the
    second block joins the heading when the model still calls the pair a heading of that kind."""
    requester = requester or request_roles
    leaves = reading_order(tree)
    clauses = tree.get("contract_clauses") or {}
    articles = {}
    if clauses.get("status") == "complete":
        by_id = {leaf["chunk_id"]: leaf for leaf in leaves}
        for clause in clauses["clauses"]:
            first = next((i for i in clause["source_ids"] if i in by_id), None)
            if first and " ".join(by_id[first]["text"].split()).startswith(
                " ".join(clause["title"].split())[:40]
            ):
                articles[first] = ("article", " ".join(clause["title"].split()))
    units = [
        dict(id=leaf["chunk_id"], text=leaf["text"])
        for leaf in leaves
        if candidate(leaf) and leaf["chunk_id"] not in articles
    ]
    roles = {row["id"]: row for row in requester(units)} if units else {}
    # [TRÍCH XUẤT HỢP ĐỒNG 85] hỏi từng dòng có phải tiêu đề không; requester ở đây là request_roles trong cùng tệp
    headings = dict(articles)
    # Page numbers, running heads and footers sit between a heading at the foot of a page and its name at the top
    # of the next; the pairing looks past them.
    texts = {leaf["chunk_id"]: leaf["text"] for leaf in leaves}
    found = {i: r for i, r in roles.items() if accepted(r)}
    # Heading roles below their threshold ("Tiểu mục 5" read as a chapter at .53) are kept as weak: the tree takes
    # one only when it carries the same numbering word as a section open around it.
    weak = {
        i: r
        for i, r in roles.items()
        if r["role"] in KINDS and not accepted(r) and r["confidence"] >= WEAK_HEADING
    }
    if found or weak:
        lines = {
            row["id"]: row
            for row in requester([dict(id=i, text=texts[i]) for i in [*found, *weak]], task="line")
        }
        found = {i: r for i, r in found.items() if is_heading_line(lines.get(i))}
        weak = {i: r for i, r in weak.items() if is_heading_line(lines.get(i))}
    # A heading the layout called page furniture stays in the sequence so its name on the next page can join it.
    order = [
        leaf["chunk_id"]
        for leaf in leaves
        if leaf.get("layout_type") not in FURNITURE or leaf["chunk_id"] in found
    ]
    position = {chunk: i for i, chunk in enumerate(order)}
    pairs = []
    for chunk, row in found.items():
        if chunk not in position:
            continue
        nxt = order[position[chunk] + 1] if position[chunk] + 1 < len(order) else None
        if nxt and nxt in roles and nxt not in found and nxt not in articles:
            pairs.append(dict(id=chunk + "|" + nxt, text=texts[chunk] + "\n" + texts[nxt]))
    joined = {row["id"]: row for row in requester(pairs)} if pairs else {}
    for chunk, row in found.items():
        kind = KINDS[row["role"]]
        title = " ".join(texts[chunk].split())
        for pair_id, pair in joined.items():
            first, second = pair_id.split("|")
            if first == chunk and pair["role"] == row["role"] and accepted(pair):
                title += " " + " ".join(texts[second].split())
                headings[second] = ("continuation", chunk)
        headings[chunk] = (kind, title)
    for chunk in weak:
        if chunk not in headings:
            headings[chunk] = ("weak", " ".join(texts[chunk].split()))
    return headings


# ========================================================================================
# BƯỚC 4: dựng lại cây mục theo các tiêu đề tìm được
# ========================================================================================


ITEM_NUMBER = re.compile(r"\s*(\d{1,3})\s*[.)]")
# A numbered paragraph or a lettered point ("2.", "3)", "a)", "đ)"): never a heading's name line.
LIST_MARK = re.compile(r"\s*(\d{1,3}\s*[.)]|[a-zđ]\))")
ROMAN = re.compile(r"[ivxlcdm]+")


OUTLINE_NUMBER = re.compile(r"\s*(\d{1,3}(?:\.\d{1,3})*)\.\s+\S")


# Được gọi bởi: apply_heading_hierarchy
def _seed_headings(tree, headings):
    """Tách các tiêu đề chắc chắn và chưa chắc chắn.

    (headings, weak): weak roles set aside, layout titles no model ranked added at section rank."""
    headings = dict(headings)
    # Heading roles below their threshold: taken only as a sibling of an open section with the same numbering word.
    weak = {chunk: found[1] for chunk, found in headings.items() if found[0] == "weak"}
    for chunk in weak:
        headings.pop(chunk)
    for leaf in tree["leaves"]:
        if (
            leaf["chunk_id"] not in headings
            and normalize_layout(leaf.get("layout_type")) == "title"
            and leaf.get("text", "").strip()
        ):
            headings[leaf["chunk_id"]] = (
                "section",
                " ".join(leaf["text"].split()),
                "layout_title_unranked",
            )
    continue_outline_numbers(tree, headings)
    return headings, weak


# Được gọi bởi: apply_heading_hierarchy
def _leads_to_heading(headings, following, by_chunk, chunk, steps=4):
    """Dòng này có dẫn ngay tới một điều hoặc tiêu đề khác không.

    A heading line and its name lead straight to the next article or heading through at most a few short
    unnumbered lines; a provision the model took for a heading is followed by more provisions."""
    current = following.get(chunk)
    for _ in range(steps):
        if current is None:
            return False
        if current in headings and headings[current][0] != "continuation":
            return True
        text = by_chunk[current].get("text", "").strip()
        if (
            not text
            or len(text) > 200
            or LIST_MARK.match(text)
            or normalize_layout(by_chunk[current].get("layout_type")) in {"table", "figure"}
        ):
            return False
        current = following.get(current)
    return False


# Được gọi bởi: apply_heading_hierarchy
def _open_heading(headings, heading_nodes, chunk):
    """Phần, chương hoặc mục đang mở mà dòng kế tiếp có thể là tên của nó.

    The part, chapter or section node a line right after it would name, through name lines already joined."""
    found = headings.get(chunk)
    if found and found[0] == "continuation":
        chunk = found[1]
    node = heading_nodes.get(chunk)
    return (
        node
        if node is not None and node["kind"] != "article" and len(headings.get(chunk, ())) == 2
        else None
    )


# Được gọi bởi: apply_heading_hierarchy
def _append_title(tree, node, extra):
    """Nối thêm chữ vào tiêu đề mục và cập nhật các đoạn bên trong."""
    node["title"] = node["title"] + " " + extra
    for other in tree["leaves"]:
        if other.get("node_id") == node["id"]:
            other["heading_path"] = other["heading_path"][:-1] + [node["title"]]


# Được gọi bởi: apply_heading_hierarchy
def _place_leaf(leaf, stack, node_id):
    """Gắn đoạn vào mục đang mở, kèm đường dẫn các tiêu đề cha."""
    leaf.update(
        node_id=node_id,
        ancestor_ids=[n["id"] for _, n in stack],
        heading_path=[n["title"] for _, n in stack],
    )


# Được gọi bởi: _heading_node, section_level, _names_open_heading, apply_heading_hierarchy
def outline_marker(title):
    """Từ đứng trước số của tiêu đề, như "mục" trong "Mục 2".

    The words before a heading's number: "mục" in "Mục 2 HÌNH THỨC SỞ HỮU", "tiểu mục" in "Tiểu mục 1",
    "section" in "Section 3". Empty when the heading has no number."""
    words = " ".join(title.split()).casefold().split()
    for index, word in enumerate(words):
        token = word.strip(".:,;()")
        if any(c.isdigit() for c in token) or (ROMAN.fullmatch(token) and index > 0):
            return " ".join(words[:index])
    return ""


# Được gọi bởi: _open_heading_node
def _heading_node(found, level, depth, parent_id, ordinal):
    """Tạo một node tiêu đề trong cây mục."""
    kind, title = found[0], found[1]
    return dict(
        id=f"h{ordinal}",
        parent_id=parent_id,
        kind=kind,
        title=title,
        ordinal=ordinal,
        level=depth,
        heading_rank=level,
        hierarchy_level_status=found[2] if len(found) > 2 else "model_supplied",
        structure_source="layout_title"
        if len(found) > 2
        else ("contract_clause_title" if kind == "article" else "gliner2_heading_role"),
        outline_marker=outline_marker(title) if kind == "section" else "",
    )


# Được gọi bởi: apply_heading_hierarchy
def _reparent_region(leaf, owner, nodes, kept_ids, placed, open_id):
    """Đặt bảng hoặc hình vào dưới tiêu đề đang mở.

    A region node (table, figure) keeps its own region parent; its outermost region goes under the open heading."""
    top = owner
    while top.get("parent_id") in kept_ids and top["parent_id"] != "root":
        top = nodes[top["parent_id"]]
    if top["id"] not in placed:
        top["parent_id"] = "root" if top.get("kind") in FURNITURE else open_id
        placed.add(top["id"])
    path = []
    node = owner
    while node is not None:
        path.append(node)
        node = nodes.get(node.get("parent_id"))
    path.reverse()
    leaf.update(
        ancestor_ids=[n["id"] for n in path], heading_path=[n["title"] for n in path]
    )


# Được gọi bởi: _open_heading_node
def section_level(title, stack, base):
    """Cấp của một mục so với các mục đang mở.

    Structure rule for headings the model calls sections: one with the same marker as an open section is its
    sibling; one with a new marker that appears inside an open section is a level below it ("Tiểu mục 1" inside
    "Mục 1"), as an outline is read. Any language: only the words before the number are compared."""
    marker = outline_marker(title)
    open_sections = [
        (level, node)
        for level, node in stack
        if node.get("kind") == "section" and node.get("outline_marker")
    ]
    if not marker or not open_sections:
        return base
    for level, node in open_sections:
        if node.get("outline_marker") == marker:
            return level
    return open_sections[-1][0] + 0.1


# Được gọi bởi: _seed_headings
def continue_outline_numbers(tree, headings):
    """Nhận thêm tiêu đề đánh số nối tiếp, như "10." sau "9.".

    Structure rule for documents not divided into articles (a rate appendix numbered "9.", "9.1.", "9.2."): a short
    line whose outline number continues a heading already found is a heading too, whatever the layout called it —
    "10." after the heading "9.", "10.1." after "10.", "10.2." after "10.1.". In a law "1." opens a paragraph of an
    article, so documents with articles are left alone."""
    clauses = tree.get("contract_clauses") or {}
    if clauses.get("status") == "complete" and clauses.get("clauses"):
        return
    numbered = set()
    for leaf in reading_order(tree):
        text = " ".join(leaf.get("text", "").split())
        match = OUTLINE_NUMBER.match(text)
        # A rate appendix names its item in full: "10. Kiểm định xe ô tô chở người trên 39 chỗ (…) (KĐCG.10)" is 221
        # characters. Its numbered instructions ("4.2. Định mức … chưa bao gồm …", 240 to 411 characters, or "4.7. Áp dụng
        # kết quả …:") are provisions: a heading names, it does not end a sentence or open a list.
        if (
            not match
            or normalize_layout(leaf.get("layout_type")) in FURNITURE | {"table", "figure"}
            or len(text) > 230
            or text[-1] in ".:;"
        ):
            continue
        number = tuple(int(part) for part in match.group(1).split("."))
        found = headings.get(leaf["chunk_id"])
        if found and found[0] != "continuation":
            numbered.add(number)
            continue
        if found:
            continue
        previous = number[:-1] + (number[-1] - 1,)
        if previous in numbered or (
            number[-1] == 1 and len(number) > 1 and number[:-1] in numbered
        ):
            headings[leaf["chunk_id"]] = ("section", text, "outline_number_continuation")
            numbered.add(number)


# Được gọi bởi: apply_heading_hierarchy
def detach_heading_lines(tree, lines):
    """Bỏ dòng tiêu đề chương, mục khỏi cuối điều liền trước.

    The clause split runs to the next article, so the part, chapter or section heading that opens the next
    article group closes the previous article's text ("… 05 ngày làm việc / Mục 3 / ĐĂNG KÝ GIÁM HỘ"). Once the
    tree holds those lines as heading nodes they leave the end of that article's sources and text."""
    clauses = tree.get("contract_clauses") or {}
    if clauses.get("status") != "complete" or not lines:
        return
    texts = {leaf["chunk_id"]: leaf.get("text", "") for leaf in tree.get("leaves", [])}
    for clause in clauses["clauses"]:
        ids, content = list(clause.get("source_ids", [])), clause.get("content", "")
        while len(ids) > 1 and ids[-1] in lines:
            line = texts.get(ids[-1], "").strip()
            at = content.rstrip().rfind(line) if line else -1
            # Never leave an article with its title alone: a heading line there is the article's own text.
            if (
                at < 0
                or content[at + len(line) :].strip()
                or " ".join(content[:at].split()) == " ".join(clause.get("title", "").split())
            ):
                break
            content = content[:at].rstrip()
            ids.pop()
        clause.update(source_ids=ids, content=content)


# Được gọi bởi: apply_heading_hierarchy
def _is_article_text(leaf, found, stack, last_item, article_text, leads_to_heading):
    """Dòng được đoán là tiêu đề nhưng thật ra là chữ của điều đang mở.

    found: (kind, title) from a model, or (kind, title, status) for a title only the layout model labelled.
    last_item: number of the article's last numbered paragraph. article_text: the article already has text."""
    if not found or stack[-1][1].get("kind") != "article":
        return False
    if len(found) > 2:
        # A layout title numbered right after the article's previous numbered paragraph ("1. Trừ trường hợp …" then
        # "2.Khi thực hiện …") continues that list, it does not head the articles after it.
        item = ITEM_NUMBER.match(leaf.get("text", ""))
        return bool(item) and last_item is not None and int(item.group(1)) == last_item + 1
    # A part, chapter or section right after an article's title, before the article has any text, is its text;
    # in an article with text it must lead to the next article or heading, else it is a provision of the article.
    return found[0] in ("part", "chapter", "section") and not (article_text and leads_to_heading)


# Được gọi bởi: apply_heading_hierarchy
def _names_open_heading(leaf, found, next_is_name, leads_to_heading):
    """Dòng ngắn đứng ngay sau một tiêu đề có phải là tên của tiêu đề đó không.

    Short lines after a heading that lead to the next article or heading are its name ("Mục 6" / "GHI VÀO SỔ …"
    / "Điều 30. …"), whatever the layout called them. next_is_name: the next line already is the second half of a heading."""
    # A name line the model ranked on its own (no number of its own) is still that heading's name.
    unnumbered = (
        found
        and len(found) == 2
        and found[0] not in ("article", "continuation")
        and not outline_marker(found[1])
    )
    text = leaf.get("text", "")
    return (
        (not found or unnumbered)
        and normalize_layout(leaf.get("layout_type")) not in FURNITURE | {"table", "figure"}
        and not LIST_MARK.match(text)
        and 0 < len(text.strip()) <= 200
        and leads_to_heading
        and not next_is_name
    )


# Được gọi bởi: apply_heading_hierarchy
def _open_heading_node(found, stack, rank, ordinal):
    """Tạo node cho tiêu đề mới và mở nó trong stack; đóng các tiêu đề đang mở cùng bậc hoặc thấp hơn."""
    kind = found[0]
    level = rank.get(kind, rank["section"])
    if kind == "section" and len(found) == 2:
        level = section_level(found[1], stack, level)
    while len(stack) > 1 and stack[-1][0] >= level:
        stack.pop()
    node = _heading_node(found, level, len(stack), stack[-1][1]["id"], ordinal)
    stack.append((level, node))
    return node


# Được gọi bởi: apply_heading_hierarchy
def _set_node_depths(kept, nodes):
    """Tính lại độ sâu của các node giữ lại sau khi chúng đổi mục cha."""
    for node in kept:
        if node["id"] == "root":
            continue
        depth, current = 0, node
        while current.get("parent_id") in nodes:
            depth += 1
            current = nodes[current["parent_id"]]
        node["level"] = depth


# Được gọi bởi: layout_service._stage_headings
def apply_heading_hierarchy(tree, headings, rank):
    """Dựng lại cây mục theo các tiêu đề tìm được: phần, chương, mục, điều.

    Rebuild the heading nodes of a tree from headings found by models; leaves and region nodes stay.

    headings: {leaf id: (kind, title)} with kind in rank, or ('continuation', leaf id of its heading) for the second
    block of a heading split over two. A heading closes every open heading of its rank or a lower one, so articles
    sit inside their section, sections inside their chapter. A title the layout model labelled but no model ranked
    keeps a node at section rank, so a document without found headings loses none of its titles.
    Region nodes (tables, figures) move under the heading open where they start; page furniture stays at the root.
    """
    nodes = {n["id"]: n for n in tree["nodes"]}
    kept = [n for n in tree["nodes"] if n["id"] == "root" or n.get("kind") not in HEADING_KINDS]
    kept_ids = {n["id"] for n in kept}
    headings, weak = _seed_headings(tree, headings)
    sequence = reading_order(tree)
    content = [
        leaf["chunk_id"]
        for leaf in sequence
        if normalize_layout(leaf.get("layout_type")) not in FURNITURE
        or len(headings.get(leaf["chunk_id"], ())) == 2
    ]
    following = dict(zip(content, content[1:]))
    by_chunk = {leaf["chunk_id"]: leaf for leaf in sequence}
    created, placed, heading_nodes = [], set(), {}
    ordinal = max([n.get("ordinal", 0) for n in tree["nodes"]] + [0]) + 1
    stack = [(0, nodes["root"])]
    previous, last_item, article_text = None, None, False
    for leaf in sequence:
        chunk = leaf["chunk_id"]
        furniture = normalize_layout(leaf.get("layout_type")) in FURNITURE
        found = headings.get(chunk)
        in_article = stack[-1][1].get("kind") == "article"

        # 1. Dòng này có phải tiêu đề không?
        if chunk in weak and (found is None or len(found) > 2):
            # A weak role counts when an open section carries the same numbering word.
            marker = outline_marker(weak[chunk])
            if marker and any(
                node.get("kind") == "section" and node.get("outline_marker") == marker
                for _, node in stack
            ):
                headings[chunk] = found = ("section", weak[chunk])
        leads = _leads_to_heading(headings, following, by_chunk, chunk)
        if _is_article_text(leaf, found, stack, last_item, article_text, leads):
            found = None
        named = _open_heading(headings, heading_nodes, previous)
        next_is_name = headings.get(following.get(chunk), ("",))[0] == "continuation"
        if named and _names_open_heading(leaf, found, next_is_name, leads):
            head = headings[previous][1] if headings[previous][0] == "continuation" else previous
            headings[chunk] = found = ("continuation", head)
            _append_title(tree, named, " ".join(leaf["text"].split()))
        ranked = previous in heading_nodes and len(headings.get(previous, ())) == 2
        if found and len(found) > 2 and ranked and headings[previous][0] != "continuation":
            # A title the layout model labelled right after a heading a model ranked is that heading's name:
            # "Mục 2" / "ĐĂNG KÝ KẾT HÔN" is one section, not two sections side by side.
            _append_title(tree, heading_nodes[previous], found[1])
            headings[chunk] = found = ("continuation", previous)
        if found and len(found) > 2 and in_article and following.get(chunk) is not None:
            # A title no model ranked inside an open article, with more of that article after it, is a line of the
            # article; one right before the next heading may be a section name.
            if following[chunk] not in headings:
                found = None

        # 2. Nhớ lại chỗ đang đọc để xét dòng sau.
        if not found and in_article and not furniture:
            article_text = True
            if item := ITEM_NUMBER.match(leaf.get("text", "")):
                last_item = int(item.group(1))
        if not furniture or (found and len(found) == 2):
            # A page number between a heading and its name does not separate them; a heading the layout called a
            # footer ("MỤC 2" at the foot of a page) still takes the name that opens the next page.
            previous = chunk

        # 3. Gắn dòng vào cây.
        if found and found[0] == "continuation":
            if node := heading_nodes.get(found[1]):
                _place_leaf(leaf, stack, node["id"])
                continue
            found = None
        if found:
            if found[0] == "article":
                last_item, article_text = None, False
            node = _open_heading_node(found, stack, rank, ordinal)
            ordinal += 1
            created.append(node)
            nodes[node["id"]] = heading_nodes[chunk] = node
            _place_leaf(leaf, stack, node["id"])
            continue
        owner = nodes.get(leaf.get("node_id"))
        if owner is not None and owner["id"] in kept_ids and owner["id"] != "root":
            _reparent_region(leaf, owner, nodes, kept_ids, placed, stack[-1][1]["id"])
        else:
            _place_leaf(leaf, stack, stack[-1][1]["id"])
    _set_node_depths(kept, nodes)
    tree["nodes"] = kept + created
    tree["structure_method"] = "model_headings_and_clause_titles"
    lines = {chunk for chunk, node in heading_nodes.items() if node["kind"] != "article"}
    lines |= {
        chunk
        for chunk, found in headings.items()
        if found[0] == "continuation" and found[1] in lines
    }
    detach_heading_lines(tree, lines)
    return attach_reading_streams(tree)


# ========================================================================================
# LẤY CÂY MỤC cho các module khác
# ========================================================================================


# Được gọi bởi: structure_for_version, analyze_document_structure,
#   sync_document_graph.Command.handle,
#   contract_pipeline_service.LayoutExtractionService._resume_graph_publication
def source_fingerprint(records):
    """Mã băm của nội dung gốc, để biết tài liệu có đổi không."""
    fields = [
        dict(
            id=r["chunk_id"],
            text=r.get("text", ""),
            page=r.get("page_number"),
            metadata=r.get("structure_metadata") or {},
            image=r.get("image_path", ""),
            layout=r.get("layout_type"),
            bbox=r.get("bbox") or [],
        )
        for r in records
    ]
    return hashlib.sha256(
        json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


# Được gọi bởi: extraction_service.ClauseExtractService.extract_version,
#   contract_search_service.answer_with_knowledge, contract_search_service.compare_with_law,
#   contract_search_service.search_contract, knowledge_search_service.refresh_snapshot
def structure_for_version(version, records, title):
    """Lấy cây mục đã lưu để tìm kiếm, không chạy mô hình.

    Use the stored analysis in retrieval; never invoke a model on search."""
    from ai.ai_extract.repositories import layout_repository

    run = layout_repository.latest_run(version, completed=True)
    stored = run.structure if run else None
    if (
        stored
        and stored.get("schema") in {"model-document-structure-v1", "document-structure-v2"}
        and stored.get("source_fingerprint") == source_fingerprint(records)
    ):
        originals = {r["chunk_id"]: r for r in records}
        leaves = [dict(originals[leaf["source_chunk_id"]], **leaf) for leaf in stored["leaves"]]
        # Stored leaves hold structural fields; current records add tenant,
        # document identity and URLs that are not persisted by ingestion.
        for leaf in leaves:
            for key in (
                "document_id",
                "contract_id",
                "version_id",
                "version_number",
                "original_name",
                "source_url",
                "source_location",
            ):
                if key in originals[leaf["source_chunk_id"]]:
                    leaf[key] = originals[leaf["source_chunk_id"]][key]
        return attach_reading_streams(dict(stored, leaves=leaves))
    tree = build_document_structure(records, title)
    tree["structure_status"] = (
        "legacy_structure" if not stored else "source_changed_requires_reanalysis"
    )
    tree["analysis"] = dict(model_analysis_available=False)
    return tree


# Được gọi bởi: layout_extractor.document_records
def process_hierarchical_chunks(raw_chunks, doc_title="Document"):
    """Đánh số và chuẩn hoá loại khối trước khi dựng cây mục."""
    chunks = [dict(record) for record in raw_chunks]
    for index, chunk in enumerate(chunks, 1):
        chunk["chunk_id"] = index
        chunk["original_layout_type"] = chunk.get("layout_type", "")
        chunk["layout_type"] = normalize_layout(chunk.get("layout_type"))
        # Keep page/region boundaries and original text. Hierarchy and leaf
        # budgets are handled once by the shared structure builder.
        if chunk["layout_type"] == "title" and not chunk.get("heading_level"):
            chunk["heading_source"] = "surya_layout"
            chunk["hierarchy_level_status"] = "unspecified_by_layout"
    return chunks


# Được gọi bởi: layout_service.PageExtractionSession.process_page
def analyze_document_structure(records, title):
    """Dựng cây mục của tài liệu, không dùng LLM.

    Build the source tree; A3 never calls a generative structure model."""
    from django.conf import settings

    tree = build_document_structure(records, title)
    # [TRÍCH XUẤT HỢP ĐỒNG 53] dựng cây từ các khối chữ
    tree["source_fingerprint"] = source_fingerprint(records)
    tree["analysis"] = dict(
        provider="source",
        entity_provider=getattr(settings, "A3_ENTITY_PROVIDER", "disabled"),
        relation_provider="model_labels_and_explicit_source_metadata",
        validation_scope="source_projection_without_heuristic_heading_inference",
    )
    return tree


# ========================================================================================
# NGỮ CẢNH BẢNG: tiêu đề cột, nhãn hàng của một dòng bảng
# ========================================================================================


# Được gọi bởi: context_text, knowledge_answer_service._pod_record,
#   knowledge_answer_service.distinct_document_passages
def table_context(leaf):
    """Tiêu đề cột và nhãn hàng của một dòng bảng."""
    metadata = leaf.get("structure_metadata") or {}
    if metadata.get("table_structure_status") in {
        "unresolved",
        "unavailable",
        "rejected",
        "failed",
    }:
        return {}
    headers = metadata.get("table_headers") or []
    values = metadata.get("table_values")
    if not isinstance(headers, list) or not headers:
        return {}
    if values is None and isinstance(metadata.get("table_rows"), list):
        rows = metadata["table_rows"]
        row = leaf.get("table_source_row", leaf.get("source_line", 1) - 1)
        if isinstance(row, int) and 0 <= row < len(rows):
            values = rows[row]
    if not isinstance(values, list):
        return dict(headers=headers, status="row_mapping_unavailable")
    # Do not invent column headers for ragged rows or infer a unit from a
    # numeric value. Preserve header text (including explicit unit notation).
    if len(values) != len(headers):
        return dict(headers=headers, values=values, status="ambiguous_columns")
    return dict(
        status="source_aligned",
        row_number=metadata.get("table_row", leaf.get("table_source_row")),
        cells=[
            dict(column=i + 1, header=h, value=v) for i, (h, v) in enumerate(zip(headers, values))
        ],
        row_context=values[0] if values else "",
        header_origin=metadata.get("table_header_origin", "source_first_row_unverified"),
    )


# Được gọi bởi: contract_pipeline_service.LayoutExtractionService.index_dense,
#   contract_pipeline_service._review_context, contract_pipeline_service._source_passages
def context_text(leaf):
    """Viết ngữ cảnh bảng thành chữ; quá dài thì bỏ hẳn thay vì cắt ngang ô."""
    context = table_context(leaf)
    if not context:
        return ""
    text = json.dumps(context, ensure_ascii=False)
    # Omit oversized context rather than clipping inside a cell or unit.
    return (
        "Table context (source metadata): " + text
        if len(text) <= 2400
        else "Table context exceeds input budget; consult original table."
    )
