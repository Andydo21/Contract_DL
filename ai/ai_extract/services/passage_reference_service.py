"""Link a contract passage to the passage it mentions.

GLiNER2 reads each passage for phrases mentioning another provision and for law names.
A numbered phrase goes to the clause with that number. Sharing an entity such as "Bên A" or "thanh toán" does not make a reference.
Links are model proposals, published unreviewed with both passages as evidence.
"""

import re

SCHEMA = "gliner2-passage-mentions-v3"
ORIGIN = "gliner2_described_relation"
MENTION_LABEL = "reference to another clause of this contract"
# A law cites "khoản 3 Điều 30": on two laws the contract label alone found 69 of 89 written citations,
# with this second label 83.
LAW_MENTION_LABEL = "cross-reference to an Điều (article), khoản (clause) or điểm (point)"
# This label alone also took fields of law ("pháp luật về hộ tịch", "pháp luật về dân số") and the reranker then tied
# them to a single document of the library. The decoy label lets GLiNER2 tell a field from a named document; its
# example comes from a law outside the evaluated library. (A described "specific legal document" label instead lost
# real names such as "Bộ luật dân sự" and took wills and forms: evidence/flow_check/law_label_probe.json.)
LAW_LABEL = "name of a law, code or legal regulation"
FIELD_LABEL = "a field of law in general rather than one document, such as pháp luật về đất đai"
# Measured on two laws and three contracts: .3 found 31 of 36 written citations against 27 at .5,
# with no wrong link; the extra low-confidence spans fail the number and clause checks below.
MENTION_CONFIDENCE = 0.3
LAW_CONFIDENCE = 0.5
# "Điều 3 Luật Thương mại": a law name attached to the number makes it an outside reference.
LAW_GAP_CHARS = 3
CLAUSE_WORDS = {
    "điều",
    "section",
    "sections",
    "sec",
    "article",
    "articles",
    "art",
    "clause",
    "clauses",
    "paragraph",
    "paragraphs",
    "para",
    "artikel",
    "abschnitt",
    "artículo",
    "cláusula",
    "статья",
    "пункт",
    "раздел",
    "第条",
    "제조",
}
# "Section 5.15 of the China JV Operating Agreement" cites another document.
OTHER_DOCUMENT = re.compile(
    r"\s*(?:of the|của)\s+(?!(?:agreement|hợp đồng)\b(?!\s+số))", re.IGNORECASE
)
# "Điều 3 của Luật này", "khoản 2 Điều 5 Nghị định này", "Article 4 of this Law" name the document they stand in.
THIS_DOCUMENT = re.compile(
    r"\s*,?\s*(?:(?:của|tại|theo)\s+)?(?:[^\W\d_]+\s+){1,2}này\b|\s*,?\s*of this\b", re.IGNORECASE
)


# ========================================================================================
# BƯỚC 1: tìm cụm tham chiếu và tên luật (chạy trên máy GPU)
# ========================================================================================


# Được gọi bởi: infer_mentions
def _spans(model, text, label, threshold):
    """Dùng GLiNER2 tìm các cụm khớp một nhãn trong văn bản."""
    found = model.extract_entities(
        text, [label], threshold=threshold, include_spans=True, include_confidence=True
    )
    return [
        dict(
            text=span["text"],
            start=span["start"],
            end=span["end"],
            confidence=float(span["confidence"]),
        )
        for span in found.get("entities", {}).get(label, [])
    ]


# Được gọi bởi: infer_mentions
def _law_spans(model, text):
    """Tìm tên văn bản pháp luật được nêu trong đoạn.

    Named legal documents only: where a field-of-law span overlaps, the more confident label wins."""
    found = model.extract_entities(
        text,
        [LAW_LABEL, FIELD_LABEL],
        threshold=LAW_CONFIDENCE,
        include_spans=True,
        include_confidence=True,
    ).get("entities", {})
    fields = found.get(FIELD_LABEL, [])
    return [
        dict(
            text=span["text"],
            start=span["start"],
            end=span["end"],
            confidence=float(span["confidence"]),
        )
        for span in found.get(LAW_LABEL, [])
        if not any(
            f["start"] < span["end"]
            and span["start"] < f["end"]
            and f["confidence"] > span["confidence"]
            for f in fields
        )
    ]


