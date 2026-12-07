"""Source-region NER; historical relation helpers stay outside the ingestion path."""

import gc
import hashlib
import json
import math
import os
import re
import time
from pathlib import Path
from ai.ai_extract import STRUCTURE_REVIEW_SCHEMA

from .gliner_identity_classifier import MODEL_ID as GLINER2_MODEL_ID  # noqa: E402

# Each task takes the model that measured best on the same text and labels (evidence/legal_entities/README.md):
# GLiNER relex finds clause numbers and party names (contract_clause_service); GLiNER2 reads the long, described labels
# of legal entities (363 mentions and 19 names shared across 9 laws, against 157 and 3 for relex).
RELEX_MODEL_ID = "knowledgator/gliner-relex-multi-v1.0"
MODEL_ID = GLINER2_MODEL_ID
ENTITY_SCHEMA = "gliner-source-entities-only-v18-legal-bodies-and-terms"
ENTITY_SOURCE_BATCH_SIZE = 64  # GPU windows stay bounded independently inside infer_entities.
# Only legal documents extract entities (layout_service.analyze_document), so their search cues name what links one law
# to another: a named state body and a legal term. Person names, businesses and technical names linked laws only through
# words such as họ, tên, tổ chức (before.json in evidence/legal_entities: 168 links of 9 laws).
# These are decoder search cues, not output classes. Their model labels are
# discarded in validate_mentions; neither merging nor graph storage uses them.
# Short Vietnamese labels, measured on the arbitration law and decree 123 against the English set they replace:
# common nouns and roles (cha, mẹ, cá nhân, nguyên đơn, cơ quan, tổ chức) fell from 78 to 13, page/date junk from
# 9 to 8, and Bộ Tư pháp 12/12, Chính phủ 13/16, Quốc hội 3/5 were kept. Kinds of body the law sets up
# (Trung tâm trọng tài, Viện kiểm sát) now count as roles and are mostly left out, as chosen. Longer labels with
# more examples, English ones, and a separate law-name label (which added "luật", "nghị định") all did worse.
# The last four are decoys: spans they take are dropped, as they are not in ENTITY_LABELS.
ENTITY_DETECTION_LABELS = [
    "tên riêng của một cơ quan nhà nước cụ thể như Quốc hội, Chính phủ, Bộ Tư pháp, Ủy ban nhân dân cấp xã",
    "thuật ngữ pháp lý được văn bản giải thích nghĩa",
    "từ chung chung, không chỉ một đối tượng cụ thể",
    "vai trò hoặc loại người, loại cơ quan nói chung như cha, mẹ, vợ, chồng, con, cá nhân, công dân, nguyên đơn, bị đơn",
    "họ, tên, giới tính hoặc đặc điểm của một người",
    "số điều, khoản, điểm hoặc ngày tháng",
]
CONTRACT_ENTITY_SCHEMA = "gliner-source-entities-only-contract-v30-review-by-llm"  # v30: context and party facts come from the LLM review
# Contracts are read by gliner2.5-multi-v1 (boundary model, any span length) with these short labels and no decoys.
# On the VMoot contract 2.5 returned whole phrases
# GLiNER2 could not (HỢP ĐỒNG MUA BÁN PHẦN VỐN GÓP, Thành phố Hồ Chí Minh, Thư chào mời đầu tư) and every percentage
# (10%, 8%/năm, 90%), but none of its four dates (16/4/2022, 07/9/2010, ...), even under a label of their own, which
# GLiNER2 reads. Decoys made 2.5 worse (90% and Phụ lục 3 lost); examples are not from the test contracts, as 2.5
# copies them.
GLINER25_MODEL_PATH = "runtime/models/gliner2.5-multi-v1"
# The examples are proper names only: with "công ty, ngân hàng", "phường", "đường" in them 2.5 returned those bare
# words. Read over 32 blocks in 1024-word chunks
# (CONTRACT_BLOCKS_PER_READ): on the Quảng Ninh template 95 -> 65 names, Công ty, Ngân hàng, Nhà nước, pháp luật,
# phường, Địa chỉ, thỏa thuận gone and HỢP ĐỒNG MUA BÁN CĂN HỘ, Hợp đồng liên danh số 01/2022/HĐLD/TC-PTN6HN found;
# on VMoot Hợp đồng, năm gone and Hợp đồng thuê địa điểm đầu tư, 8%/năm found. Bare quận, tỉnh, thị xã of the blank
# template's fields and references read as documents (điều 4.4) remained.
# Specific label names then cut the common nouns: about 28 -> 15 junk names on Quảng Ninh (65 -> 51) and 20 -> 7 on
# VMoot (79 -> 55); quận, tỉnh, thị xã, căn hộ, giấy chứng nhận, năm, Công ty, Bên Bán, bảo hiểm cháy nổ, cổ phần gone.
# Lost on VMoot: FareGo alone (only "Ngân hàng FareGo"), 10%, 100%, Phường K/M, Quận N, Hợp đồng thuê địa điểm đầu tư.
# A separate district label returned nothing and a "số nhà" address label only digits, so places are one label.
CONTRACT_GLINER25_LABELS = {
    "tên công ty": "tên riêng của một doanh nghiệp, kể cả tên nước ngoài viết liền, ví dụ Công ty TNHH Minh Phát, Tập đoàn Vingroup, Grab, Samsung Electronics",
    "tên ngân hàng": "tên riêng của một ngân hàng, ví dụ Ngân hàng TMCP Á Châu, Vietcombank, HSBC",
    "tên cơ quan hoặc tổ chức": "tên riêng của một cơ quan nhà nước hay tổ chức cụ thể, ví dụ Bộ Tài chính, Sở Tài nguyên và Môi trường tỉnh Bình Dương, Trung tâm Trọng tài Thương mại Hà Nội",
    "họ tên người": "họ và tên của một người, ví dụ Nguyễn Văn An, Trần Thị Bình",
    "số tiền": "khoản tiền có con số và đơn vị tiền, ví dụ 250.000.000 đồng, 20,000 EUR",
    "tỉ lệ phần trăm": "tỉ lệ có con số, ví dụ 15%, 6%/năm, 0,05%/ngày, mười phần trăm",
    "thời hạn": "khoảng thời gian có con số, ví dụ 45 ngày, 7 ngày làm việc, ba (03) tháng, 5 năm",
    "tên hợp đồng": "tên đầy đủ của một hợp đồng cụ thể, ví dụ Hợp đồng thuê nhà ở, Hợp đồng mua bán hàng hóa, Hợp đồng chuyển nhượng quyền sử dụng đất số 05/2020",
    "tên địa danh": "tên riêng của một nước, tỉnh, thành phố, quận hay phường, ví dụ Nhật Bản, Đà Nẵng, Hải Châu, Bến Nghé, Texas",
    # Laws apart from papers, so a law and a paper are never one name. Both contracts: every law and decree found; added junk pháp luật
    # đất đai/nhà ở/xây dựng, Thuế giá trị gia tăng, Hợp Chủng Quốc Hoa Kỳ, and quận, tỉnh, thị xã as places.
    "tên luật hoặc nghị định": "tên riêng của một luật, bộ luật, nghị định hay thông tư cụ thể, ví dụ Luật Đất đai, Bộ luật Dân sự, Nghị định số 15/2021/NĐ-CP, Thông tư số 10/2020/TT-BXD",
    "tên giấy tờ": "tên cụ thể của một quyết định, thông báo, biên bản, chứng thư bảo lãnh, phụ lục hay giấy chứng nhận, ví dụ Quyết định số 120/QĐ-UBND, Chứng thư bảo lãnh, Phụ lục 01, Giấy chứng nhận đăng ký doanh nghiệp số 0101234567",
    "thuật ngữ định nghĩa": "thuật ngữ viết hoa được hợp đồng định nghĩa trong ngoặc để gọi tắt xuyên suốt các điều khoản, ví dụ Giá Bán, Tài Sản Thuê, Khoản Đặt Cọc, Thời Hạn Đầu Tư, Purchase Price, the Trust",
    "tên tòa nhà hoặc dự án": "tên riêng của một tòa nhà, khu công nghiệp hay dự án cụ thể, ví dụ Tòa nhà Landmark 81, Khu công nghiệp Bắc Thăng Long, Dự án Khu đô thị Nam An Khánh",
}
CONTRACT_BLOCKS_PER_READ = 8
CONTRACT_CHUNK_WORDS = 384
# The labels whose spans are kept (validate_mentions); a decoy's spans are dropped.
ENTITY_LABELS = dict.fromkeys(
    ENTITY_DETECTION_LABELS[:-4]
    + list(CONTRACT_GLINER25_LABELS)
    + ["ngày tháng", "địa chỉ", "mã số hoặc liên lạc"],  # Contractner's labels gliner2.5 lacks (CONTRACTNER_LABELS)
    "ENTITY",
)


def source_layout_excluded(leaf):
    """Suppress MENTIONS only; page headers/footers remain NER and embedding sources."""
    from .document_structure_service import normalize_layout

    return normalize_layout(leaf.get("layout_type")) in {"page_header", "page_footer"}


def source_text_eligible(leaf):
    """Select real source text by provenance, never by its words or name shape."""
    meta = leaf.get("structure_metadata") or {}
    return (
        bool(leaf.get("text", "").strip())
        and meta.get("ocr_status") not in {"skipped", "failed", "rejected", "empty", "unresolved"}
        and meta.get("text_source") != "visual_display_label"
        and not meta.get("display_only")
        and meta.get("visual_ocr_status") != "failed"
    )


def source_retrieval_eligible(leaf):
    """Page furniture stays searchable, including older trees with its legacy exclusion flag."""
    return source_text_eligible(leaf) and (
        not leaf.get("retrieval_excluded") or source_layout_excluded(leaf)
    )


def valid_score(value, threshold):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and threshold <= value <= 1
    )


def mention_key(item):
    return hashlib.sha256(
        json.dumps(
            [item["source_id"], item["start"], item["end"], item["entity_type"]], ensure_ascii=False
        ).encode()
    ).hexdigest()


def text_windows(text, words_per_window=160, overlap=24):
    """Keep exact character offsets; overlap protects entities at window boundaries."""
    if not 0 <= overlap < words_per_window:
        raise ValueError("Invalid entity window overlap")
    tokens = list(re.finditer(r"\S+", text))
    start = 0
    while start < len(tokens):
        stop = min(len(tokens), start + words_per_window)
        a, b = tokens[start].start(), tokens[stop - 1].end()
        yield a, text[a:b]
        if stop == len(tokens):
            break
        start = stop - overlap


_runtime = None


def unload():
    """Release GLiNER relex and resident gliner2.5."""
    global _runtime
    release_gliner25()
    if _runtime is None:
        gc.collect()
        return dict(model=RELEX_MODEL_ID, loaded=False)
    _runtime = None
    gc.collect()
    import torch

    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    return dict(model=RELEX_MODEL_ID, loaded=False)


def runtime():
    global _runtime
    if _runtime is None:
        import torch
        from gliner import GLiNER

        if not torch.cuda.is_available():
            raise RuntimeError("GLiNER requires configured CUDA GPU")
        from .inference_runtime_service import MODEL_BYTES, make_room

        make_room("relex", 4 * 1024**3)
        path = Path(os.getenv("GLINER_MODEL_PATH", "runtime/models/gliner-relex-multi-v1.0"))
        if (
            not (path / "gliner_config.json").is_file()
            or not (path / "model.safetensors").is_file()
        ):
            raise RuntimeError("GLiNER checkpoint not installed")
        _runtime = GLiNER.from_pretrained(
            str(path),
            cache_dir=os.getenv("GLINER_ENCODER_CACHE", "runtime/models/gliner-encoder-cache"),
            local_files_only=True,
            map_location="cuda",
            strict=True,
            dtype=torch.float16,
            low_cpu_mem_usage=True,
        ).eval()
        print(
            json.dumps(
                dict(
                    event="gliner_load",
                    model=RELEX_MODEL_ID,
                    device="cuda",
                    task="entity_extraction",
                )
            ),
            flush=True,
        )
    return _runtime


