"""Find contract clauses and parties with the models, without text patterns.

A clause runs from one model-detected clause number to the next one. GLiNER relex
reads clause numbers and party names in any language. GLiNER2 links each party
to Bên A or B from its context; anything but one A and one B stays unresolved.
A stand-in such as "Bên A" later in the text finds its party through the
refers_to the LLM review gives it (entity_review_service).
"""

import collections
import contextlib
import re

SCHEMA = "contract-clauses-v7"
CLAUSE_LABEL = "clause number"
PARTY_LABEL = "contracting party"
# Offered so GLiNER does not report the words "Bên A" themselves as a party.
REFERENCE_LABEL = "party role reference such as Bên A or Party B"
ROLE_OPTIONS = {"Party A (Bên A)": "A", "Party B (Bên B)": "B", "neither party": None}
PARTY_ENTITY_TYPES = {"A": "PARTY_A", "B": "PARTY_B", None: "PARTY"}
# Measured on 7 laws with 767 articles: .6 merged 7 articles into the one before, .4 none, with no extra or mid-line cut.
CLAUSE_CONFIDENCE = 0.4
# A clause number may follow the previous one after one heading the model missed.
MAX_NUMBER_STEP = 2
SUB_NUMBER = re.compile(r"\d\.\d")
CLAUSE_BATCH_SIZE = 8
PARTY_CONFIDENCE = 0.7
ROLE_CONTEXT_BEFORE = 60
ROLE_CONTEXT_AFTER = 40
MIN_CLAUSES = 2
OPENING_CHARS = 1500
PARTY_SEARCH_CHARS = 6000
ROMAN_NUMBER = re.compile(r"\b(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})\b")
ROMAN_VALUES = dict(i=1, v=5, x=10, l=50, c=100)
HAN_NUMBER = re.compile("[一二三四五六七八九十百]+")
HAN_DIGITS = {digit: value for value, digit in enumerate("一二三四五六七八九", 1)}
# Footnotes number their notes 1, 2, 3 too: in a Quảng Ninh apartment contract they were taken for clauses in place of
# Điều 1-3, which Surya laid out as titles. Surya's footnote layout keeps them out of the clause text.
EXCLUDED_LAYOUTS = {"page_header", "page_footer", "footnote"}
PREAMBLE_TITLE = "Thông tin các bên"


def _read_spans(network, texts, labels, threshold):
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


def find_clause_numbers(text, units, network):
    """Read one source block at a time; across a whole document the model takes tax codes for numbers."""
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


def find_parties(text, network):
    """GLiNER names the contracting parties; each name is kept once at its best score."""
    best = {}
    for span in _read_spans(network, [text], [PARTY_LABEL, REFERENCE_LABEL], PARTY_CONFIDENCE)[0]:
        if span["label"] != PARTY_LABEL:
            continue
        key = " ".join(span["text"].casefold().split())
        if key not in best or best[key]["confidence"] < span["score"]:
            best[key] = dict(
                name=span["text"].strip(),
                start=span["start"],
                end=span["end"],
                confidence=float(span["score"]),
            )
    return sorted(best.values(), key=lambda party: party["start"])


def party_index(name, parties):
    """The party a name stands for: the same name as one of them, else None."""
    from .gliner_identity_classifier import identity_name_key

    wanted = identity_name_key(name or "")
    return next(
        (i for i, party in enumerate(parties) if identity_name_key(party["name"]) == wanted), None
    )


def link_roles(text, parties, predictor=None):
    """GLiNER2 reads each party's context and links it to Bên A or B."""
    from .gliner_identity_classifier import run_with_classifier

    if predictor is None:
        from . import gliner_entity_service as entity_service

        entity_service.unload()
    return run_with_classifier(lambda model: assign_roles(text, parties, model), predictor)


def assign_roles(text, parties, predictor):
    """GLiNER2 links each party to Bên A or B; anything but one A and one B stays unresolved."""
    for party in parties:
        context = text[
            max(0, party["start"] - ROLE_CONTEXT_BEFORE) : party["end"] + ROLE_CONTEXT_AFTER
        ]
        party["role"] = ROLE_OPTIONS.get(
            predictor.classify_text(context, {"role": list(ROLE_OPTIONS)}).get("role")
        )
    counts = collections.Counter(party["role"] for party in parties if party["role"])
    if counts != {"A": 1, "B": 1}:
        for party in parties:
            party["role"] = None
    return parties