# Được gọi bởi: infer_mentions
def outermost(spans):
    """Các cụm chồng nhau thì chỉ giữ cụm dài nhất.

    One span per place: the longest wins, so "Điều 30" inside "khoản 3 Điều 30" adds no second link."""
    kept = []
    for span in sorted(
        spans, key=lambda s: (s["start"], -(s["end"] - s["start"]), -s["confidence"])
    ):
        if any(k["start"] <= span["start"] and span["end"] <= k["end"] for k in kept):
            continue
        kept.append(span)
    return kept


# Được gọi bởi: inference_views.register_contract_rag
def infer_mentions(units, predictor=None):
    """Phần chạy trên máy GPU: tìm cụm tham chiếu và tên luật.

    Runtime side: mention and law spans for each passage."""
    from .gliner_identity_classifier import run_with_classifier

    if not isinstance(units, list) or any(
        not isinstance(u, dict)
        or not isinstance(u.get("id"), str)
        or not isinstance(u.get("text"), str)
        for u in units
    ):
        raise ValueError("Invalid passage units")

    def read(model):
        return [
            dict(
                id=unit["id"],
                mentions=outermost(
                    _spans(model, unit["text"], MENTION_LABEL, MENTION_CONFIDENCE)
                    + _spans(model, unit["text"], LAW_MENTION_LABEL, MENTION_CONFIDENCE)
                ),
                laws=_law_spans(model, unit["text"]),
            )
            for unit in units
        ]

    return dict(schema=SCHEMA, units=run_with_classifier(read, predictor) if units else [])


# ========================================================================================
# GỌI MÁY GPU từ web
# ========================================================================================


# Được gọi bởi: link_references
def request_mentions(units):
    """Nhờ máy GPU tìm các cụm tham chiếu điều luật."""
    import requests
    from django.conf import settings

    response = requests.post(
        settings.RAG_INFERENCE_URL.rstrip("/") + "/rag/passage_mentions",
        json=dict(units=units),
        timeout=(5, 600),
    )
    response.raise_for_status()
    result = response.json()
    if result.get("schema") != SCHEMA:
        raise ValueError("Passage mention runtime is outdated or invalid")
    return result["units"]


# Được gọi bởi: match_documents, gliner_identity_classifier.find_similar_names
def request_rerank(pairs):
    """Nhờ máy GPU chấm điểm liên quan của các cặp văn bản."""
    import requests
    from django.conf import settings

    scores = []
    for offset in range(0, len(pairs), 120):
        response = requests.post(
            settings.RAG_INFERENCE_URL.rstrip("/") + "/rag/rerank",
            json=dict(pairs=pairs[offset : offset + 120]),
            timeout=(5, 120),
        )
        response.raise_for_status()
        scores.extend(response.json()["scores"])
    return scores


# ========================================================================================
# BƯỚC 2: đọc số điều, số khoản trong cụm tham chiếu
# ========================================================================================


SELF_WORDS = {"này", "this"}
SELF = object()
# "Điều 17 và Điều 18 của Luật Hộ tịch": the law may follow the number by a few words.
OUTSIDE_LAW_GAP = 12


# Được gọi bởi: cited_numbers, link_references
def _article_part(mention):
    """Phần chỉ điều trong cụm: "khoản 2 Điều 68" là điều 68, không phải 2.

    "khoản 2 Điều 68" cites article 68, not 2: the number that counts follows a clause word.
    Returns SELF for "khoản 2 Điều này", and None when no clause word is followed by a number,
    as in "4.1" or "điều khoản giao hàng"."""
    from .contract_clause_service import _number_value

    words = mention.split()
    for index, word in enumerate(words[:-1]):
        if word.strip('.,;:()[]"“”').casefold() in CLAUSE_WORDS:
            if words[index + 1].strip('.,;:()[]"“”').casefold() in SELF_WORDS:
                return SELF
            part = " ".join(words[index : index + 2])
            if _number_value(part) is not None:
                return part
    return None


LIST_JOINERS = {"và", "and", "hoặc", "or", ","}
PARAGRAPH_WORDS = {"khoản", "paragraph", "paragraphs", "para"}


# Được gọi bởi: cited_numbers
def _numbers_after(words, index):
    """Các số đi sau một từ: "Điều 26, 27 và 28" là ba số.

    The numbers a clause word governs: "Điều 26, 27 và 28" governs three."""
    found = []
    for word in words[index + 1 :]:
        bare = word.strip('.,;:()[]"“”')
        if not bare or bare.casefold() in LIST_JOINERS:
            continue
        if not bare.isdigit():
            break  # "Điều 43 của Luật này": the list ends at the first word that is not a number
        found.append(int(bare))
    return found


