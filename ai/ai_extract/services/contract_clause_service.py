"""Find contract clauses with the model, without text patterns.

A clause runs from one model-detected clause number to the next one; gliner2-multi
reads the clause numbers in any language. Parties are not read here: the names of
people and organizations come from entity extraction (gliner_entity_service).
"""

import re

SCHEMA = "contract-clauses-v8-gliner2-multi"
CLAUSE_LABEL = "clause number"
# gliner2-multi on 2 laws + 6 contracts: .4 missed "ĐIỀU V." / "ĐIỀU X" alone on a block (scored .32/.29), .25 kept
# them and added nothing (scratch/entity-eval/clause_label_probe.py). shortcut: tuned on those 8; measure on more.
CLAUSE_CONFIDENCE = 0.25
# A clause number may follow the previous one after one heading the model missed.
MAX_NUMBER_STEP = 2
SUB_NUMBER = re.compile(r"\d\.\d")
CLAUSE_BATCH_SIZE = 8
MIN_CLAUSES = 2
ROMAN_NUMBER = re.compile(r"\b(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})\b")
ROMAN_VALUES = dict(i=1, v=5, x=10, l=50, c=100)
HAN_NUMBER = re.compile("[一二三四五六七八九十百]+")
HAN_DIGITS = {digit: value for value, digit in enumerate("一二三四五六七八九", 1)}
# Footnotes number their notes 1, 2, 3 too: in a Quảng Ninh apartment contract they were taken for clauses in place of
# Điều 1-3, which Surya laid out as titles. Surya's footnote layout keeps them out of the clause text.
EXCLUDED_LAYOUTS = {"page_header", "page_footer", "footnote"}
PREAMBLE_TITLE = "Thông tin các bên"


# ========================================================================================
# BƯỚC 1: tìm các cụm đánh số điều khoản (chạy trên máy GPU)
# ========================================================================================


# Được gọi bởi: find_clause_numbers
def _read_spans(network, texts, labels, threshold):
    """Cho mô hình đọc văn bản và trả về các cụm khớp với nhãn."""
    return network.inference(
        texts=texts,
        labels=labels,
        relations=[],
        threshold=threshold,
        adjacency_threshold=0.6,
        relation_threshold=0.8,
        return_relations=False,
        flat_ner=True,
        multi_label=False,
        batch_size=2,
    )


# Được gọi bởi: infer_contract_clauses
def find_clause_numbers(text, units, network):
    """Dùng GLiNER2 tìm các cụm đánh số điều khoản, đọc từng khối một.

    Read one source block at a time; across a whole document the model takes tax codes for numbers."""
    from .gliner_entity_service import text_windows

    pending = [(a + offset, window) for a, b in units for offset, window in text_windows(text[a:b])]
    found = {}
    for index in range(0, len(pending), CLAUSE_BATCH_SIZE):
        batch = pending[index : index + CLAUSE_BATCH_SIZE]
        output = _read_spans(
            network, [window for _, window in batch], [CLAUSE_LABEL], CLAUSE_CONFIDENCE
        )
        for (base, _), spans in zip(batch, output):
            for span in spans:
                start = base + span["start"]
                if start not in found or found[start]["confidence"] < span["score"]:
                    found[start] = dict(
                        label=CLAUSE_LABEL,
                        text=span["text"],
                        start=start,
                        end=base + span["end"],
                        confidence=float(span["score"]),
                    )
    return sorted(found.values(), key=lambda item: item["start"])


# Được gọi bởi: inference_views.contract_clauses
def infer_contract_clauses(text, units=None, network=None):
    """Phần chạy trên máy GPU: trả về các cụm đánh số của tài liệu.

    Runtime side: return raw clause-number spans for one document."""
    if not isinstance(text, str):
        raise ValueError("Invalid contract text")
    units = units or [[0, len(text)]]
    if any(
        not isinstance(u, list) or len(u) != 2 or not 0 <= u[0] <= u[1] <= len(text) for u in units
    ):
        raise ValueError("Invalid contract source units")
    from . import gliner_entity_service as entity_service
    from .gliner_identity_classifier import MODEL_ID

    if network is None:
        return entity_service.run_with_gliner25(
            lambda model: infer_contract_clauses(text, units, network=entity_service.Gliner2Spans(model))
        )
    starts = find_clause_numbers(text, units, network)
    return dict(
        schema=SCHEMA,
        model=MODEL_ID,
        starts=starts,
        parties=[],
    )


# ========================================================================================
# BƯỚC 2: đọc số và chọn dãy số điều hợp lý
# ========================================================================================