class Gliner2Spans:
    """GLiNER2 answering GLiNER's flat-NER call, so callers keep reading spans the same way."""

    def __init__(self, model):
        self.model = model
        self.device = getattr(model, "device", "cuda")

    def inference(self, texts, labels, threshold, **_):
        results = []
        # One call per text: fp16 batches pad texts together and moved 6 of 200 borderline spans (evidence/perf).
        for text in texts:
            found = self.model.extract_entities(
                text, labels, threshold=threshold, include_spans=True, include_confidence=True
            ).get("entities", {})
            spans = sorted(
                (
                    dict(
                        start=s["start"],
                        end=s["end"],
                        text=s["text"],
                        label=label,
                        score=float(s["confidence"]),
                    )
                    for label, rows in found.items()
                    for s in rows
                ),
                key=lambda s: -s["score"],
            )
            kept = []
            for span in (
                spans
            ):  # flat NER: the surer label wins an overlap, so a decoy label can drop a span
                if not any(span["start"] < k["end"] and k["start"] < span["end"] for k in kept):
                    kept.append(span)
            results.append(sorted(kept, key=lambda s: s["start"]))
        return results


# agilelab-org/Contractner: GLiNER multi v2.1 fine-tuned on SEC contracts (Apache-2.0). Asked with its own training
# labels, as its card advises, and its readings put under this pipeline's labels. On CUAD's lawyer answers for 9
# contracts it found 8/9 titles and agreement dates where gliner2.5 found none, and gliner2.5 found more parties
# (50/53 to 43/53); on Vietnamese it found no company name (scratch/contractner-probe/probe2.out). So it only fills
# what gliner2.5 did not read. Left out: Parties and Role (gliner2.5 reads them), Shares (read "Jupiter LLC"), Ratio,
# and Regulation (read clause numbers "Điều 5", "Section 6.2.6", which relex links as references).
CONTRACTNER_PATH = "runtime/models/contractner"
CONTRACTNER_THRESHOLD = 0.8  # the card advises 0.8-0.9
CONTRACTNER_LABELS = {
    "Title": "tên hợp đồng",
    "EffectiveDate": "ngày tháng",
    "TerminationDate": "ngày tháng",
    "RenewalTerm": "thời hạn",
    "Address": "địa chỉ",
    "PII_Ref": "mã số hoặc liên lạc",
    "Price": "số tiền",
    "Principal": "số tiền",
    "Salary": "số tiền",
    "Rent": "số tiền",
    "Percentage": "tỉ lệ phần trăm",
    "Court": "tên cơ quan hoặc tổ chức",
    "Act": "tên luật hoặc nghị định",
}
_contractner = None


def read_with_contractner(text):
    """Contractner's mentions in text under this pipeline's labels, surest first, read in windows its 384 tokens hold.
    shortcut: runs on the CPU (the card: about 0.26 s per 1,000 characters) so the 4 GB GPU keeps gliner2.5 alone;
    move it to the GPU if long contracts get too slow."""
    global _contractner
    if _contractner is None:
        from gliner import GLiNER

        _contractner = GLiNER.from_pretrained(
            os.getenv("CONTRACTNER_MODEL_PATH", CONTRACTNER_PATH), local_files_only=True, map_location="cpu"
        ).eval()
    found = {}
    for offset, part in text_windows(text):
        for e in _contractner.predict_entities(part, list(CONTRACTNER_LABELS), threshold=CONTRACTNER_THRESHOLD):
            key = (offset + e["start"], offset + e["end"])
            if key not in found or e["score"] > found[key]["score"]:
                found[key] = dict(start=key[0], end=key[1], label=CONTRACTNER_LABELS[e["label"]], score=float(e["score"]))
    return sorted(found.values(), key=lambda f: -f["score"])


class ContractSpans:
    """Contract NER by gliner2.5 with its own labels and overlap policy, then Contractner's mentions where gliner2.5
    read nothing (dates, titles, addresses, numbers); overlaps across windows are settled by flat_source_entities."""

    batch = CONTRACT_BLOCKS_PER_READ

    def __init__(self, gliner25):
        self.model = gliner25
        self.device = getattr(gliner25, "device", "cuda")

    def inference(self, texts, labels, threshold, **_):
        from bisect import bisect_right

        results = [[] for _ in texts]
        # 2.5 reads the batch's neighbouring blocks together: alone, "Địa chỉ: Phường M, Quận N, Thành phố Hồ Chí Minh"
        # gave "Hồ", "Chí", "phố" and the title lost "HỢP ĐỒNG"; with three blocks around them both came out whole.
        joined, starts = "", []
        for text in texts:
            starts.append(len(joined))
            joined += text + "\n"
        rows = self.model.extract_entities_long(
            joined, CONTRACT_GLINER25_LABELS, threshold=threshold, chunk_size=CONTRACT_CHUNK_WORDS,
            include_spans=True, include_confidence=True,
        ).get("entities", {})
        for label, items in rows.items():
            for s in items:
                i = bisect_right(starts, s["start"]) - 1
                a, b = s["start"] - starts[i], s["end"] - starts[i]
                if b <= len(texts[i]):  # a span across two blocks has no single source
                    results[i].append(dict(start=a, end=b, text=texts[i][a:b], label=label, score=float(s["confidence"])))
        for s in read_with_contractner(joined):
            i = bisect_right(starts, s["start"]) - 1
            a, b = s["start"] - starts[i], s["end"] - starts[i]
            if b <= len(texts[i]) and not any(a < k["end"] and k["start"] < b for k in results[i]):
                results[i].append(dict(start=a, end=b, text=texts[i][a:b], label=s["label"], score=s["score"]))
        return [sorted(spans, key=lambda s: s["start"]) for spans in results]


_gliner25 = None


def run_with_gliner25(operation):
    """Run operation with gliner2.5, kept loaded between requests like GLiNER2 (reloading it cost about 25 s per
    64-block batch); release_classifier() frees both when the GPU runs short."""
    import contextlib
    import torch
    from .inference_runtime_service import MODEL_BYTES, make_room

    global _gliner25
    cpu = os.getenv("GLINER2_DEVICE", "cuda") == "cpu"
    if not cpu:
        if _runtime is not None:
            unload()
        if _gliner25 is None:
            make_room("gliner25", 4 * 1024**3)
    if _gliner25 is None:
        from gliner2 import AutoExtractor

        _gliner25 = AutoExtractor.from_pretrained(
            os.getenv("GLINER25_MODEL_PATH", GLINER25_MODEL_PATH),
            map_location="cpu" if cpu else "cuda",
            local_files_only=True,
        ).eval()
    precision = contextlib.nullcontext() if cpu else torch.autocast("cuda", dtype=torch.float16)
    with torch.inference_mode(), precision:
        return operation(_gliner25)


def release_gliner25():
    global _gliner25
    if _gliner25 is None:
        return
    _gliner25 = None
    gc.collect()
    import torch

    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def validate_mentions(text, mentions, threshold=0.65):
    """A label/score never substitutes for an exact source span."""
    accepted = []
    for mention in mentions:
        start, end = mention.get("start"), mention.get("end")
        label = mention.get("label")
        score = mention.get("score")
        if (
            not isinstance(start, int)
            or isinstance(start, bool)
            or not isinstance(end, int)
            or isinstance(end, bool)
            or not 0 <= start < end <= len(text)
            or label not in ENTITY_LABELS
            or not valid_score(score, threshold)
            or mention.get("text") != text[start:end]
            or not text[start:end].strip()
        ):
            continue
        accepted.append(
            dict(
                start=start,
                end=end,
                text=text[start:end],
                entity_type=ENTITY_LABELS[label],
                label=label,
                score=float(score),
            )
        )
    return accepted


def flat_source_entities(items):
    """Apply GLiNER's confidence-first flat decoding across window boundaries.

    Positions are original half-open character spans. Repeated names at
    different positions/sources remain separate occurrences.
    """
    grouped = {}
    for item in items:
        grouped.setdefault(item["source_id"], []).append(item)
    result = []
    for source, mentions in grouped.items():
        selected = []
        for item in sorted(mentions, key=lambda e: (-e["confidence"], e["start"], e["end"])):
            if any(
                item["start"] < other["end"] and other["start"] < item["end"] for other in selected
            ):
                continue
            selected.append(item)
        result.extend(sorted(selected, key=lambda e: (e["start"], e["end"])))
    return result