# Được gọi bởi: link_references
def cited_numbers(mention):
    """Đọc ra số điều và số khoản của một tham chiếu.

    Articles a mention cites and the paragraphs it names inside the first of them.
    "khoản 2 Điều 68" -> ([68], [2]); "các Điều 26, 27 và 28" -> ([26, 27, 28], []); "Điều này" -> SELF."""
    if _article_part(mention) is SELF:
        return SELF
    words = mention.split()
    articles, paragraphs = [], []
    for index, word in enumerate(words):
        key = word.strip('.,;:()[]"“”').casefold()
        if key in CLAUSE_WORDS and key not in PARAGRAPH_WORDS and not articles:
            articles = _numbers_after(words, index)
        elif key in PARAGRAPH_WORDS and not paragraphs:
            paragraphs = _numbers_after(words, index)
    return articles, paragraphs


CITED_NUMBERS = re.compile(
    r"\s*(?:(?:các|the)\s+)?(?:(?:điểm|point|points|khoản|paragraph|paragraphs|para|điều|article|articles|"
    r"art|clause|clauses|section|sections|sec|mục|chương)\s+[\w.]+(?:\s*(?:,|và|and|hoặc|or)\s*[\w.]+)*\s*)+",
    re.IGNORECASE,
)


# Được gọi bởi: link_references
def numbers_end(mention):
    """Chỗ kết thúc phần số của tham chiếu.

    Where the cited numbers of a span end: "Khoản 1 Điều 16" in "Khoản 1 Điều 16 của Luật Hộ tịch"."""
    match = CITED_NUMBERS.match(mention)
    return (
        len(mention.rstrip())
        if not match or not match.group().strip()
        else len(match.group().rstrip())
    )


# ========================================================================================
# BƯỚC 3: tham chiếu nói về chính tài liệu này hay văn bản khác
# ========================================================================================


# Được gọi bởi: link_references
def _cites_clause(mention, title, passage):
    """Cụm này có thật sự nhắc tới điều khác không, hay chỉ là số đầu đoạn.

    A passage's opening number and a bare "4.1" number that text rather than cite another clause.
    A title may be a bare "5. Term" or "ARTICLE V" while the text cites "Section 5"."""
    from .contract_clause_service import numbering_word

    word = numbering_word(mention)
    if not word or passage.lstrip().startswith(mention):
        return False
    return word == numbering_word(title) or word in CLAUSE_WORDS


# Được gọi bởi: link_references
def _is_outside(mention, laws):
    """Tham chiếu này có gắn với tên một văn bản khác không.

    The law label also fires on the mention itself ("Điều 5"), so an identical span proves
    nothing unless it starts with the number, as in "3 Luật Thương mại 2005"."""
    for law in laws:
        if (law["start"], law["end"]) == (mention["start"], mention["end"]):
            if mention["text"].strip()[:1].isdigit() and any(c.isalpha() for c in mention["text"]):
                return True
        elif (
            law["end"] > mention["end"]
            and law["start"] < mention["end"] + LAW_GAP_CHARS
            and mention["start"] < law["end"]
        ):
            return True
    return False


# Được gọi bởi: link_references
def _law_inside(mention, after, text):
    """Tên luật nằm ngay trong cụm tham chiếu.

    The law a span names after its numbers, without the joining word: "Luật Hộ tịch"."""
    rest = text[after : mention["end"]]
    name = re.sub(r"^\s*(?:của|tại|theo|of the|of)\s+", "", rest, flags=re.IGNORECASE).strip(" ,;.")
    if not name or not any(c.isalpha() for c in name):
        return None
    start = mention["end"] - len(rest) + rest.find(name)
    return dict(text=name, start=start, end=start + len(name))


# Được gọi bởi: link_references
def _law_after(mention, laws):
    """Tên luật đứng sau số điều.

    The law a cited number belongs to: "Điều 3 Luật Thương mại", "Điều 17 của Luật Hộ tịch"."""
    following = [
        law
        for law in laws
        if law["end"] > mention["end"]
        and mention["start"] <= law["start"] <= mention["end"] + OUTSIDE_LAW_GAP
    ]
    return min(following, key=lambda law: law["start"], default=None)