# Được gọi bởi: clause_starts, gliner_entity_service._clause_labels,
#   passage_reference_service._article_part, passage_reference_service._clause_index,
#   passage_reference_service.link_references, passage_reference_service.target_leaves
def _number_value(text):
    """Đổi "5", "IV" hoặc số chữ Hán thành con số.

    The value of Arabic, Roman or Han clause numbers; contracts number clauses in all three."""
    digits = re.search(r"\d+", text)
    if digits:
        return int(digits.group())
    roman = next(
        (match.group() for match in ROMAN_NUMBER.finditer(text.casefold()) if match.group()), None
    )
    if roman:
        values = [ROMAN_VALUES[letter] for letter in roman]
        return sum(
            -value if value < following else value
            for value, following in zip(values, values[1:] + [0])
        )
    han = HAN_NUMBER.search(text)
    if han:
        total = current = 0
        for character in han.group():
            if character in HAN_DIGITS:
                current = HAN_DIGITS[character]
            else:
                total += max(current, 1) * (10 if character == "十" else 100)
                current = 0
        return total + current
    return None


# Được gọi bởi: passage_reference_service._cites_clause
def numbering_word(text):
    """Từ đứng trước số, để phân biệt "Điều 5" với "tháng 5".

    "Điều 5" and "tháng 5" carry the same number; the word in front tells a clause from a date."""
    words = text.split()
    return re.sub(r"[\d\W_]", "", HAN_NUMBER.sub("", words[0])).casefold() if words else ""


# Được gọi bởi: _opens_line, clause_segments
def _heading_start(text, span):
    """Vị trí bắt đầu thật của tiêu đề, gồm cả chữ "Điều" đứng trước số.

    A span holding only '1' or 'VI' belongs to the word before it, such as 'Điều 1' or 'ĐIỀU VI'."""
    start = span["start"]
    if len(span["text"].split()) != 1:
        return start
    cursor = start
    while cursor > 0 and text[cursor - 1].isspace():
        cursor -= 1
    if cursor == 0 or not text[cursor - 1].isalpha():
        return start
    while cursor > 0 and not text[cursor - 1].isspace():
        cursor -= 1
    return cursor


# Được gọi bởi: clause_starts
def _opens_line(text, span):
    """Cụm này có đứng ở đầu dòng không."""
    start = _heading_start(text, span)
    return not text[text.rfind("\n", 0, start) + 1 : start].strip()


# Được gọi bởi: build_clauses
def clause_starts(spans, text, title_ranges=()):
    """Chọn dãy số điều tăng dần hợp lý nhất, bỏ các số không phải tiêu đề điều.

    Keep the best sequence of nearly consecutive numbers; a tax code or amount is too far away.
    Prefer spans that open a line, are not sub-numbers (5.1), and sit inside a Surya title/section_header block."""
    numbered = [
        (value, span)
        for span in spans
        for value in [_number_value(span["text"])]
        if value is not None
    ]
    if not numbered:
        return list(spans)
    opens = [_opens_line(text, span) for _, span in numbered]
    in_title = [
        any(a <= span["start"] < b for a, b in title_ranges)
        for _, span in numbered
    ]
    weight = [
        1 + opens[i] + (not SUB_NUMBER.search(span["text"])) + in_title[i]
        for i, (_, span) in enumerate(numbered)
    ]
    best = [(weight[index], [index]) for index in range(len(numbered))]
    for index, (value, _) in enumerate(numbered):
        for previous in range(index):
            if 0 < value - numbered[previous][0] <= MAX_NUMBER_STEP:
                row = best[previous]
                candidate = (row[0] + weight[index], row[1] + [index])
                if candidate[0] > best[index][0]:
                    best[index] = candidate
    chain = max(best, key=lambda row: (row[0], len(row[1])))
    return [numbered[index][1] for index in chain[1]]


# ========================================================================================
# BƯỚC 3: cắt văn bản thành từng điều
# ========================================================================================


# Được gọi bởi: clause_segments
def _title(text, span, start, end):
    """Lấy tiêu đề điều khoản: từ cụm đánh số tới hết tên điều."""
    cursor = span["end"]
    while cursor < end and text[cursor] in " .:：。\t-":
        cursor += 1
    stop = cursor
    while stop < end and text[stop] not in ".\n:：。":
        stop += 1
    return " ".join(text[start:stop].split())[:255]


# Được gọi bởi: clause_segments
def _source_ids(sources, start, end):
    """Các khối chữ gốc nằm trong đoạn từ start tới end."""
    return [identity for a, b, identity in sources if a < end and start < b]