def even_parts(items, most):
    """items cut into the fewest parts of at most `most`, all of about the same size: 42 blocks give 21 + 21, not
    32 + 10, so that no block is read with almost nothing around it."""
    count = -(-len(items) // most)
    size = -(-len(items) // count) if items else 0
    return [items[i : i + size] for i in range(0, len(items), size)] if items else []


def complete_cut_names(items, texts):
    """A mention the model read shorter than it read the same name elsewhere in the document is given that reading:
    "ÔNG PHAN VĂN Y" came out "PHAN VĂN" while "Ông PHAN VĂN Y" came out whole. Only when the source text goes on with
    exactly the rest of that longer name, as a whole word, and the extension overlaps no other mention."""
    longer = {}
    for item in items:
        longer.setdefault(item["entity_type"], set()).add(item["name"])
    taken = {}
    for item in items:
        taken.setdefault(item["source_id"], []).append(item)
    for item in items:
        text = texts.get(item["source_id"], "")
        for name in sorted(longer[item["entity_type"]], key=len, reverse=True):
            end = item["start"] + len(name)
            if (
                len(name) > len(item["name"])
                and text[item["start"] : end].casefold() == name.casefold()
                and not text[end : end + 1].isalnum()
                and not any(o is not item and item["end"] < o["end"] and o["start"] < end for o in taken[item["source_id"]])
            ):
                item.update(end=end, name=text[item["start"] : end])
                break
    return items


def infer_entities(units, predictor=None, *, contract=False):
    started = time.perf_counter()
    threshold = float(os.getenv("GLINER_ENTITY_THRESHOLD", ".5"))
    if not 0 <= threshold <= 1:
        raise ValueError("Invalid extraction threshold")
    pending = [
        (unit["id"], text, [(0, len(text), unit["id"], offset)])
        for unit in units
        for offset, text in text_windows(unit["text"])
    ]
    if pending and predictor is None:
        if contract:
            return run_with_gliner25(lambda model: infer_entities(units, ContractSpans(model), contract=True))
        from .gliner_identity_classifier import run_with_classifier

        return run_with_classifier(lambda model: infer_entities(units, Gliner2Spans(model)))
    entities = {}
    if pending:
        network = predictor
        step = network.batch if isinstance(network, ContractSpans) else 8  # a contract reads more blocks at once
        reads = [pending[i : i + step] for i in range(0, len(pending), step)]
        if isinstance(network, ContractSpans):
            # A contract is read clause by clause (the unit's group, set from the structure): read in fixed runs of
            # blocks, "ÔNG PHAN VĂN Y" came out whole among the parties' introduction and cut among the signatures.
            group_of = {u["id"]: u.get("group") for u in units}
            groups = {}
            for item in pending:
                groups.setdefault(group_of[item[0]], []).append(item)
            reads = [part for group in groups.values() for part in even_parts(group, step)]
        done = 0
        for batch in reads:
            done += len(batch)
            # ContractSpans reads its own gliner2.5 labels; the labels here are GLiNER2's for laws.
            predictions = network.inference(
                texts=[r[1] for r in batch],
                labels=ENTITY_DETECTION_LABELS,
                relations=[],
                threshold=threshold,
                adjacency_threshold=0.6,
                relation_threshold=0.8,
                return_relations=False,
                flat_ner=True,
                multi_label=False,
                batch_size=2,
            )
            if len(predictions) != len(batch):
                raise ValueError("GLiNER batch source coverage mismatch")
            for (target, text, spans), mentions in zip(batch, predictions):
                for mention in validate_mentions(text, mentions, threshold):
                    span = next(
                        (s for s in spans if s[0] <= mention["start"] < mention["end"] <= s[1]),
                        None,
                    )
                    if span is None:
                        continue
                    low, high, source, offset = span
                    start, end = offset + mention["start"] - low, offset + mention["end"] - low
                    key = (source, start, end, mention["entity_type"])
                    entity = dict(
                        source_id=source,
                        start=start,
                        end=end,
                        name=mention["text"],
                        entity_type=mention["entity_type"],
                        label=mention["label"],
                        confidence=mention["score"],
                        origin="gliner_source_span",
                        review_status="unreviewed",
                    )
                    if key not in entities or entity["confidence"] > entities[key]["confidence"]:
                        entities[key] = entity
            print(
                json.dumps(
                    dict(event="gliner_batch", windows_completed=done, windows_total=len(pending), entities=len(entities))
                ),
                flush=True,
            )
    candidates = len(entities)
    entities = {mention_key(e): e for e in flat_source_entities(entities.values())}
    metrics = dict(
        windows=len(pending),
        sources=len(units),
        entities=len(entities),
        relations=0,
        flat_ner=True,
        window_overlap_withheld=candidates - len(entities),
        elapsed_s=round(time.perf_counter() - started, 3),
        threshold=threshold,
        device=str(getattr(predictor, "device", "cuda")) if pending else None,
    )
    return dict(
        model=MODEL_ID,
        provider="gliner",
        entity_schema=CONTRACT_ENTITY_SCHEMA if contract else ENTITY_SCHEMA,
        extraction_mode="entities_only",
        entities=list(entities.values()),
        relations=[],
        metrics=metrics,
    )


def _request_runtime(route, payload, timeout=600, *, expected_model=MODEL_ID):
    import requests
    from django.conf import settings
    from .contract_pipeline_service import NGROK_HEADERS

    response = requests.post(
        settings.RAG_INFERENCE_URL.rstrip("/") + "/rag/" + route,
        json=payload,
        headers=NGROK_HEADERS,
        timeout=timeout,
    )
    response.raise_for_status()
    result = response.json()
    if result.get("model") != expected_model:
        raise ValueError("Invalid GLiNER runtime model")
    return result


def request_entities(units, contract=False):
    result = _request_runtime(
        "gliner_entities", dict(units=units, contract=contract), timeout=(5, None)
    )
    if result.get("provider") != "gliner":
        raise ValueError("Invalid GLiNER provider")
    if result.get("entity_schema") != (CONTRACT_ENTITY_SCHEMA if contract else ENTITY_SCHEMA):
        raise ValueError("GLiNER runtime is outdated; restart AI Extract to load the entity schema")
    if result.get("extraction_mode") != "entities_only" or result.get("relations") != []:
        raise ValueError("Source extraction must return entities only, without semantic relations")
    return result


def structure_review_policy():
    from .gliner_identity_classifier import MODEL_ID as classifier_model, REVISION

    return dict(
        model=classifier_model,
        revision=REVISION,
        schema=STRUCTURE_REVIEW_SCHEMA,
        representation="direct_source_pair_classification_with_direction_check",
        acceptance_threshold=0.9,
        margin=0.1,
        source_character_limit=1800,
        classification_max_words=4096,
        classification_labels={kind: structure_pair_labels(kind) for kind in ("NEXT", "CONTAINS")},
    )


def structure_pair_labels(kind):
    relation = (
        "Source A should be read before Source B in the document reading flow"
        if kind == "NEXT"
        else "Source B belongs under the section or content scope of Source A"
    )
    return dict(
        supported=relation + ". The quoted source contents support this proposed relation.",
        disputed="The quoted source contents contradict the proposed relation: " + relation + ".",
        uncertain="The quoted contents do not establish whether this proposed relation is correct. "
        "Related entities, matching words or presentation order alone do not establish document reading order or containment.",
    )


def infer_structure_pairs(pairs, predictor=None):
    """Classify known Surya source pairs independently of entity detection."""
    from .gliner_identity_classifier import read_scores, run_with_classifier

    if (
        not isinstance(pairs, list)
        or len(pairs) > 16
        or any(
            not isinstance(p, dict)
            or not isinstance(p.get("id"), str)
            or p.get("kind") not in {"NEXT", "CONTAINS"}
            or any(
                not isinstance(p.get(side), str) or not p[side].strip() or len(p[side]) > 1800
                for side in ("left", "right")
            )
            for p in pairs
        )
        or len({p["id"] for p in pairs}) != len(pairs)
    ):
        raise ValueError("Invalid structure review batch")
    policy = structure_review_policy()

    def classify_all(model):
        decisions = []
        for pair in pairs:
            labels = policy["classification_labels"][pair["kind"]]
            tasks = {
                "source_relation": dict(
                    labels=labels, multi_label=True, class_act="softmax", cls_threshold=0.0, top_k=3
                )
            }
            inputs = []
            raw = []
            for swapped in (False, True):
                # Swapped endpoints are a direction-sensitivity probe, not gold.
                sources = dict(left=pair["right"], right=pair["left"]) if swapped else pair
                for sides in (("left", "right"), ("right", "left")):
                    # Within each probe, A/B remain fixed across presentations.
                    text = (
                        "Proposed source relation: "
                        + pair["kind"]
                        + "(A, B)\n\n"
                        + "\n\n".join(
                            ("Source A quotation: " if side == "left" else "Source B quotation: ")
                            + sources[side]
                            for side in sides
                        )
                    )
                    inputs.append(text)
                    raw.append(
                        model.classify_text(
                            text,
                            tasks,
                            include_confidence=True,
                            max_len=policy["classification_max_words"],
                        )
                    )
            scores = [read_scores(r, task="source_relation", labels=labels) for r in raw]
            winners = [max(s, key=s.get) for s in scores]
            status = "unresolved"
            reason = "below_acceptance_threshold"
            if winners[0] != winners[1] or winners[2] != winners[3]:
                reason = "presentation_disagreement"
            elif winners[0] == "uncertain":
                reason = "model_uncertain"
            elif winners[2] != {"supported": "disputed", "disputed": "supported"}[winners[0]]:
                reason = "relation_direction_not_distinguished"
            elif all(
                s[label] >= policy["acceptance_threshold"]
                and s[label] - max(v for k, v in s.items() if k != label) >= policy["margin"]
                for s, label in zip(scores, winners)
            ):
                status = winners[0]
                reason = "accepted_direct_pair_classification"
            decisions.append(
                dict(
                    id=pair["id"],
                    status=status,
                    reason=reason,
                    supported=min(s["supported"] for s in scores[:2]),
                    reverse=min(s["disputed"] for s in scores[:2]),
                    scores_forward=scores[0],
                    scores_reverse=scores[1],
                    raw_outputs=raw,
                    scores_swapped_endpoints=scores[2:],
                    direction_check="model_consistency_probe_not_ground_truth",
                    model_inputs=inputs,
                    proposed_relation=pair["kind"],
                    evidence=[
                        dict(source="left", quote=pair["left"]),
                        dict(source="right", quote=pair["right"]),
                    ],
                    diagnostics_scope="direct_pair_classification_scores_not_verified_structure",
                )
            )
        return dict(
            model=policy["model"],
            revision=policy["revision"],
            schema=STRUCTURE_REVIEW_SCHEMA,
            decisions=decisions,
            inference_policy=policy,
            policy="model_proposal_not_verified_structure",
        )

    return run_with_classifier(classify_all, predictor) if pairs else classify_all(predictor)


def request_structure_pairs(pairs):
    policy = structure_review_policy()
    result = _request_runtime("gliner_structure", dict(pairs=pairs), expected_model=policy["model"])
    if (
        result.get("schema") != STRUCTURE_REVIEW_SCHEMA
        or result.get("model") != policy["model"]
        or result.get("revision") != policy["revision"]
        or result.get("inference_policy") != policy
        or len(result["decisions"]) != len(pairs)
        or {r["id"] for r in result["decisions"]} != {p["id"] for p in pairs}
    ):
        raise ValueError("Invalid structure review response")
    return result


def document_context_units(tree, embedding=None):
    """Retrieve candidate windows; retrieval scores never create graph relations."""
    import numpy as np
    from .contract_pipeline_service import HybridBackend

    leaves = [
        l
        for l in tree["leaves"]
        if source_text_eligible(l) and l.get("layout_type") not in {"page_header", "page_footer"}
    ]
    windows = []
    by_source = {}
    for leaf in leaves:
        for offset, text in text_windows(leaf["text"], 64, 16):
            item = dict(chunk_id=str(len(windows)), id=leaf["chunk_id"], offset=offset, text=text)
            windows.append(item)
            by_source.setdefault(leaf["chunk_id"], []).append(item)
    dense = None
    error = None
    if len(by_source) > 1:
        try:
            unique = list(dict.fromkeys(w["text"] for w in windows))
            vectors = (embedding or HybridBackend().embedding)(unique)
            lookup = dict(zip(unique, vectors))
            dense = np.asarray([lookup[w["text"]] for w in windows], dtype=np.float32)
            norms = np.linalg.norm(dense, axis=1, keepdims=True)
            if (
                dense.ndim != 2
                or len(vectors) != len(unique)
                or not np.isfinite(dense).all()
                or (norms == 0).any()
            ):
                raise ValueError("Invalid document candidate embeddings")
            dense = dense / norms
        except Exception as exc:
            raise RuntimeError(
                "Document neural candidate model unavailable; no keyword fallback"
            ) from exc
    limit = max(1, int(os.getenv("GLINER_DOCUMENT_CANDIDATES", "16")))
    units = {
        l["chunk_id"]: dict(id=l["chunk_id"], text=l["text"], context_windows=[]) for l in leaves
    }
    pair_count = 0
    selected_pairs = []
    leaf_map = {l["chunk_id"]: l for l in leaves}
    for index, window in enumerate(windows):
        identity = window["id"]
        candidates = [w for w in windows if w["id"] != identity]
        scores = dense @ dense[index] if dense is not None else []
        selected = []
        seen_sources = set()
        for candidate in sorted(
            candidates, key=lambda w: float(scores[int(w["chunk_id"])]), reverse=True
        ):
            if candidate["id"] in seen_sources:
                continue
            selected.append(candidate)
            seen_sources.add(candidate["id"])
            if len(selected) >= limit:
                break
        contexts = list(
            {
                w["chunk_id"]: dict(id=w["id"], offset=w["offset"], text=w["text"])
                for w in selected
            }.values()
        )
        if contexts:
            units[identity]["context_windows"].append(
                dict(offset=window["offset"], text=window["text"], contexts=contexts)
            )
            pair_count += len(contexts)
            selected_pairs.extend(
                dict(
                    from_id=identity,
                    from_offset=window["offset"],
                    from_text=window["text"],
                    to_id=c["id"],
                    to_offset=c["offset"],
                    to_text=c["text"],
                    rank=rank,
                    from_document_position=leaf_map[identity].get("reading_document_position"),
                    to_document_position=leaf_map[c["id"]].get("reading_document_position"),
                )
                for rank, c in enumerate(contexts, 1)
            )
    return [u for u in units.values() if u["context_windows"]], dict(
        state="dense_model" if dense is not None else "empty",
        dense_error=error,
        source_count=len(leaves),
        windows=len(windows),
        candidate_pairs=pair_count,
        candidate_limit=limit,
        candidate_diversity="one_best_window_per_source",
        selected_pairs=selected_pairs,
        semantics="candidates_only_not_relationships",
    )


REFERENCE_SCHEMA = "gliner2-layout-competing-targets-v4"
# Its own origin: clause references (passage_reference_service) use gliner2_described_relation, and each linker
# replaces only the links it made itself.
LAYOUT_REFERENCE_ORIGIN = "gliner2_layout_reference"
REFERENCE_DESCRIPTIONS = {
    "references_figure": "The head explicitly refers to the figure identified by the tail.",
    "references_table": "The head explicitly refers to the table or previously stated values in the tail.",
    "references_previous_instruction": "The head refers back to the earlier method or instruction stated in the tail.",
    "references_passage": "The head explicitly mentions a provision, obligation, amount, clause or other content stated in the tail of this same document.",
}


def reference_policy():
    from .gliner_identity_classifier import MODEL_ID as model, REVISION

    threshold = float(os.getenv("GLINER2_REFERENCE_SPAN_THRESHOLD", ".5"))
    if not 0 <= threshold <= 1:
        raise ValueError("Invalid reference span threshold")
    return dict(
        model=model,
        revision=REVISION,
        schema=REFERENCE_SCHEMA,
        relation_descriptions=REFERENCE_DESCRIPTIONS,
        endpoint_span_threshold=threshold,
        confidence_semantics="head_and_tail_span_confidences; no_edge_probability",
        source_order="preserve_known_Surya_order",
        max_words=2048,
        task="layout_candidate_competition_then_grounded_span_proposals",
        target_threshold=0.9,
        target_margin=0.1,
        target_views=2,
        publication="published_after_target_and_endpoint_validation",
    )


def reference_context_pairs(tree, search):
    """Build bounded, complete target groups from original source layout.

    Neighbours are candidates, not references. All excerpts remain literal
    substrings, with original offsets; selection and relation extraction follow.
    """
    leaves = {
        l["chunk_id"]: l
        for l in tree["leaves"]
        if source_text_eligible(l) and l.get("layout_type") not in {"page_header", "page_footer"}
    }
    limit = int(os.getenv("GLINER_REFERENCE_GROUP_CANDIDATES", "8"))
    if not 2 <= limit <= 16:
        raise ValueError("Reference group size must be 2-16")
    grouped = {}
    for selected in search["selected_pairs"]:
        for prefix in ("from", "to"):
            identity, offset = selected[prefix + "_id"], selected[prefix + "_offset"]
            if (
                identity not in leaves
                or type(offset) is not int
                or not 0 <= offset < len(leaves[identity]["text"])
            ):
                raise ValueError("Invalid retrieved reference source offset")
            if prefix + "_text" in selected:
                quote = selected[prefix + "_text"]
                if leaves[identity]["text"][offset : offset + len(quote)] != quote:
                    raise ValueError("Retrieved reference quote does not match original source")
        grouped.setdefault((selected["from_id"], selected["from_offset"]), []).append(selected)
    output = []
    omitted = []

    def excerpt(identity, offset):
        text = leaves[identity]["text"]
        if len(text) <= 6000 and len(re.findall(r"\S+", text)) <= 128:
            return 0, text
        end = offset
        for token in list(re.finditer(r"\S+", text[offset:]))[:128]:
            if token.end() > 6000:
                break
            end = offset + token.end()
        if end == offset:
            raise ValueError("Reference excerpt cannot fit its source token")
        return offset, text[offset:end]

    def block(identity, offset, text, pair_id=None):
        leaf = leaves[identity]
        return dict(
            id=identity,
            offset=offset,
            text=text,
            pair_id=pair_id,
            source_length=len(leaf["text"]),
            excerpt_complete=offset == 0 and len(text) == len(leaf["text"]),
            page=leaf.get("page_number"),
            position=leaf.get("reading_document_position"),
            layout_type=leaf.get("layout_type"),
            heading_path=leaf.get("heading_path", []),
            bbox=leaf.get("bbox"),
            reading_stream_id=leaf.get("reading_stream_id"),
        )

    for (source_id, source_offset), retrieved in grouped.items():
        source = leaves[source_id]
        position = source.get("reading_document_position")
        # Reserve room for layout neighbours as well as semantic retrieval.
        neighbours = []
        structural = []
        if type(position) is int:
            ordered = [
                l
                for l in leaves.values()
                if l["chunk_id"] != source_id and type(l.get("reading_document_position")) is int
            ]
            before = sorted(
                (l for l in ordered if l["reading_document_position"] < position),
                key=lambda l: l["reading_document_position"],
                reverse=True,
            )[:2]
            after = sorted(
                (l for l in ordered if l["reading_document_position"] > position),
                key=lambda l: l["reading_document_position"],
            )[:2]
            neighbours = [l["chunk_id"] for l in before + after]
            for kind in ("table", "figure"):
                preceding = sorted(
                    (
                        l
                        for l in ordered
                        if l.get("layout_type") == kind
                        and l["reading_document_position"] < position
                    ),
                    key=lambda l: l["reading_document_position"],
                    reverse=True,
                )
                if preceding:
                    structural.append(preceding[0]["chunk_id"])
        targets = {}
        for selected in retrieved[: max(1, limit - 6)]:
            targets.setdefault(selected["to_id"], selected["to_offset"])
        for identity in structural + neighbours:
            if len(targets) < limit:
                targets.setdefault(identity, 0)
        for selected in retrieved:
            if len(targets) < limit:
                targets.setdefault(selected["to_id"], selected["to_offset"])
        start, text = excerpt(source_id, source_offset)
        group = dict(
            id=hashlib.sha256(json.dumps([source_id, source_offset]).encode()).hexdigest(),
            source=block(source_id, start, text),
            candidates=[],
        )
        rows = []
        for target_id, target_offset in targets.items():
            target_start, target_text = excerpt(target_id, target_offset)
            pair_id = str(len(output) + len(rows))
            target = leaves[target_id]
            group["candidates"].append(block(target_id, target_start, target_text, pair_id))
            target_position = target.get("reading_document_position")
            rows.append(
                dict(
                    id=pair_id,
                    left=text,
                    right=target_text,
                    target_first=type(position) is int
                    and type(target_position) is int
                    and target_position < position,
                    context_group=group,
                    from_id=source_id,
                    from_offset=start,
                    from_text=text,
                    to_id=target_id,
                    to_offset=target_start,
                    to_text=target_text,
                    from_document_position=position,
                    to_document_position=target_position,
                )
            )
        omitted.append(
            dict(
                group_id=group["id"],
                omitted_retrieval_targets=[
                    s["to_id"] for s in retrieved if s["to_id"] not in targets
                ],
            )
        )
        output.extend(rows)
    return output, omitted


def reference_target_choice(votes, candidate_ids):
    """Require two candidate-ID assignments to agree, including abstention."""
    policy = reference_policy()
    expected = set(candidate_ids) | {"no_reference"}
    if not isinstance(votes, list) or len(votes) != 2:
        raise ValueError("Missing reference target votes")
    winners = []
    for scores in votes:
        if (
            not isinstance(scores, dict)
            or set(scores) != expected
            or not all(valid_score(v, 0.0) for v in scores.values())
        ):
            raise ValueError("Invalid reference target scores")
        winner = max(scores, key=scores.get)
        winners.append(winner)
    if winners[0] != winners[1]:
        return None, "target_assignment_disagreement"
    winner = winners[0]
    if winner == "no_reference":
        return None, "model_no_reference"
    if not all(
        s[winner] >= policy["target_threshold"]
        and s[winner] - max(v for k, v in s.items() if k != winner) >= policy["target_margin"]
        for s in votes
    ):
        return None, "insufficient_target_confidence"
    return winner, "target_selected"


def infer_reference_group(pairs, model):
    """Compete targets using layout, then require literal relation endpoints."""
    from .gliner_identity_classifier import read_scores

    group = pairs[0]["context_group"]
    source = group["source"]
    candidates = group["candidates"]
    if (
        any(p["context_group"] != group or p["left"] != source["text"] for p in pairs)
        or len({c["id"] for c in candidates}) != len(candidates)
        or {c["pair_id"] for c in candidates} != {p["id"] for p in pairs}
        or len(candidates) > 16
    ):
        raise ValueError("Incomplete reference target group")
    by_pair = {p["id"]: p for p in pairs}
    if any(
        not isinstance(b.get("id"), str)
        or type(b.get("offset")) is not int
        or b["offset"] < 0
        or not isinstance(b.get("text"), str)
        or not b["text"].strip()
        or len(b["text"]) > 6000
        for b in [source] + candidates
    ):
        raise ValueError("Invalid reference layout block")
    for candidate in candidates:
        pair = by_pair[candidate["pair_id"]]
        source_position, target_position = source.get("position"), candidate.get("position")
        target_first = (
            type(source_position) is int
            and type(target_position) is int
            and target_position < source_position
        )
        if (
            candidate["id"] == source["id"]
            or candidate["text"] != pair["right"]
            or pair.get("target_first", False) != target_first
        ):
            raise ValueError("Reference target differs from its quoted group source")
    policy = reference_policy()
    votes = []
    raw_votes = []
    texts = []
    ranges = []
    for view in (candidates, list(reversed(candidates))):
        labels = {f"candidate_{i}": c for i, c in enumerate(view)}
        definitions = {
            k: "The explicit reference in the referring source points to this candidate: "
            + c["text"][:160]
            for k, c in labels.items()
        }
        definitions["no_reference"] = (
            "No candidate is the identifiable target, or the source contains no explicit reference."
        )
        names = {c["pair_id"]: k for k, c in labels.items()}
        blocks = [(source, "referring_source")] + [(c, names[c["pair_id"]]) for c in candidates]
        # Unknown positions are shown as unknown, never promoted to source order.
        blocks.sort(
            key=lambda item: (
                type(item[0].get("position")) is not int,
                item[0].get("position") if type(item[0].get("position")) is int else 0,
            )
        )
        text = "Select the target of the referring source. Quoted blocks and layout metadata follow. Use no_reference when the target cannot be established.\n\n"
        span_ranges = {}
        for b, name in blocks:
            metadata = {
                k: b.get(k)
                for k in (
                    "id",
                    "page",
                    "position",
                    "layout_type",
                    "heading_path",
                    "bbox",
                    "reading_stream_id",
                    "excerpt_complete",
                )
            }
            text += name + " " + json.dumps(metadata, ensure_ascii=False) + "\n"
            start = len(text)
            text += b["text"]
            span_ranges[name] = (start, len(text))
            text += "\n\n"
        if len(re.findall(r"\S+", text + " " + json.dumps(definitions))) > 1800:
            return [
                dict(
                    id=p["id"],
                    status="unresolved",
                    reason="group_context_budget_exceeded",
                    references=[],
                    rejected_instances=[],
                    relation_confidence=None,
                )
                for p in pairs
            ]
        raw = model.classify_text(
            text,
            {
                "reference_target": dict(
                    labels=definitions,
                    multi_label=True,
                    class_act="softmax",
                    cls_threshold=0.0,
                    top_k=len(definitions),
                )
            },
            include_confidence=True,
            max_len=policy["max_words"],
        )
        scores = read_scores(raw, task="reference_target", labels=definitions)
        votes.append(
            {labels[k]["pair_id"] if k in labels else "no_reference": v for k, v in scores.items()}
        )
        raw_votes.append(raw)
        texts.append(text)
        ranges.append(span_ranges)
    selected, reason = reference_target_choice(votes, by_pair)
    audit = dict(
        group_id=group["id"],
        votes=votes,
        selected_pair_id=selected,
        reason=reason,
        raw_outputs=raw_votes,
        confidence_semantics="uncalibrated_target_choice_not_edge_probability",
    )
    raw = {}
    normalized = {}
    rejected = []
    references = []
    if selected is not None:
        schema = model.create_schema().relations(
            {
                name: dict(description=description, threshold=policy["endpoint_span_threshold"])
                for name, description in REFERENCE_DESCRIPTIONS.items()
            }
        )
        raw = model.extract(
            texts[0],
            schema,
            threshold=policy["endpoint_span_threshold"],
            include_confidence=True,
            include_spans=True,
            max_len=policy["max_words"],
        )
        normalized = normalize_described_relations(raw, REFERENCE_DESCRIPTIONS)
        source_range = ranges[0]["referring_source"]
        target_range = ranges[0][
            f"candidate_{next(i for i, c in enumerate(candidates) if c['pair_id'] == selected)}"
        ]
        for kind, instances in normalized.items():
            for row in instances:
                head, tail = row.get("head", {}), row.get("tail", {})
                grounded = True
                for endpoint, (low, high) in zip((head, tail), (source_range, target_range)):
                    start, end = endpoint.get("start"), endpoint.get("end")
                    if (
                        type(start) is not int
                        or type(end) is not int
                        or not low <= start < end <= high
                        or endpoint.get("text") != texts[0][start:end]
                        or not valid_score(
                            endpoint.get("confidence"), policy["endpoint_span_threshold"]
                        )
                    ):
                        grounded = False
                        break
                if not grounded or (
                    kind == "references_previous_instruction"
                    and not by_pair[selected]["target_first"]
                ):
                    rejected.append(
                        dict(
                            type=kind,
                            instance=row,
                            reason="endpoint_or_target_direction_not_grounded",
                        )
                    )
                    continue
                references.append(
                    dict(
                        type=kind,
                        evidence=dict(
                            source_span=dict(
                                start=head["start"] - source_range[0],
                                end=head["end"] - source_range[0],
                                text=head["text"],
                            ),
                            target_span=dict(
                                start=tail["start"] - target_range[0],
                                end=tail["end"] - target_range[0],
                                text=tail["text"],
                            ),
                        ),
                        endpoint_confidences=dict(
                            head=float(head["confidence"]), tail=float(tail["confidence"])
                        ),
                        relation_confidence=None,
                    )
                )
    return [
        dict(
            id=p["id"],
            status="reference" if p["id"] == selected and references else "unresolved",
            reason=(
                "grounded_competing_target_proposal"
                if references
                else "target_selected_without_grounded_relation"
            )
            if p["id"] == selected
            else reason
            if selected is None
            else "other_candidate_selected",
            references=references if p["id"] == selected else [],
            target_selection=audit,
            raw_output=raw if p["id"] == selected else {},
            normalized_relations=normalized if p["id"] == selected else {},
            rejected_instances=rejected if p["id"] == selected else [],
            relation_confidence=None,
        )
        for p in pairs
    ]


def normalize_described_relations(raw, descriptions):
    """Handle canonical and name:description keys in the installed GLiNER2.

    Only known schema aliases are normalized. No new relation or score is made.
    The untouched raw response is separately retained in the audit output.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("relation_extraction"), dict):
        raise ValueError("Missing GLiNER2 relation extraction output")
    result = {name: [] for name in descriptions}
    seen = {name: set() for name in descriptions}
    for name, description in descriptions.items():
        for container in (raw, raw["relation_extraction"]):
            for key in (name, name + ": " + description):
                if key not in container:
                    continue
                rows = container[key]
                if not isinstance(rows, list):
                    raise ValueError("Invalid described relation instances")
                for row in rows:
                    if not isinstance(row, dict):
                        raise ValueError("Reference requires endpoint spans")
                    identity = json.dumps(row, sort_keys=True, ensure_ascii=False)
                    if identity not in seen[name]:
                        seen[name].add(identity)
                        result[name].append(row)
    return result


def infer_reference_pairs(pairs, predictor=None):
    """Extract described reference arguments with the existing GLiNER2 checkpoint."""
    from .gliner_identity_classifier import run_with_classifier

    if (
        not isinstance(pairs, list)
        or len(pairs) > 128
        or any(
            not isinstance(p, dict)
            or not isinstance(p.get("id"), str)
            or any(
                not isinstance(p.get(k), str) or not p[k].strip() or len(p[k]) > 6000
                for k in ("left", "right")
            )
            or type(p.get("target_first", False)) is not bool
            for p in pairs
        )
        or len({p["id"] for p in pairs}) != len(pairs)
    ):
        raise ValueError("Invalid reference source pairs")
    policy = reference_policy()

    def extract_all(model):
        if any("context_group" in p for p in pairs):
            groups = {}
            for pair in pairs:
                group = pair.get("context_group")
                if not isinstance(group, dict) or not isinstance(group.get("id"), str):
                    raise ValueError("Mixed grouped and independent reference inputs")
                groups.setdefault(group["id"], []).append(pair)
            decisions = [
                d
                for group_pairs in groups.values()
                for d in infer_reference_group(group_pairs, model)
            ]
            return dict(
                model=policy["model"],
                revision=policy["revision"],
                schema=REFERENCE_SCHEMA,
                inference_policy=policy,
                decisions=decisions,
                policy="competing_targets_and_spans_not_verified_graph_edges",
            )
        schema = model.create_schema().relations(
            {
                name: dict(description=description, threshold=policy["endpoint_span_threshold"])
                for name, description in REFERENCE_DESCRIPTIONS.items()
            }
        )
        decisions = []
        for pair in pairs:
            if pair.get("target_first"):
                text = pair["right"] + "\n\n" + pair["left"]
                source_range = (len(pair["right"]) + 2, len(text))
                target_range = (0, len(pair["right"]))
            else:
                text = pair["left"] + "\n\n" + pair["right"]
                source_range = (0, len(pair["left"]))
                target_range = (len(pair["left"]) + 2, len(text))
            raw = model.extract(
                text,
                schema,
                threshold=policy["endpoint_span_threshold"],
                include_confidence=True,
                include_spans=True,
                max_len=policy["max_words"],
            )
            normalized = normalize_described_relations(raw, REFERENCE_DESCRIPTIONS)
            references = []
            rejected = []
            for kind, rows in normalized.items():
                for row in rows:
                    endpoints = [row.get("head", {}), row.get("tail", {})]
                    grounded = True
                    for endpoint, (low, high) in zip(endpoints, (source_range, target_range)):
                        start, end = endpoint.get("start"), endpoint.get("end")
                        if (
                            type(start) is not int
                            or type(end) is not int
                            or not low <= start < end <= high
                            or endpoint.get("text") != text[start:end]
                            or not valid_score(
                                endpoint.get("confidence"), policy["endpoint_span_threshold"]
                            )
                        ):
                            grounded = False
                            break
                    if not grounded:
                        rejected.append(
                            dict(
                                type=kind,
                                instance=row,
                                reason="endpoint_not_in_original_source_or_below_span_threshold",
                            )
                        )
                        continue
                    if kind == "references_previous_instruction" and not pair.get("target_first"):
                        rejected.append(
                            dict(
                                type=kind,
                                instance=row,
                                reason="previous_instruction_requires_known_earlier_target",
                            )
                        )
                        continue
                    head, tail = endpoints
                    references.append(
                        dict(
                            type=kind,
                            evidence=dict(
                                source_span=dict(
                                    start=head["start"] - source_range[0],
                                    end=head["end"] - source_range[0],
                                    text=head["text"],
                                ),
                                target_span=dict(
                                    start=tail["start"] - target_range[0],
                                    end=tail["end"] - target_range[0],
                                    text=tail["text"],
                                ),
                            ),
                            endpoint_confidences=dict(
                                head=float(head["confidence"]), tail=float(tail["confidence"])
                            ),
                            relation_confidence=None,
                        )
                    )
            decisions.append(
                dict(
                    id=pair["id"],
                    status="reference" if references else "unresolved",
                    reason="grounded_described_relation_proposal"
                    if references
                    else "unqualified_model_output"
                    if rejected
                    else "no_described_relation_returned",
                    references=references,
                    rejected_instances=rejected,
                    raw_output=raw,
                    normalized_relations=normalized,
                    relation_confidence=None,
                    presentation_order="target_first"
                    if pair.get("target_first")
                    else "source_first",
                )
            )
        return dict(
            model=policy["model"],
            revision=policy["revision"],
            schema=REFERENCE_SCHEMA,
            inference_policy=policy,
            decisions=decisions,
            policy="described_pretrained_relations_not_verified_graph_edges",
        )

    return (
        run_with_classifier(extract_all, predictor)
        if pairs
        else dict(
            model=policy["model"],
            revision=policy["revision"],
            schema=REFERENCE_SCHEMA,
            inference_policy=policy,
            decisions=[],
        )
    )


def request_reference_pairs(pairs):
    policy = reference_policy()
    result = _request_runtime(
        "gliner2_references", dict(pairs=pairs), expected_model=policy["model"], timeout=(5, 600)
    )
    if (
        result.get("schema") != REFERENCE_SCHEMA
        or result.get("revision") != policy["revision"]
        or result.get("inference_policy") != policy
        or len(result.get("decisions", [])) != len(pairs)
        or {d["id"] for d in result["decisions"]} != {p["id"] for p in pairs}
    ):
        raise ValueError("Invalid described reference response")
    return result


def enrich_document_relations(tree, knowledge, request_model=None, embedding=None):
    """Link source regions directly, without an entity-detection prerequisite."""
    units, search = document_context_units(tree, embedding)
    originals = {l["chunk_id"]: l["text"] for l in tree["leaves"] if source_text_eligible(l)}
    context_pairs, omitted = reference_context_pairs(tree, search)
    search = dict(
        search,
        retrieval_candidate_pairs=search["candidate_pairs"],
        selected_pairs=context_pairs,
        candidate_pairs=len(context_pairs),
        group_candidate_policy="dense_and_layout_neighbours_with_previous_table_or_figure",
        group_candidate_limit=int(os.getenv("GLINER_REFERENCE_GROUP_CANDIDATES", "8")),
        omitted_targets=omitted,
    )
    pairs = []
    groups = {}
    for selected in search["selected_pairs"]:
        for prefix in ("from", "to"):
            text = selected[prefix + "_text"]
            offset = selected[prefix + "_offset"]
            if originals[selected[prefix + "_id"]][offset : offset + len(text)] != text:
                raise ValueError("Reference context does not match source")
        pair = {k: selected[k] for k in ("id", "left", "right", "target_first", "context_group")}
        pairs.append(pair)
        groups.setdefault(pair["context_group"]["id"], []).append(pair)
    # A rerun replaces earlier model references instead of keeping stale ones beside them.
    links = {
        (r["from_id"], r["to_id"], r.get("from_char_start"), r.get("to_char_start")): r
        for r in knowledge.get("source_relations", [])
        if r.get("origin") != LAYOUT_REFERENCE_ORIGIN
    }
    decisions = []
    errors = []
    proposals = []
    batches = []
    batch = []
    for group in groups.values():
        if len(batch) + len(group) > 128:
            batches.append(batch)
            batch = []
        batch.extend(group)
    if batch:
        batches.append(batch)
    offset = 0
    for batch in batches:
        try:
            response = (request_model or request_reference_pairs)(batch)
            if (
                response.get("schema") != REFERENCE_SCHEMA
                or len(response["decisions"]) != len(batch)
                or {d["id"] for d in response["decisions"]} != {p["id"] for p in batch}
            ):
                raise ValueError("Reference decision coverage mismatch")
            for decision in response["decisions"]:
                p = search["selected_pairs"][int(decision["id"])]
                if decision["status"] not in {"reference", "unresolved"}:
                    raise ValueError("Invalid reference decision")
                instances = decision.get("references", [])
                if not isinstance(instances, list) or (decision["status"] == "reference") != bool(
                    instances
                ):
                    raise ValueError("Invalid described reference instances")
                if instances:
                    group = p["context_group"]
                    audit = decision.get("target_selection") or {}
                    target, reason = reference_target_choice(
                        audit.get("votes"), [c["pair_id"] for c in group["candidates"]]
                    )
                    if (
                        target != decision["id"]
                        or audit.get("group_id") != group["id"]
                        or audit.get("selected_pair_id") != target
                    ):
                        raise ValueError(
                            "Reference proposal lacks a consistent competing target selection"
                        )
                for instance in instances:
                    if (
                        instance.get("type") not in REFERENCE_DESCRIPTIONS
                        or instance.get("relation_confidence") is not None
                    ):
                        raise ValueError("Invalid relation type or invented edge confidence")
                    if instance["type"] == "references_previous_instruction":
                        source_position, target_position = (
                            p.get("from_document_position"),
                            p.get("to_document_position"),
                        )
                        if (
                            type(source_position) is not int
                            or type(target_position) is not int
                            or target_position >= source_position
                        ):
                            raise ValueError(
                                "Previous instruction target must be known to precede its source"
                            )
                    confidence = instance.get("endpoint_confidences", {})
                    if not all(
                        valid_score(
                            confidence.get(side), reference_policy()["endpoint_span_threshold"]
                        )
                        for side in ("head", "tail")
                    ):
                        raise ValueError("Unqualified reference endpoint confidence")
                    evidence = instance.get("evidence") or {}
                    for side, prefix in (("source_span", "from"), ("target_span", "to")):
                        span = evidence.get(side, {})
                        start, end = span.get("start"), span.get("end")
                        text = p[prefix + "_text"]
                        if (
                            type(start) is not int
                            or type(end) is not int
                            or not 0 <= start < end <= len(text)
                            or span.get("text") != text[start:end]
                        ):
                            raise ValueError(
                                "Reference endpoint is not grounded in its source quotation"
                            )
                    link = dict(
                        from_id=p["from_id"],
                        to_id=p["to_id"],
                        kind="references",
                        reference_type=instance["type"],
                        from_quote=p["from_text"],
                        to_quote=p["to_text"],
                        relation_confidence=None,
                        endpoint_confidences=confidence,
                        score_semantics="endpoint_spans_only",
                        from_char_start=p["from_offset"] + evidence["source_span"]["start"],
                        from_char_end=p["from_offset"] + evidence["source_span"]["end"],
                        to_char_start=p["to_offset"] + evidence["target_span"]["start"],
                        to_char_end=p["to_offset"] + evidence["target_span"]["end"],
                        origin=LAYOUT_REFERENCE_ORIGIN,
                        review_status="unreviewed",
                    )
                    # Published unreviewed: both endpoints and the competing target were validated above.
                    proposals.append(link)
                    links[
                        (
                            link["from_id"],
                            link["to_id"],
                            link["from_char_start"],
                            link["to_char_start"],
                        )
                    ] = link
                decisions.append(decision)
            offset += len(batch)
        except Exception as error:
            errors.append(
                dict(offset=offset, error_type=type(error).__name__, reason=str(error)[:200])
            )
            break
    status = "partial" if errors else knowledge.get("status", "complete")
    proposed_pairs = sum(d["status"] == "reference" for d in decisions)
    return dict(
        knowledge,
        status=status,
        source_relations=list(links.values()),
        document_relations=dict(
            schema=REFERENCE_SCHEMA,
            inference_policy=reference_policy(),
            status="partial" if errors else "complete" if pairs else "empty",
            candidate_search=search,
            errors=errors,
            metrics=dict(
                pairs=len(pairs),
                completed=len(decisions),
                proposed_pairs=proposed_pairs,
                unresolved_pairs=len(decisions) - proposed_pairs,
                missing_pairs=len(pairs) - len(decisions),
            ),
            quality_status="unavailable"
            if errors
            else "unreviewed_proposals"
            if proposals
            else "unresolved"
            if pairs
            else "empty",
            accepted_reference_relations=len(proposals),
            reference_proposals=proposals,
            decisions=decisions,
            reference_publication="published_unreviewed_after_validation",
            scope="direct_source_references_without_creating_entities",
        ),
    )


def extract_graph_entities(tree, request_model=None, contract=False):
    if len({l["chunk_id"] for l in tree["leaves"]}) != len(tree["leaves"]):
        raise ValueError("Duplicate entity source IDs")
    readable = [l for l in tree["leaves"] if l.get("text", "").strip()]
    excluded_layout = {l["chunk_id"] for l in readable if source_layout_excluded(l)}
    excluded = {l["chunk_id"] for l in readable if not source_text_eligible(l)}
    originals = {l["chunk_id"]: l["text"] for l in readable if l["chunk_id"] not in excluded}
    units = [dict(id=i, text=text) for i, text in originals.items()]
    batches = [units[i : i + ENTITY_SOURCE_BATCH_SIZE] for i in range(0, len(units), ENTITY_SOURCE_BATCH_SIZE)]
    if contract:
        # Each block goes with the clause it belongs to, and a request carries whole clauses; a page number is its
        # own group, so that it does not split the clause it sits in.
        kinds = {n["id"]: n.get("kind") for n in tree.get("nodes", [])}
        leaves = {l["chunk_id"]: l for l in readable}
        groups = {}
        for unit in units:
            node = leaves[unit["id"]].get("node_id")
            group = unit["id"] if not node or kinds.get(node) == "page_footer" else node
            groups.setdefault(group, []).append(dict(unit, group=group))
        batches = []
        for group in groups.values():
            for part in even_parts(group, ENTITY_SOURCE_BATCH_SIZE):
                if not batches or len(batches[-1]) + len(part) > ENTITY_SOURCE_BATCH_SIZE:
                    batches.append([])
                batches[-1].extend(part)
    entities = {}
    errors = []
    metrics = []
    completed = []
    for index, batch in enumerate(batches):
        sources = {u["id"]: u["text"] for u in batch}
        try:
            result = request_model(batch) if request_model else request_entities(batch, contract)
            if result.get("relations") or result.get("relation_proposals"):
                raise ValueError("NER-only extraction cannot accept semantic relation output")
            for item in result.get("entities", []):
                source = item.get("source_id")
                start, end = item.get("start"), item.get("end")
                if (
                    source not in sources
                    or not isinstance(start, int)
                    or isinstance(start, bool)
                    or not isinstance(end, int)
                    or isinstance(end, bool)
                    or not 0 <= start < end <= len(sources[source])
                    or item.get("name") != sources[source][start:end]
                    or item.get("entity_type") not in ENTITY_LABELS.values()
                    or not valid_score(
                        item.get("confidence"), float(os.getenv("GLINER_ENTITY_THRESHOLD", ".5"))
                    )
                ):
                    raise ValueError("Ungrounded entity mention")
            # The runtime must return a complete flat source response. Reject
            # duplicate/overlapping proposals rather than hiding them here.
            by_source = {}
            for item in result.get("entities", []):
                by_source.setdefault(item["source_id"], []).append(item)
            for mentions in by_source.values():
                ordered = sorted(mentions, key=lambda e: (e["start"], e["end"]))
                if any(a["end"] > b["start"] for a, b in zip(ordered, ordered[1:])):
                    raise ValueError(
                        "Duplicate or overlapping entity occurrences in flat NER response"
                    )
            # Validate the whole batch before accepting any proposal.
            for item in result.get("entities", []):
                key = mention_key(item)
                entities[key] = dict(
                    item,
                    key=key,
                    source_ids=[item["source_id"]],
                    origin="gliner_source_span",
                    review_status="unreviewed",
                )
            metrics.append(result.get("metrics", {}))
            completed.extend(u["id"] for u in batch)
        except Exception as error:
            errors.append(
                dict(
                    source_ids=list(sources),
                    error_type=type(error).__name__,
                    reason=str(error)[:200],
                )
            )
            # An unavailable runtime must not cause dozens of identical failing calls.
            if index == 0 and not entities:
                break
    if contract:
        # After every batch: the longer reading of a name is often in another batch than the cut one.
        entities = {
            mention_key(e): dict(e, key=mention_key(e))
            for e in complete_cut_names(list(entities.values()), originals)
        }
    mentioned = {e["source_id"] for e in entities.values()}
    coverage = dict(
        eligible_ids=[u["id"] for u in units],
        completed_ids=completed,
        without_entity_ids=[i for i in completed if i not in mentioned],
        excluded_ocr_ids=sorted(excluded),
        excluded_layout_ids=[],
        mention_excluded_ids=sorted(excluded_layout),
    )
    print(
        json.dumps(
            dict(
                event="gliner_coverage",
                eligible=len(units),
                completed=len(completed),
                without_entity=len(coverage["without_entity_ids"]),
                excluded_ocr=len(excluded),
                mention_excluded=len(excluded_layout),
            )
        ),
        flush=True,
    )
    return dict(
        model=MODEL_ID,
        provider="gliner",
        schema=CONTRACT_ENTITY_SCHEMA if contract else ENTITY_SCHEMA,
        extraction_mode="entities_only",
        status="partial"
        if errors and completed
        else "unavailable"
        if errors
        else "complete"
        if units
        else "empty",
        entities=list(entities.values()),
        relations=[],
        source_relations=[],
        errors=errors,
        metrics=metrics,
        relation_proposals=[],
        relation_reviews=[],
        source_count=len(units),
        source_coverage=coverage,
        validation_scope="source_region_spans_and_allowlist_not_semantic_accuracy",
    )


# ---------------------------------------------------------------------------
# Layout-grounded reference linker v7 (GLiNER2 label identification + exact
# label/number matching; numberless mentions become REFERENCES_UNCERTAIN).
# ---------------------------------------------------------------------------
LAYOUT_REFERENCE_SCHEMA = "gliner2-identified-entities-linked-v9"  # v9: citations of other works dropped
REFERENCE_PART_LABELS = [
    "number of a table, figure, equation or section",
    "label of a part or panel inside a figure or table",
]
REFERENCE_MENTION_LABELS = [
    "reference to a table",
    "reference to a figure",
    "reference to an equation or section",
    "reference to a footnote",
    "reference to an earlier step, instruction or passage",
]
REFERENCE_MENTION_THRESHOLD = 0.4
# A contract cites its own clauses in Vietnamese ("khoản 7 Điều 1 của Hợp Đồng này"): the English labels scored these
# 0.35-0.52 on the Quảng Ninh template (3 of 5 under the threshold), this label 0.47-0.85. The generic identifier reads
# the first number (khoản 7, not Điều 1), so a contract reads the Điều as its own field, and a law's Điều is not linked.
# The schema's owner field is not used: on the VMoot contract it read "law" for every reference without "của Hợp đồng
# này" (điều 4.4, mục 5.1, điều 10.8: 0 of 13 kept). A span is dropped only when classify_text calls it an annex (5 of
# 5 annexes at 0.99+, nothing else) or a law name is found in it at 0.6 (Luật Nhà ở 0.78; "Hợp Đồng này" stays under
# 0.6). The field still stays in the schema: without it the same spans lost their dieu reading. The Điều is read from
# dieu, then muc ("mục 4.1" of Điều 4), then a dotted khoan ("điều khoản 10.8"); a bare khoản has no Điều.
CONTRACT_LAYOUT_REFERENCE_SCHEMA = LAYOUT_REFERENCE_SCHEMA + "-contract-vi-v3"  # v3: dotted parts
CONTRACT_REFERENCE_LABEL = "dẫn chiếu tới Điều, khoản, điểm của chính hợp đồng này"
CONTRACT_REFERENCE_IDENTIFIER_SCHEMA = {
    "reference": [
        "khoan::str::số khoản",
        "dieu::str::số Điều",
        "owner::[contract|annex|law]::str::hợp đồng này, phụ lục, hay luật/nghị định",
        "muc::str::số mục",
    ]
}
def extract_json(model, text, structures, threshold):
    """model.extract_json with the legacy aggregate decoder: on gliner2.5 (records enabled) extract_json makes every
    str field required_one, so a reference with no "khoản" still got one invented."""
    schema = model.create_schema()
    for parent, fields in structures.items():
        builder = schema.structure(parent, mode=None)
        for spec in fields:
            name, dtype, choices, description = model._parse_field_spec(spec)
            builder.field(name, dtype=dtype, choices=choices, description=description)
    return model.extract(text, schema, threshold=threshold)


CONTRACT_REFERENCE_KINDS = [
    "điều, mục hoặc khoản của chính hợp đồng này",
    "điều của một luật hoặc nghị định",
    "một phụ lục",
]
CONTRACT_REFERENCE_LAW_NAME = "tên một luật, bộ luật hoặc nghị định cụ thể như Luật Đất đai"
REFERENCE_SELF_LABELS = ["table number", "figure number"]
SELF_LABEL_LAYOUTS = {"figure_caption", "caption", "table", "figure"}
KIND_LAYOUTS = {
    "table": {"table"},
    "figure": {"figure", "figure_caption"},
    "section": {"title"},
    "footnote": {"footnote"},
}
REFERENCE_IDENTIFIER_SCHEMA = {
    "identifier": [
        "kind::[table|figure|equation|section|step|footnote|clause|reference]::str::what kind of item the label names",
        "number::str::the number or code of the item, e.g. 3, 3a, IV, 5.2.3, (4), [12], *1",
    ]
}
# A bibliography citation names another publication; linked by number it landed on "VII. ACKNOWLEDGEMENTS" for "[7]"
# and on "1 Introduction" for "Grezes et al., 2025" (6 of 32 links on 10 arXiv/DENSO documents). GLiNER2 reads the
# span with its passage and drops it when it calls it a citation.
REFERENCE_TARGETS = [
    "points to a table, figure, equation, section, step or footnote of this same document",
    "cites another publication, paper or book by its number in the reference list or by author and year",
]
# Tuned on 16 hand-made spans + 3 papers: citations scored 0.89-0.97 as citations; own references, Vietnamese clause
# references included ("khoản 7 Điều 1 của Hợp Đồng này" 0.72, "Figure 1" in a real passage 0.74), at most 0.74.
REFERENCE_CITATION_CONFIDENCE = 0.8
REFERENCE_DIRECTIONS = {
    "earlier": "points back to something stated before it",
    "later": "points ahead to something that follows",
}
LABELLED_LAYOUTS = {
    "figure_caption",
    "caption",
    "table",
    "figure",
    "footnote",
    "formula",
    "equation",
}
SELF_LABEL_KINDS = {"step", "section", "clause"}
REFERENCE_DESCRIPTION_MARGIN = 0.03
CHECKED_LINK_METHODS = ("described_similarity",)
CJK_CHARACTER = re.compile(r"[぀-ヿ㐀-䶿一-鿿豈-﫿가-힯]")
FOOTNOTE_MARK = re.compile(r"(?<![\w)\]^*†‡])[*†‡]\s?(\d{1,2})(?!\d)")


def layout_reference_policy(contract=False):
    from .gliner_identity_classifier import MODEL_ID as model, REVISION

    return dict(
        model=model,
        revision=REVISION,
        schema=CONTRACT_LAYOUT_REFERENCE_SCHEMA if contract else LAYOUT_REFERENCE_SCHEMA,
        mention_labels=([CONTRACT_REFERENCE_LABEL] if contract else []) + REFERENCE_MENTION_LABELS,
        mention_threshold=REFERENCE_MENTION_THRESHOLD,
        self_labels=REFERENCE_SELF_LABELS,
        identifier_schema=REFERENCE_IDENTIFIER_SCHEMA,
        **(dict(clause_identifier_schema=CONTRACT_REFERENCE_IDENTIFIER_SCHEMA) if contract else {}),
        directions=REFERENCE_DIRECTIONS,
        targets=REFERENCE_TARGETS,
        part_labels=REFERENCE_PART_LABELS,
        linking="same_kind_and_number_else_bge_m3_closest_same_kind_in_reading_direction",
        description_margin=REFERENCE_DESCRIPTION_MARGIN,
    )


def cjk_aware_splitter(default):
    """Give every CJK character its own word while keeping Latin diacritics intact."""

    def split(text, lower=True):
        for token, start, end in default(text, lower):
            if not CJK_CHARACTER.search(token):
                yield token, start, end
                continue
            run = start
            for i in range(start, end):
                if CJK_CHARACTER.match(text[i]):
                    if run < i:
                        yield (text[run:i].lower() if lower else text[run:i]), run, i
                    yield text[i], i, i + 1
                    run = i + 1
            if run < end:
                yield (text[run:end].lower() if lower else text[run:end]), run, end

    return split


def infer_reference_entities(blocks, predictor=None, contract=False):
    """Runtime: GLiNER2 identifies reference expressions and item labels without linking."""
    from .gliner_identity_classifier import run_with_classifier

    if (
        not isinstance(blocks, list)
        or any(
            not isinstance(b, dict)
            or not isinstance(b.get("id"), str)
            or not isinstance(b.get("text"), str)
            for b in blocks
        )
        or len({b["id"] for b in blocks}) != len(blocks)
    ):
        raise ValueError("Invalid reference source blocks")
    policy = layout_reference_policy(contract)

    def read_spans(model):
        from .contract_clause_service import _number_value

        identities = {}
        clause_identities = {}
        clause_parts = {}
        spans = []

        def clause_identity(text):
            """[["clause", Điều number or None]], or None for an annex or a named law's Điều."""
            if text not in clause_identities:
                kind = model.classify_text(
                    text, {"kind": dict(labels=CONTRACT_REFERENCE_KINDS, cls_threshold=0.0)}, include_confidence=True
                )["kind"]["label"]
                law = model.extract_entities(text, [CONTRACT_REFERENCE_LAW_NAME], threshold=0.6)["entities"]
                if kind == CONTRACT_REFERENCE_KINDS[2] or law.get(CONTRACT_REFERENCE_LAW_NAME):
                    clause_identities[text] = None
                    return None
                rows = extract_json(model, text, CONTRACT_REFERENCE_IDENTIFIER_SCHEMA, threshold=0.3)
                row = next(iter(rows.get("reference") or []), {})
                khoan = str(row.get("khoan") or "")
                value = next(
                    (
                        v
                        for v in (
                            _number_value(str(raw or ""))
                            for raw in (row.get("dieu"), row.get("muc"), khoan if "." in khoan else None)
                        )
                        if v is not None
                    ),
                    None,
                )
                clause_identities[text] = [["clause", None if value is None else str(value)]]
                # The full dotted number the model read ("4.1" of "mục 4.1"), so the link can land on that passage.
                dotted = (
                    re.search(r"\d+(?:\.\d+)+", str(raw or ""))
                    for raw in (row.get("dieu"), row.get("muc"), khoan)
                )
                clause_parts[text] = next(
                    (m.group() for m in dotted if m and _number_value(m.group()) == value), None
                )
            return clause_identities[text]

        def identify(text):
            if text not in identities:
                found = []
                kind = None
                for row in extract_json(model, text, REFERENCE_IDENTIFIER_SCHEMA, threshold=0.3).get(
                    "identifier", []
                ):
                    kind = row.get("kind") or kind
                    number = (
                        str(row["number"]).strip("()[]*. ").upper() if row.get("number") else ""
                    )
                    if number:
                        found.append([kind, number])
                if len(found) > 1:
                    entities = model.extract_entities(
                        text, REFERENCE_PART_LABELS, threshold=0.3, include_spans=True
                    ).get("entities", {})
                    parts = [
                        (e["start"], e["end"]) for e in entities.get(REFERENCE_PART_LABELS[1], [])
                    ]
                    if parts:
                        items = [
                            set(re.findall(r"[0-9A-Z]+", e["text"].upper()))
                            for e in entities.get(REFERENCE_PART_LABELS[0], [])
                            if not any(a <= e["start"] and e["end"] <= b for a, b in parts)
                        ]
                        found = [f for f in found if any(f[1] in i for i in items)] or found[:1]
                identities[text] = found or [[kind, None]]
            return identities[text]

        for block in blocks:
            text = block["text"][:2000]
            seen = set()
            labels = policy["mention_labels"] + (
                REFERENCE_SELF_LABELS if block.get("layout") in SELF_LABEL_LAYOUTS else []
            )
            found = model.extract_entities(
                text,
                labels,
                threshold=REFERENCE_MENTION_THRESHOLD,
                include_spans=True,
                include_confidence=True,
            )
            # The contract label's spans go first, so the same span under an English label is not read again.
            for entity_type, rows in sorted(
                found.get("entities", {}).items(), key=lambda item: item[0] != CONTRACT_REFERENCE_LABEL
            ):
                role = "label" if entity_type in REFERENCE_SELF_LABELS else "reference"
                for span in rows:
                    key = (span.get("start"), span.get("end"))
                    if (
                        key in seen
                        or type(key[0]) is not int
                        or text[key[0] : key[1]] != span.get("text")
                    ):
                        continue
                    seen.add(key)
                    identifiers = (
                        clause_identity(span["text"])
                        if entity_type == CONTRACT_REFERENCE_LABEL
                        else identify(span["text"])
                    )
                    if identifiers is None:
                        continue
                    if role == "label":
                        kind = entity_type.split()[0]
                        identifiers = [[kind, n] for _, n in identifiers if n] or [[kind, None]]
                    item = dict(
                        block_id=block["id"],
                        start=key[0],
                        end=key[1],
                        text=span["text"],
                        kind=identifiers[0][0],
                        number=identifiers[0][1],
                        identifiers=identifiers,
                        confidence=float(span["confidence"]),
                        direction=None,
                        role=role,
                    )
                    if clause_parts.get(span["text"]):
                        item["part"] = clause_parts[span["text"]]
                    if role == "label":
                        spans.append(item)
                        continue
                    if item["kind"] != "footnote":
                        # "[7]", "Grezes et al., 2025" cite another publication, not part VII or the introduction.
                        # Papers reach here under the contract label too ("[7]" read as Điều 7).
                        target = model.classify_text(
                            "Reference: " + span["text"] + "\nPassage: " + text[:400],
                            {"target": dict(labels=REFERENCE_TARGETS, cls_threshold=0.0)},
                            include_confidence=True,
                        )["target"]
                        if (
                            target["label"] == REFERENCE_TARGETS[1]
                            and target["confidence"] >= REFERENCE_CITATION_CONFIDENCE
                        ):
                            continue
                    if not item["number"]:
                        raw = model.classify_text(
                            "Reference: " + span["text"] + "\nPassage: " + text[:400],
                            {
                                "direction": dict(
                                    labels=REFERENCE_DIRECTIONS,
                                    multi_label=True,
                                    class_act="softmax",
                                    cls_threshold=0.0,
                                    top_k=2,
                                )
                            },
                            include_confidence=True,
                        )
                        votes = (
                            raw["direction"]
                            if isinstance(raw["direction"], list)
                            else [raw["direction"]]
                        )
                        item["direction"] = max(votes, key=lambda v: v["confidence"])["label"]
                    spans.append(item)
        return dict(
            model=policy["model"],
            revision=policy["revision"],
            schema=policy["schema"],
            spans=spans,
        )

    if not blocks:
        return dict(
            model=policy["model"],
            revision=policy["revision"],
            schema=policy["schema"],
            spans=[],
        )

    def read_all(model):
        processor = getattr(model, "processor", None)
        default = getattr(processor, "word_splitter", None)
        if default is None:
            return read_spans(model)
        processor.word_splitter = cjk_aware_splitter(default)
        try:
            return read_spans(model)
        finally:
            processor.word_splitter = default

    return run_with_classifier(read_all, predictor)


def footnote_mark_spans(blocks):
    """Footnote marks as spans; a mark opening a non-table block makes it a footnote line."""
    return [
        dict(
            block_id=b["id"],
            start=m.start(),
            end=m.end(),
            text=m.group(),
            kind="footnote",
            number=m.group(1),
            identifiers=[["footnote", m.group(1)]],
            confidence=1.0,
            direction=None,
            role="reference",
        )
        for b in blocks
        if b.get("layout") not in ("formula", "equation")
        for m in FOOTNOTE_MARK.finditer(b["text"][:2000])
    ]


def _reference_link(span, target, label, method):
    return dict(
        from_id=span["block_id"],
        to_id=target,
        kind="references",
        reference_type="references_" + str(label["kind"] or "item"),
        from_quote=span["text"],
        to_quote=label["text"],
        from_char_start=span["start"],
        from_char_end=span["end"],
        to_char_start=label["start"],
        to_char_end=label["end"],
        link_method=method,
        relation_confidence=None,
        endpoint_confidences=dict(head=span["confidence"], tail=label["confidence"]),
        score_semantics="endpoint_spans_only",
        origin=LAYOUT_REFERENCE_ORIGIN,
        review_status="unreviewed",
        **({"cited_part": span["part"]} if span.get("part") else {}),
    )


def link_reference_entities(blocks, spans, embed=None):
    """Link numbered mentions by exact (kind, number) and numberless mentions via BGE-M3 similarity."""
    order = {b["id"]: i for i, b in enumerate(blocks)}
    layout = {b["id"]: b.get("layout") for b in blocks}
    texts = {b["id"]: b["text"][:2000] for b in blocks}
    by_block = {}
    for span in spans:
        by_block.setdefault(span["block_id"], []).append(span)
    registry = {}
    label_blocks = {}
    labelled = set()

    def register(span, block):
        registry.setdefault((span["kind"], span["number"]), []).append((block, span))
        label_blocks.setdefault(block, span)
        labelled.add(id(span))

    for block, items in by_block.items():
        items.sort(key=lambda s: s["start"])
        numbered = [s for s in items if s["number"] and s["kind"] != "footnote"]
        own = (
            [
                s
                for s in numbered
                if s["kind"] in ("table", "figure") or s["kind"] is None and s["start"] <= 3
            ]
            if layout[block] in SELF_LABEL_LAYOUTS
            else numbered
        )
        if layout[block] in LABELLED_LAYOUTS and own:
            closing = [s for s in own if s["end"] >= len(texts[block].rstrip()) - 3]
            register(
                closing[-1] if layout[block] in ("formula", "equation") and closing else own[0],
                block,
            )
        for span in numbered:
            if span["start"] <= 3 and span["kind"] in SELF_LABEL_KINDS and id(span) not in labelled:
                register(span, block)
        markers = [s for s in items if s["kind"] == "footnote" and s["number"]]
        if markers and markers[0]["start"] <= 3 and layout[block] not in ("table",):
            for span in markers:
                register(span, block)

    links = {}
    pending = []
    for span in spans:
        if id(span) in labelled or span.get("role") == "label":
            continue
        source = span["block_id"]
        position = order[source]
        if span["number"]:
            for kind, number in span.get("identifiers") or [[span["kind"], span["number"]]]:
                targets = [(b, s) for b, s in registry.get((kind, number), []) if b != source]
                if targets:
                    target, label = min(
                        targets, key=lambda t: (t[1]["start"] > 3, abs(order[t[0]] - position))
                    )
                    # The part keeps "mục 4.1" and "mục 4.3" apart until each lands on its passage.
                    links.setdefault(
                        (source, target, span.get("part")),
                        _reference_link(span, target, label, "identifier"),
                    )
            continue
        if layout[source] in SELF_LABEL_LAYOUTS:
            continue
        later = span.get("direction") == "later"
        owners = {
            **{
                b: dict(
                    kind=span["kind"],
                    text=texts[b][:120],
                    start=0,
                    end=min(len(texts[b]), 120),
                    confidence=None,
                )
                for b in order
                if layout[b] in KIND_LAYOUTS.get(span["kind"], ())
            },
            **label_blocks,
        }
        same_kind = [(b, s) for b, s in owners.items() if s["kind"] == span["kind"] and b != source]
        candidates = [
            (b, s) for b, s in same_kind if (order[b] > position if later else order[b] < position)
        ] or [
            (b, s) for b, s in same_kind if (order[b] < position if later else order[b] > position)
        ]
        if candidates:
            pending.append((span, candidates))

    if pending:
        wanted = list(
            dict.fromkeys(
                [s["text"] for s, _ in pending] + [texts[b][:200] for _, c in pending for b, _ in c]
            )
        )
        vectors = dict(zip(wanted, embed(wanted)))
        for span, candidates in pending:
            query = vectors[span["text"]]
            position = order[span["block_id"]]
            score = {
                b: sum(x * y for x, y in zip(query, vectors[texts[b][:200]])) for b, _ in candidates
            }
            best = max(score.values())
            target, label = min(
                ((b, s) for b, s in candidates if score[b] >= best - REFERENCE_DESCRIPTION_MARGIN),
                key=lambda t: abs(order[t[0]] - position),
            )
            links.setdefault(
                (span["block_id"], target),
                _reference_link(span, target, label, "described_similarity"),
            )
    return list(links.values()), len(registry)


def request_reference_entities(blocks, contract=False):
    policy = layout_reference_policy(contract)
    result = _request_runtime(
        "gliner2_references",
        dict(blocks=blocks, contract=contract),
        expected_model=policy["model"],
        timeout=(5, 600),
    )
    if (
        result.get("schema") != policy["schema"]
        or result.get("revision") != policy["revision"]
        or not isinstance(result.get("spans"), list)
    ):
        raise ValueError(
            "Invalid reference entity response; restart A3 to load the reference linker"
        )
    return result


def enrich_layout_references(tree, knowledge, request_model=None, embedding=None, clauses=False):
    """Run v7 GLiNER2 label-matching reference linking while preserving clause references of passage_reference_service.
    clauses: a contract's clause references ("Section 19") are linked here too, as in MultiModelAndExtract."""
    leaves = [
        l for l in tree["leaves"] if source_text_eligible(l) and not source_layout_excluded(l)
    ]
    leaves.sort(
        key=lambda l: (
            type(l.get("reading_document_position")) is not int,
            l.get("reading_document_position") or 0,
        )
    )
    blocks = [dict(id=l["chunk_id"], text=l["text"], layout=l.get("layout_type")) for l in leaves]
    kept = [
        r
        for r in knowledge.get("source_relations", [])
        if r.get("origin") != LAYOUT_REFERENCE_ORIGIN
    ]
    policy = layout_reference_policy(clauses)
    report = dict(
        schema=policy["schema"],
        inference_policy=policy,
        accepted_reference_relations=0,
        reference_publication="published_unreviewed_after_validation",
        scope="direct_source_references_without_creating_entities",
    )
    marks = footnote_mark_spans(blocks)
    # A contract's clause headings are the targets of "Điều 8" / "Section 19": GLiNER2 reads references, not the heading
    # that owns a number, so the number GLiNER relex already found for each clause (contract_clause_service) labels the
    # block the clause starts with, under both kinds a model may give the reference.
    from .contract_clause_service import _number_value

    clause_labels = []
    clause_blocks = {}
    texts = {b["id"]: b["text"] for b in blocks}
    for clause in (tree.get("contract_clauses") or {}).get("clauses", []) if clauses else []:
        # The clause service stores the heading's words ("Điều 8"); a reference reads the number alone ("8").
        value = _number_value(str(clause.get("number") or ""))
        number = str(value) if value is not None else ""
        first = next((i for i in clause.get("source_ids", []) if i in texts), None)
        if number and first:
            clause_blocks[first] = [i for i in clause["source_ids"] if i in texts]
            end = min(len(texts[first]), 120)
            clause_labels += [
                dict(block_id=first, start=0, end=end, text=texts[first][:end], kind=kind, number=number,
                     identifiers=[[kind, number]], confidence=None, direction=None, role="label")
                for kind in ("clause", "section")
            ]
    if clauses:
        report["clause_labels"] = len(clause_labels) // 2
    has_layout_targets = bool(marks) or any(
        b.get("layout") in {"table", "figure", "figure_caption", "table_caption", "footnote"}
        for b in blocks
    )
    if not blocks or (request_model is None and not has_layout_targets and not clauses):
        return dict(
            knowledge,
            source_relations=kept,
            document_relations=dict(
                report,
                status="empty",
                metrics=dict(pairs=0, spans=0, labels=0),
                reference_proposals=[],
            ),
        )
    if embedding is None:
        from .contract_pipeline_service import _BgeM3Embedding

        embedding = _BgeM3Embedding.embed_batch
    result = request_model(blocks) if request_model else request_reference_entities(blocks, clauses)
    taken = {(m["block_id"], m["start"]) for m in marks}
    model_spans = [
        x
        for x in result["spans"]
        if not (
            x["kind"] == "footnote"
            and any((x["block_id"], p) in taken for p in range(x["start"] - 1, x["end"]))
        )
    ]
    proposals, labels = link_reference_entities(blocks, model_spans + marks + clause_labels, embedding)
    # "mục 4.1" reached the heading of Điều IV; move it to the passage of that Điều opening with "4.1", if there is one.
    landed = {}
    for link in proposals:
        part = link.pop("cited_part", None)
        target = next(
            (
                i
                for i in clause_blocks.get(link["to_id"], [])
                if part and re.match(r"\s*" + re.escape(part) + r"(?![\d.]*\d)", texts[i])
            ),
            None,
        )
        if target and target != link["from_id"]:
            end = min(len(texts[target]), 120)
            link.update(to_id=target, to_quote=texts[target][:end], to_char_start=0, to_char_end=end)
        landed.setdefault((link["from_id"], link["to_id"]), link)
    proposals = list(landed.values())
    return dict(
        knowledge,
        source_relations=kept + proposals,
        document_relations=dict(
            report,
            status="complete",
            accepted_reference_relations=len(proposals),
            metrics=dict(pairs=len(proposals), spans=len(result["spans"]), labels=labels),
            reference_proposals=proposals,
        ),
    )