# Được gọi bởi: link_references
def _names_this_document(law, text):
    """"Luật này" là nói về chính văn bản đang đọc.

    "Luật này", "Bộ luật này", "this Law" name the document the passage stands in."""
    return law["text"].split()[-1:] in (["này"], ["this"]) or bool(
        re.match(r"\s*này\b", text[law["end"] :])
    )


# ========================================================================================
# BƯỚC 4: nối tham chiếu tới điều khoản trong cùng tài liệu
# ========================================================================================


# Được gọi bởi: _clause_index
def _plain(text):
    """Gộp khoảng trắng thừa."""
    return " ".join(text.split())


# Được gọi bởi: link_references
def _clause_index(clauses, leaves):
    """Bảng tra: đoạn nào thuộc điều nào, điều số mấy.

    (owners, body, numbered, units): the clauses each passage belongs to, their body passages and numbers."""
    from .contract_clause_service import _number_value

    titles = {_plain(clause["title"]).rstrip(".") for clause in clauses}
    owners, body = {}, []
    for index, clause in enumerate(clauses):
        rows = []
        for leaf_id in clause["source_ids"]:
            if leaf_id in leaves:
                owners.setdefault(leaf_id, set()).add(index)
                if _plain(leaves[leaf_id]["text"]).rstrip(".") not in titles:
                    rows.append(leaf_id)
        body.append(rows)
    numbered = {_number_value(clause["title"]): index for index, clause in enumerate(clauses)}
    numbered.pop(None, None)
    units = [
        dict(id=leaf_id, text=leaves[leaf_id]["text"])
        for leaf_id in dict.fromkeys(i for rows in body for i in rows)
    ]
    return owners, body, numbered, units


# Được gọi bởi: link_references, target_leaves
def paragraph_leaf(leaf_ids, leaves, number):
    """Tìm đoạn mở đầu bằng số khoản được nhắc tới.

    The passage of an article that opens with the cited paragraph number, as "2." for "khoản 2"."""
    for leaf_id in leaf_ids:
        opening = re.match(r"\s*(\d+)\s*[.)]", leaves[leaf_id]["text"])
        if opening and int(opening.group(1)) == number:
            return leaf_id
    return None


# Được gọi bởi: link_references
def _link(leaves, source, mention, target, kind):
    """Tạo liên kết từ đoạn có tham chiếu tới đoạn đích."""
    return dict(
        from_id=source,
        to_id=target,
        kind="references",
        reference_type=kind,
        from_quote=leaves[source]["text"],
        to_quote=leaves[target]["text"],
        from_char_start=mention["start"],
        from_char_end=mention["end"],
        mention=mention["text"],
        matched_title=None,
        relation_confidence=None,
        rerank_logit=None,
        endpoint_confidences=dict(head=mention["confidence"]),
        score_semantics="mention_span_only",
        origin=ORIGIN,
        review_status="unreviewed",
    )


# Được gọi bởi: link_references
def _citation(source, mention, law, articles, paragraphs):
    """Ghi lại một trích dẫn văn bản khác: tên luật, số điều, số khoản."""
    # Kept for linking to other documents: a citation names its target by law and number, never by a
    # passage of that document, so it survives when either document is extracted again.
    return dict(
        source_id=source,
        start=mention["start"],
        end=mention["end"],
        mention=mention["text"],
        confidence=mention["confidence"],
        law=law["text"] if law else None,
        law_start=law["start"] if law else None,
        law_end=law["end"] if law else None,
        articles=list(articles),
        paragraphs=list(paragraphs) if len(articles) <= 1 else [],
    )