# Được gọi bởi: build_clauses
def clause_segments(text, sources, starts):
    """Cắt văn bản thành từng điều; phần trước điều đầu tiên là phần mở đầu.

    Cut text at the chosen clause numbers; any text before the first one is the preamble."""
    clauses = []
    positions = [_heading_start(text, span) for span in starts]
    if text[: positions[0]].strip():
        clauses.append(
            dict(
                title=PREAMBLE_TITLE,
                clause_type="preamble",
                content=text[: positions[0]].strip(),
                source_ids=_source_ids(sources, 0, positions[0]),
            )
        )
    for index, span in enumerate(starts):
        start = positions[index]
        end = positions[index + 1] if index + 1 < len(positions) else len(text)
        clauses.append(
            dict(
                title=_title(text, span, start, end),
                clause_type="clause",
                number=text[start : span["end"]],
                content=text[start:end].strip(),
                source_ids=_source_ids(sources, start, end),
            )
        )
    return clauses


# Được gọi bởi: extract_from_text
def build_clauses(text, sources, result, title_ranges=()):
    """Từ các cụm đánh số, tạo ra danh sách điều khoản.

    Turn raw spans into clause segments. Parties are not read here, so `parties` stays empty."""
    starts = clause_starts(result.get("starts", []), text, title_ranges=title_ranges)
    if len(starts) < MIN_CLAUSES:
        return dict(status="no_clauses", clauses=[], parties=[])
    return dict(status="complete", clauses=clause_segments(text, sources, starts), parties=[])


# Được gọi bởi: extract_from_text
def request_contract_clauses(text, units=None):
    """Gọi máy GPU để tìm các cụm đánh số điều khoản."""
    import requests
    from django.conf import settings

    response = requests.post(
    # [TRÍCH XUẤT HỢP ĐỒNG 72] gửi văn bản sang máy GPU. MỞ TỆP views/inference_views.py, hàm contract_clauses
        settings.RAG_INFERENCE_URL.rstrip("/") + "/rag/contract_clauses",
        json=dict(text=text, units=units),
        timeout=(5, 600),
    )
    response.raise_for_status()
    result = response.json()
    if result.get("schema") != SCHEMA:
        raise ValueError("Contract clause runtime is outdated or invalid")
    return result


# Được gọi bởi: prepare_contract_clauses
def extract_from_text(text, sources=(), requester=None, heading_units=None, title_ranges=()):
    """Tách một văn bản thành các điều khoản."""
    if not text.strip():
        return dict(status="empty", clauses=[], parties=[])
    units = heading_units if heading_units is not None else ([[a, b] for a, b, _ in sources] or None)
    return build_clauses(
        text,
        sources,
        (requester or request_contract_clauses)(text, units),
        # [TRÍCH XUẤT HỢP ĐỒNG 71] hỏi máy GPU chỗ bắt đầu từng điều (request_contract_clauses)
        title_ranges=title_ranges,
    )


# ========================================================================================
# CẢ LUỒNG: tách điều khoản của một tài liệu rồi lưu
# ========================================================================================


# Được gọi bởi: prepare_contract_clauses, contract_search_service._contract_review_sources,
#   contract_search_service.compare_with_law
def source_text(tree):
    """Nối các đoạn thành một văn bản và nhớ vị trí của từng đoạn.

    Join readable sources in document order and remember where each one sits."""
    parts, sources, cursor = [], [], 0
    for leaf in tree.get("leaves", []):
        value = (leaf.get("text") or "").strip()
        if (
            not value
            or leaf.get("retrieval_excluded")
            or leaf.get("layout_type") in EXCLUDED_LAYOUTS
        ):
            continue
        parts.append(value)
        sources.append((cursor, cursor + len(value), leaf["chunk_id"]))
        cursor += len(value) + 1
    return "\n".join(parts), sources


# Được gọi bởi: prepare_contract_clauses
def attach_clause_headings(tree, clauses):
    """Gắn tên điều vào từng đoạn bên trong điều đó.

    Each passage is headed by the clause the clause step placed it in, so a body such as
    "Ủy ban nhân dân cấp xã nơi cư trú…" is searched and cited as part of "Điều 13. Thẩm quyền…".
    Layout headings mark only some clause titles, and such a title would otherwise head every
    later passage up to the next marked one."""
    plain = lambda text: " ".join(str(text).split())
    titles = {plain(c["title"]) for c in clauses if c.get("title")}
    owner = {
        source: plain(c["title"]) for c in clauses if c.get("title") for source in c["source_ids"]
    }
    for leaf in tree.get("leaves", []):
        path = [h for h in leaf.get("heading_path", []) if plain(h) not in titles]
        if leaf["chunk_id"] in owner:
            path.append(owner[leaf["chunk_id"]])
        leaf["heading_path"] = path