def infer_contract_clauses(text, units=None, predictor=None, network=None):
    """Runtime side: return raw clause-number and party spans for one document.

    Parties are read from the opening passage together, because one block alone
    lacks the two-party context.
    """
    if not isinstance(text, str):
        raise ValueError("Invalid contract text")
    units = units or [[0, len(text)]]
    if any(
        not isinstance(u, list) or len(u) != 2 or not 0 <= u[0] <= u[1] <= len(text) for u in units
    ):
        raise ValueError("Invalid contract source units")
    from . import gliner_entity_service as entity_service
    from .gliner_identity_classifier import MODEL_ID, REVISION

    owned = network is None
    if owned:
        import torch

        precision = torch.autocast("cuda", dtype=torch.float16)
        network = entity_service.runtime()
    else:
        precision = contextlib.nullcontext()
    with precision:
        starts = find_clause_numbers(text, units, network)
        first = clause_starts(starts, text)
        # Parties are introduced before the first clause; a heading-first
        # contract still gets one passage of opening text to search.
        opening = (
            text[: first[0]["start"]] if first and first[0]["start"] > 0 else text[:OPENING_CHARS]
        )
        opening = opening[:PARTY_SEARCH_CHARS]
        parties = find_parties(opening, network)
    if owned:
        del network
    if parties:
        parties = link_roles(opening, parties, predictor)
    return dict(
        schema=SCHEMA,
        model=entity_service.RELEX_MODEL_ID,
        role_model=MODEL_ID,
        role_revision=REVISION,
        starts=starts,
        parties=parties,
    )


def request_contract_clauses(text, units=None):
    import requests
    from django.conf import settings

    response = requests.post(
        settings.RAG_INFERENCE_URL.rstrip("/") + "/rag/contract_clauses",
        json=dict(text=text, units=units),
        timeout=(5, 600),
    )
    response.raise_for_status()
    result = response.json()
    if result.get("schema") != SCHEMA:
        raise ValueError("Contract clause runtime is outdated or invalid")
    return result


def _number_value(text):
    """The value of Arabic, Roman or Han clause numbers; contracts number clauses in all three."""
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


def numbering_word(text):
    """ "Điều 5" and "tháng 5" carry the same number; the word in front tells a clause from a date."""
    words = text.split()
    return re.sub(r"[\d\W_]", "", words[0]).casefold() if words else ""


def _opens_line(text, span):
    start = _heading_start(text, span)
    return not text[text.rfind("\n", 0, start) + 1 : start].strip()


def clause_starts(spans, text):
    """Keep the best sequence of nearly consecutive numbers; a tax code or amount is too far away.
    "theo Điều 5" inside Điều 4 has the same number as the heading of Điều 5, so a number counts
    for more when it opens a line, is not a sub-number such as 5.1, and repeats the previous word.
    A line opened by a numbering word ("Điều 2", "Article 2", "第二条") outweighs a bare "2." there: an
    amending law quotes the numbered items of the law it changes, and nine quoted "2. … 9." items
    outscored its own six articles."""
    numbered = [
        (value, span)
        for span in spans
        for value in [_number_value(span["text"])]
        if value is not None
    ]
    if not numbered:
        return list(spans)
    words = [
        numbering_word(text[_heading_start(text, span) : span["start"] + len(span["text"])])
        for _, span in numbered
    ]
    opens = [_opens_line(text, span) for _, span in numbered]
    weight = [
        1 + opens[i] + (not SUB_NUMBER.search(span["text"])) + 3 * (opens[i] and bool(words[i]))
        for i, (_, span) in enumerate(numbered)
    ]
    best = [(weight[index], [index]) for index in range(len(numbered))]
    for index, (value, _) in enumerate(numbered):
        for previous in range(index):
            if 0 < value - numbered[previous][0] <= MAX_NUMBER_STEP:
                score = best[previous][0] + weight[index] + (words[previous] == words[index])
                if score > best[index][0]:
                    best[index] = (score, best[previous][1] + [index])
    return [numbered[index][1] for index in max(best, key=lambda row: (row[0], len(row[1])))[1]]


def _heading_start(text, span):
    """A span holding only '1' belongs to the word before it, such as 'Điều 1'."""
    start = span["start"]
    if not span["text"].strip().isdigit():
        return start
    cursor = start
    while cursor > 0 and text[cursor - 1].isspace():
        cursor -= 1
    if cursor == 0 or not text[cursor - 1].isalpha():
        return start
    while cursor > 0 and not text[cursor - 1].isspace():
        cursor -= 1
    return cursor


def _title(text, span, start, end):
    cursor = span["end"]
    while cursor < end and text[cursor] in " .:：。\t-":
        cursor += 1
    stop = cursor
    while stop < end and text[stop] not in ".\n:：。":
        stop += 1
    return " ".join(text[start:stop].split())[:255]


def source_text(tree):
    """Join readable sources in document order and remember where each one sits."""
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