# Được gọi bởi: attach_document_references
def link_references(tree, requester=None):
    """Nối từng tham chiếu tới đoạn đích và ghi lý do những cái không nối được.

    Return validated passage links and what happened to the mentions that were not linked."""
    from .contract_clause_service import _number_value

    contract = tree.get("contract_clauses") or {}
    if contract.get("status") != "complete":
        return [], dict(status="not_applicable", accepted_reference_relations=0)
    leaves = {leaf["chunk_id"]: leaf for leaf in tree.get("leaves", [])}
    clauses = contract["clauses"]
    owners, body, numbered, units = _clause_index(clauses, leaves)
    links, outside, citations = {}, [], []
    for row in (requester or request_mentions)(units):
        source = row["id"]
        text = leaves[source]["text"]
        spans = [(m["start"], m["end"]) for m in row["mentions"]]
        attached = [_law_after(m, row["laws"]) for m in row["mentions"]]
        for law in row["laws"]:
            # A law named without an article ("theo quy định của Bộ luật Dân sự") cites the whole document.
            if (
                law in attached
                or any(a < law["end"] and law["start"] < b for a, b in spans)
                or _names_this_document(law, text)
            ):
                continue
            if any(c.isalpha() for c in law["text"]) and not _article_part(law["text"]):
                citations.append(_citation(source, dict(law, text=law["text"]), law, [], []))
        for mention in row["mentions"]:
            numbers = cited_numbers(mention["text"])
            if numbers is SELF:
                continue  # "khoản 2 Điều này" points inside its own article
            articles, paragraphs = numbers
            part = _article_part(mention["text"])
            cited = part or mention["text"]
            first = _number_value(cited)
            values = articles or ([first] if first is not None else [])
            # The span may run on past its numbers: "Khoản 1 Điều 16 của Luật Hộ tịch". What follows the numbers,
            # inside the span or after it, tells this document ("của Luật này") from another one.
            after = mention["start"] + numbers_end(mention["text"])
            here = THIS_DOCUMENT.match(text, after)
            if not here and (
                _is_outside(mention, row["laws"]) or OTHER_DOCUMENT.match(text, after)
            ):
                outside.append(mention["text"])
                citations.append(
                    _citation(
                        source,
                        mention,
                        _law_after(mention, row["laws"]) or _law_inside(mention, after, text),
                        values,
                        paragraphs,
                    )
                )
                continue
            if not values:
                continue
            for value in values:
                if value not in numbered:
                    outside.append(mention["text"])
                    continue
                index = numbered[value]
                if index in owners[source] or not _cites_clause(
                    cited, clauses[index]["title"], leaves[source]["text"]
                ):
                    continue
                clause = clauses[index]
                article = next(iter(body[index]), None) or next(
                    (i for i in clause["source_ids"] if i in leaves), None
                )
                # "khoản 2 Điều 68" lands on paragraph 2 of article 68; with several articles the paragraphs are unclear.
                named = [
                    paragraph_leaf([i for i in clause["source_ids"] if i in leaves], leaves, p)
                    for p in (paragraphs if len(values) == 1 else [])
                ]
                for target in [t for t in named if t] or [article]:
                    if target:
                        if (source, target) not in links:
                            links[(source, target)] = _link(leaves, source, mention, target, "references_clause_number")
    return list(links.values()), dict(
        status="complete",
        schema=SCHEMA,
        provider="gliner2+bge-reranker",
        accepted_reference_relations=len(links),
        passages=len(units),
        outside_mentions=list(dict.fromkeys(outside)),
        outside_citations=citations,
    )


# Được gọi bởi: extraction_service.ClauseExtractService.extract_version,
#   layout_service._stage_document_references
def attach_document_references(tree, requester=None, legal=True):
    """Thay các tham chiếu cũ bằng tham chiếu mới trong cây.

    Replace earlier references; a failure here must not undo extraction or change entity status.
    A contract's references are linked by label in layout_references (as in MultiModelAndExtract): a number is linked
    only to the passage labelled with that same kind and number, so "Paragraph 3(c)" no longer lands on Section 3."""
    from django.conf import settings

    knowledge = tree.get("knowledge_graph") or {}
    kept = [row for row in knowledge.get("source_relations", []) if row.get("origin") != ORIGIN]
    if not legal:
        document = dict(status="not_applicable", reason="contract_references_linked_by_label", accepted_reference_relations=0)
    elif requester is None and not getattr(settings, "A3_DOCUMENT_REFERENCES_ENABLED", True):
        document = dict(status="disabled", accepted_reference_relations=0)
    else:
        try:
            links, document = link_references(tree, requester)
            kept += links
        except Exception as error:
            document = dict(
                status="unavailable",
                error_type=type(error).__name__,
                accepted_reference_relations=0,
            )
    tree["knowledge_graph"] = dict(knowledge, source_relations=kept, document_relations=document)
    return document


# ========================================================================================
# LUỒNG RIÊNG: nối trích dẫn giữa các văn bản trong kho
# tìm văn bản ứng với tên luật -> tìm đúng điều -> tạo cạnh hai chiều -> xác nhận tên chung
# ========================================================================================