# Được gọi bởi: extraction_service.ClauseExtractService.extract_version,
#   layout_service.extract_clauses_stage
def prepare_contract_clauses(tree, version, requester=None):
    """Bước tách điều khoản: lưu vào cây mục và database.

    Store clauses on the tree for Neo4j and in the database. Other entities stay graph-only."""
    from ai.ai_extract.repositories import extraction_repository

    text, sources = source_text(tree)
    layouts = {leaf["chunk_id"]: leaf.get("layout_type") for leaf in tree.get("leaves", [])}
    heading_units = [[a, b] for a, b, cid in sources if layouts.get(cid) != "table"] or None
    title_ranges = tuple(
        (a, b) for a, b, cid in sources if layouts.get(cid) == "title"
    )
    result = extract_from_text(
    # [TRÍCH XUẤT HỢP ĐỒNG 70] tách cả văn bản thành các điều khoản
        text,
        sources,
        requester,
        heading_units=heading_units,
        title_ranges=title_ranges,
    )
    result.update(schema=SCHEMA, source_fingerprint=tree.get("source_fingerprint", ""))
    pages = {leaf["chunk_id"]: leaf.get("page_number") for leaf in tree.get("leaves", [])}
    for clause in result["clauses"]:
        clause["source_pages"] = sorted({pages[i] for i in clause["source_ids"] if pages.get(i)})
    if result["status"] == "complete":
        # Model inference can outlive a pooled database connection.
        from ai.ai_extract.repositories import layout_repository

        layout_repository.ensure_write_connection()
        extraction_repository.replace_contract_clauses(version, result["clauses"])
        # [TRÍCH XUẤT HỢP ĐỒNG 74] LƯU ĐIỀU KHOẢN vào PostgreSQL. Xong thì quay lại extract_clauses_stage (layout_service.py)
    tree["contract_clauses"] = result
    if result["status"] == "complete":
        attach_clause_headings(tree, result["clauses"])
    return result


# ========================================================================================
# SAU KHI DUYỆT THỰC THỂ: đánh dấu tên quá phổ biến
# ========================================================================================


# Only names link clauses: a value ("50%", "30 ngày") or a place ("Việt Nam") alone in two clauses is not one thing.
# A name in most clauses ("Hợp Đồng", "Bên Bán") would tie every clause to every other. gliner2.5 also reads dates,
# addresses and numbers: values too. What a value is for is the role the
# LLM review gives it (entity_review_service), shown beside it.
VALUE_LABELS = {"số tiền", "tỉ lệ phần trăm", "thời hạn", "ngày tháng", "địa chỉ", "mã số hoặc liên lạc", "tên địa danh"}


# Được gọi bởi: layout_service._review_entities
def mark_common_names(tree):
    """Đánh dấu tên quá phổ biến để không dùng nối các điều khoản.

    A mention links clauses when the LLM review kept it as one concrete thing (an account number, an amount, a
    date too), or, unreviewed, when it is a name (not a value or place) with a letter; and in both cases when it
    stands in at most half of the clauses.
    shortcut: the half is set by hand; measure it on questions about contracts before tuning it."""
    entities = (tree.get("knowledge_graph") or {}).get("entities", [])
    clauses = (tree.get("contract_clauses") or {}).get("clauses") or []
    owner = {source: index for index, clause in enumerate(clauses) for source in clause.get("source_ids", [])}
    # The key contract_data_repository.clause_links groups mentions by.
    key = lambda e: e.get("refers_to_key") or e.get("canonical_key") or " ".join(str(e.get("name", "")).split()).casefold()
    spread = {}
    for entity in entities:
        if entity.get("source_id") in owner:
            spread.setdefault(key(entity), set()).add(owner[entity["source_id"]])
    for entity in entities:
        # A place never links clauses, reviewed or not: "Việt Nam" as nationality and as governing law is not one thing.
        named = entity.get("label") != "tên địa danh" and (entity.get("reviewed") or (
            entity.get("label") not in VALUE_LABELS and any(c.isalpha() for c in str(entity.get("name", "")))
        ))
        everywhere = len(spread.get(key(entity), ())) > len(clauses) / 2
        entity["common_name"] = not named or everywhere