def _source_ids(sources, start, end):
    return [identity for a, b, identity in sources if a < end and start < b]


def clause_segments(text, sources, starts):
    """Cut text at the chosen clause numbers; any text before the first one is the preamble."""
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


def build_clauses(text, sources, result, is_contract=True):
    """Turn raw spans into clause segments and the best-supported party per role. Whether a document is a contract
    comes from where it is stored (a law has a LegalDocument row), so the parties read do not decide the split:
    a scan whose parties are misread still gets its clauses. A law keeps no parties."""
    starts = clause_starts(result.get("starts", []), text)
    if len(starts) < MIN_CLAUSES:
        return dict(status="no_clauses", clauses=[], parties=[])
    parties = result.get("parties", []) if is_contract else []
    return dict(
        status="complete",
        clauses=clause_segments(text, sources, starts),
        parties=[
            dict(role=party.get("role"), name=party["name"], confidence=party["confidence"])
            for party in parties
        ],
    )


def extract_from_text(text, sources=(), requester=None, is_contract=True):
    if not text.strip():
        return dict(status="empty", clauses=[], parties=[])
    units = [[a, b] for a, b, _ in sources] or None
    return build_clauses(
        text, sources, (requester or request_contract_clauses)(text, units), is_contract
    )


def attach_clause_headings(tree, clauses):
    """Each passage is headed by the clause the clause step placed it in, so a body such as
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


# Only names link clauses: a value ("50%", "30 ngày") or a place ("Việt Nam") alone in two clauses is not one thing.
# A name in most clauses ("Hợp Đồng", "Bên Bán") would tie every clause to every other. gliner2.5 also reads dates,
# addresses and numbers: values too. What a value is for is the role the
# LLM review gives it (entity_review_service), shown beside it.
VALUE_LABELS = {"số tiền", "tỉ lệ phần trăm", "thời hạn", "ngày tháng", "địa chỉ", "mã số hoặc liên lạc", "tên địa danh"}


def mark_common_names(tree):
    """A mention links clauses when the LLM review kept it as one concrete thing (an account number, an amount, a
    date too), or, unreviewed, when it is a name (not a value or place) with a letter; and in both cases when it
    stands in at most half of the clauses.
    shortcut: the half is set by hand; measure it on questions about contracts before tuning it."""
    entities = (tree.get("knowledge_graph") or {}).get("entities", [])
    clauses = (tree.get("contract_clauses") or {}).get("clauses") or []
    owner = {source: index for index, clause in enumerate(clauses) for source in clause.get("source_ids", [])}
    # The key contract_data_repository.clause_links groups mentions by.
    key = lambda e: e.get("canonical_key") or " ".join(str(e.get("name", "")).split()).casefold()
    spread = {}
    for entity in entities:
        if entity.get("source_id") in owner:
            spread.setdefault(key(entity), set()).add(owner[entity["source_id"]])
    for entity in entities:
        named = entity.get("reviewed") or (
            entity.get("label") not in VALUE_LABELS and any(c.isalpha() for c in str(entity.get("name", "")))
        )
        everywhere = len(spread.get(key(entity), ())) > len(clauses) / 2
        entity["common_name"] = not named or everywhere


def prepare_contract_clauses(tree, version, requester=None):
    """Store clauses on the tree for Neo4j and in the database. Other entities stay graph-only."""
    from ai.ai_extract.repositories import extraction_repository

    text, sources = source_text(tree)
    # A law has numbered articles but no contracting parties; the LegalDocument row says which one this is.
    result = extract_from_text(
        text, sources, requester, not extraction_repository.is_legal_document(version)
    )
    result.update(schema=SCHEMA, source_fingerprint=tree.get("source_fingerprint", ""))
    pages = {leaf["chunk_id"]: leaf.get("page_number") for leaf in tree.get("leaves", [])}
    for clause in result["clauses"]:
        clause["source_pages"] = sorted({pages[i] for i in clause["source_ids"] if pages.get(i)})
    if result["status"] == "complete":
        # Model inference can outlive a pooled database connection.
        from ai.ai_extract.repositories import layout_repository

        layout_repository.ensure_write_connection()
        extraction_repository.replace_contract_clauses(
            version, result["clauses"], result["parties"], PARTY_ENTITY_TYPES
        )
    tree["contract_clauses"] = result
    if result["status"] == "complete":
        attach_clause_headings(tree, result["clauses"])
    # One name is one node, so a later mention links back to the earlier one; GLiNER2's
    # "different" keeps two things with one name apart. Retrieval gates these links by the question.
    from .gliner_identity_classifier import merge_contract_names

    merge_contract_names(tree)
    return result