# Measured on 591 citations of 9 KB laws against their titles: the laws themselves scored 1.66 to 5.24 and led the
# next title by 2 or more ("Bộ luật Dân sự" 1.66 vs -0.52); "pháp luật", "Chính phủ", "Tòa án" and laws outside the
# library all scored below 0; "Bộ luật tố tụng dân sự" reached the amending law only 0.64 ahead of the Civil Code.
LAW_MATCH_LOGIT = 1.5
LAW_MATCH_MARGIN = 1.5
DOCUMENT_NUMBER = re.compile(r"\b\d{1,4}/\d{4}/[A-ZĐ0-9-]+\b", re.IGNORECASE)


# Được gọi bởi: link_documents
def library(run):
    """Các văn bản luật khác trong kho có thể nối tới.

    The latest completed run of every other legal text of the same company, with a published graph. Contracts take
    no part in links between documents: a contract is read on its own, and its risk analysis finds the law itself."""
    from ai.ai_extract.repositories import layout_repository

    others = layout_repository.latest_company_runs(
        run.version.contract.company_id, run.version.contract_id
    )
    others = [
        other
        for other in others
        if (other.structure or {}).get("graph_index", {}).get("status") == "ready"
    ]
    legal = layout_repository.legal_contract_ids(other.version.contract_id for other in others)
    return [other for other in others if other.version.contract_id in legal]


# Được gọi bởi: _outgoing_edges, _incoming_edges
def citations(run):
    """Các trích dẫn tới văn bản khác có nêu tên luật."""
    document = ((run.structure or {}).get("knowledge_graph") or {}).get("document_relations") or {}
    return [c for c in document.get("outside_citations", []) if c.get("law")]


# Được gọi bởi: match_documents, _outgoing_edges, _incoming_edges
def year(title):
    """Năm trong số hiệu văn bản, ví dụ 45/2019/QH14 là 2019."""
    numbers = DOCUMENT_NUMBER.findall(title or "")
    return int(numbers[0].split("/")[1]) if numbers else None


# Được gọi bởi: match_documents
def _versions_of_one_law(documents):
    """Các văn bản này có phải là những phiên bản của cùng một luật không.

    Titles equal once their document numbers are removed: "Luật Hộ tịch số 60/2014/QH13", "... số 03/2026/QH16"."""
    names = {
        " ".join(DOCUMENT_NUMBER.sub("", d.version.contract.title).replace(" số ", " ").split())
        .casefold()
        .removesuffix(" số")
        for d in documents
    }
    return len(names) == 1


# Được gọi bởi: _outgoing_edges, _incoming_edges
def match_documents(laws, documents, reranker=None, citing_year=None, citing=None):
    """Tìm văn bản trong kho ứng với tên luật được nhắc, chọn đúng năm.

    {law text: document} for each cited law the reranker places on one title clearly.
    Versions of one law ("Luật Hộ tịch" 60/2014 and 03/2026) score alike; then the version the citing document
    could cite, the latest issued no later than it, is taken; without a year to compare the citation stays open."""
    laws = list(dict.fromkeys(laws))
    # A law naming its own field cites itself, not another version of itself: the 2014 civil status law writes
    # "pháp luật về hộ tịch", and with the law itself out of the candidates the 2026 version won the phrase.
    # A later, different law stays a candidate: a citation of a replaced law applies to the law replacing it.
    if citing is not None:
        documents = [d for d in documents if not _versions_of_one_law([citing, d])]
    if not laws or not documents:
        return {}
    titles = [d.version.contract.title for d in documents]
    scores = (reranker or request_rerank)([[law, title] for law in laws for title in titles])
    matched = {}
    for index, law in enumerate(laws):
        ranked = sorted(
            zip(scores[index * len(titles) : (index + 1) * len(titles)], range(len(titles))),
            reverse=True,
        )
        best, position = ranked[0]
        second = ranked[1][0] if len(ranked) > 1 else float("-inf")
        written = {n.upper() for n in DOCUMENT_NUMBER.findall(law)}
        title_numbers = {n.upper() for n in DOCUMENT_NUMBER.findall(titles[position])}
        if written and title_numbers and not written & title_numbers:
            continue  # "Luật Hộ tịch 60/2014" never lands on the 2026 law
        if best < LAW_MATCH_LOGIT:
            continue
        if best - second >= LAW_MATCH_MARGIN:
            matched[law] = documents[position]
            continue
        contenders = [
            documents[i]
            for score, i in ranked
            if best - score < LAW_MATCH_MARGIN and score >= LAW_MATCH_LOGIT
        ]
        if citing_year is not None and len(contenders) > 1 and _versions_of_one_law(contenders):
            earlier = [
                d
                for d in contenders
                if year(d.version.contract.title) and year(d.version.contract.title) <= citing_year
            ]
            if earlier:
                matched[law] = max(earlier, key=lambda d: year(d.version.contract.title))
    return matched


# Được gọi bởi: links_between
def target_leaves(citation, tree):
    """Đoạn đích trong văn bản được trích dẫn.

    Passages of the cited document a citation lands on; empty when it names the whole document."""
    from .contract_clause_service import _number_value

    clauses = tree.get("contract_clauses") or {}
    if not citation["articles"] or clauses.get("status") != "complete":
        return []
    leaves = {leaf["chunk_id"]: leaf for leaf in tree.get("leaves", [])}
    numbered = {_number_value(c["title"]): c for c in clauses["clauses"]}
    found = []
    for article in citation["articles"]:
        clause = numbered.get(article)
        if not clause:
            continue
        ids = [i for i in clause["source_ids"] if i in leaves]
        named = [paragraph_leaf(ids, leaves, p) for p in citation.get("paragraphs", [])]
        found.extend([n for n in named if n] or ids[1:2] or ids[:1])
    return list(dict.fromkeys(found))


# Được gọi bởi: _outgoing_edges, _incoming_edges
def links_between(source_run, cited, target_run):
    """Tạo cạnh từ tài liệu này tới một văn bản được trích dẫn.

    Edges from source_run's citations that name target_run."""
    from .document_graph_service import graph_scope

    source_key = graph_scope(source_run, source_run.structure)["key"]
    target_key = graph_scope(target_run, target_run.structure)["key"]
    edges = []
    for citation in cited:
        targets = target_leaves(citation, target_run.structure)
        for target in targets or [None]:
            edges.append(
                dict(
                    from_key=f"{source_key}:leaf:{citation['source_id']}",
                    to_key=f"{target_key}:leaf:{target}" if target else f"{target_key}:node:root",
                    from_run=source_run.pk,
                    to_run=target_run.pk,
                    mention=citation["mention"],
                    law=citation["law"],
                    source_leaf_id=citation["source_id"],
                    articles=citation["articles"],
                    paragraphs=citation.get("paragraphs", []),
                    target_source_leaf_id=target or "",
                    reference_type="references_other_document"
                    if target
                    else "references_whole_document",
                )
            )
    return edges


# Được gọi bởi: link_documents
def _outgoing_edges(run, candidates, deferred, reranker):
    """Cạnh cho những gì tài liệu này trích dẫn.

    (edges, unresolved laws): the passage links for what this document cites."""
    edges, unresolved = [], []
    # Outgoing: what this document cites.
    own = citations(run)
    matched = match_documents(
        [c["law"] for c in own], candidates, reranker, year(run.version.contract.title), run
    )
    by_document = {}
    for citation in own:
        target = matched.get(citation["law"])
        if target is None:
            unresolved.append(citation["law"])
        elif target.version.contract_id not in deferred:
            by_document.setdefault(target.pk, (target, []))[1].append(citation)
    for target, cited in by_document.values():
        edges.extend(links_between(run, cited, target))
    return edges, unresolved


# Được gọi bởi: link_documents
def _incoming_edges(run, others, candidates, reranker):
    """Cạnh cho những gì tài liệu khác trích dẫn tới tài liệu này.

    The passage links for what the other documents cite of this one."""
    edges = []
    # Incoming: what the other documents cite of this one.
    for other in others:
        theirs = citations(other)
        if not theirs:
            continue
        found = match_documents(
            [c["law"] for c in theirs],
            [run, *[o for o in candidates if o.pk != other.pk]],
            reranker,
            year(other.version.contract.title),
            other,
        )
        cited = [c for c in theirs if found.get(c["law"]) is run]
        if cited:
            edges.extend(links_between(other, cited, run))
    return edges


# Same-name entities across documents, confirmed by GLiNER2 reading both contexts; bounded per extraction.
ENTITY_PAIR_LIMIT = 400


# Được gọi bởi: confirm_shared_entities
def entity_sides(run):
    """Lần nhắc đầu tiên của mỗi tên, kèm đoạn xung quanh.

    First mention of each entity name in a document, with its source context, as identity pairs need it."""
    from .gliner_identity_classifier import identity_name_key

    sides = {}
    for mention in ((run.structure or {}).get("identity_resolution") or {}).get(
        "source_mentions", []
    ):
        key = identity_name_key(mention["name"])
        if key not in sides and mention.get("context") and mention.get("scope"):
            sides[key] = dict(
                name=mention["name"], context=mention["context"], scope=dict(mention["scope"])
            )
    return sides


# Được gọi bởi: link_documents
def confirm_shared_entities(run, others, requester=None):
    """Xác nhận tên trùng nhau ở hai văn bản có cùng một đối tượng không.

    Entity names this document shares with each other one that GLiNER2 calls the same thing in both.
    Both passages carry one spelling, so the model compares the contexts, not the letters."""
    import hashlib
    import json
    from .gliner_identity_classifier import IDENTITY_BATCH, renamed, request_identity_pairs

    requester = requester or request_identity_pairs
    mine = entity_sides(run)
    pairs, owners = [], {}
    for other in others:
        theirs = entity_sides(other)
        for key in sorted(set(mine) & set(theirs)):
            left, right = mine[key], theirs[key]
            if right["name"] != left["name"]:
                right = renamed(right, left["name"])
            identity = hashlib.sha256(
                json.dumps([run.pk, other.pk, key], ensure_ascii=False).encode()
            ).hexdigest()
            pairs.append(dict(id=identity, entity_type="ENTITY", left=left, right=right))
            owners[identity] = (other.pk, key)
    pairs = pairs[:ENTITY_PAIR_LIMIT]
    links = []
    for offset in range(0, len(pairs), IDENTITY_BATCH):
        for decision in requester(pairs[offset : offset + IDENTITY_BATCH]).get("decisions", []):
            if decision.get("status") == "same" and decision["id"] in owners:
                other_pk, key = owners[decision["id"]]
                links.append(dict(name_key=key, runs=sorted([run.pk, other_pk])))
    return links, len(pairs)


# Được gọi bởi: layout_service.link_other_documents
def link_documents(run, reranker=None, writer=None, identity=None, deferred_contract_ids=()):
    """Dựng lại mọi cạnh trích dẫn giữa tài liệu này và cả kho, hai chiều.

    Rebuild every citation edge between run and the rest of the library, in both directions, and the
    same-name entities GLiNER2 confirms between them.

    deferred_contract_ids: documents of the same bulk rerun that are still waiting for their turn. Each of them links
    to this one in both directions when it runs, so linking them now would be undone; they are left out of the edges
    and entity pairs, though still counted when deciding which document a citation names, so a law cited by name
    cannot fall to another version of it only because that version waits."""
    from ai.ai_extract.repositories import document_graph_repository as repository
    from ai.ai_extract.repositories import layout_repository
    from .document_graph_service import graph_scope

    if not layout_repository.is_legal_contract(run.version.contract_id):
        # A contract links to no other document; edges left from before this rule are cleared.
        result = (writer or repository.replace_cross_document_links)(
            graph_scope(run, run.structure)["key"], []
        )
        summary = dict(
            status="not_applicable",
            reason="contract",
            outgoing=0,
            incoming=0,
            documents=0,
            written=result,
        )
        run.structure["cross_document_links"] = dict(summary, links=[], entity_links=[])
        return summary
    candidates = library(run)
    deferred = set(deferred_contract_ids)
    others = [o for o in candidates if o.version.contract_id not in deferred]
    edges, unresolved = _outgoing_edges(run, candidates, deferred, reranker)
    edges.extend(_incoming_edges(run, others, candidates, reranker))
    # A passage naming one law twice ("Bộ luật dân sự ... Bộ luật dân sự") is one link.
    edges = list({(e["from_key"], e["to_key"]): e for e in edges}.values())
    key = graph_scope(run, run.structure)["key"]
    result = (writer or repository.replace_cross_document_links)(key, edges)
    summary = dict(
        status="complete",
        outgoing=sum(e["from_run"] == run.pk for e in edges),
        incoming=sum(e["to_run"] == run.pk for e in edges),
        unresolved_laws=sorted(set(unresolved))[:50],
        documents=len(others),
        deferred_documents=len(candidates) - len(others),
        written=result,
    )
    entity_links, asked = confirm_shared_entities(run, others, identity) if others else ([], 0)
    summary.update(entity_pairs_read=asked, entity_links=len(entity_links))
    run.structure["cross_document_links"] = dict(summary, links=edges, entity_links=entity_links)
    return summary
