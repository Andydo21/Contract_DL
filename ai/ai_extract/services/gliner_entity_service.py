"""Source-region NER (GLiNER2) and layout-grounded reference linking."""

import gc
import hashlib
import json
import math
import os
import re
import time

from .gliner_identity_classifier import MODEL_ID as GLINER2_MODEL_ID  # noqa: E402

# Each task takes the model that measured best on the same text and labels (evidence/legal_entities/README.md):
# one GLiNER2 model, gliner2-multi-v1, reads clause numbers (contract_clause_service), names and references.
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
CONTRACT_ENTITY_SCHEMA = "source-entities-only-contract-v38-gliner2-multi"
# Contracts are read by gliner2.5-multi-v1 (boundary model, any span length) with these short labels and no decoys.
# On the VMoot contract 2.5 returned whole phrases
# GLiNER2 could not (HỢP ĐỒNG MUA BÁN PHẦN VỐN GÓP, Thành phố Hồ Chí Minh, Thư chào mời đầu tư) and every percentage
# (10%, 8%/năm, 90%), but none of its four dates (16/4/2022, 07/9/2010, ...), even under a label of their own, which
# GLiNER2 reads. Decoys made 2.5 worse (90% and Phụ lục 3 lost); examples are not from the test contracts, as 2.5
# copies them.
# shortcut: the gliner2.5 notes above were measured on gliner2.5; since 2026-12-14 one model, gliner2-multi-v1, reads
# names, clause numbers and references (scratch/entity-eval/three_models*.py: names F1 .88 vs .92 with 2.5).
GLINER25_MODEL_PATH = "runtime/models/gliner2-multi-v1"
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
# A contract keeps only names of people and organizations; numbered things are clauses and parts (on request).
CONTRACT_GLINER25_LABELS = {
    "tên công ty": "tên riêng của một doanh nghiệp, kể cả tên nước ngoài viết liền, ví dụ Công ty TNHH Minh Phát, Tập đoàn Vingroup, Grab, Samsung Electronics",
    "tên ngân hàng": "tên riêng của một ngân hàng, ví dụ Ngân hàng TMCP Á Châu, Vietcombank, HSBC",
    "tên cơ quan hoặc tổ chức": "tên riêng của một cơ quan nhà nước hay tổ chức cụ thể, ví dụ Bộ Tài chính, Sở Tài nguyên và Môi trường tỉnh Bình Dương, Trung tâm Trọng tài Thương mại Hà Nội",
    "tên văn bản pháp luật": "tên riêng của một bộ luật, luật, nghị định hoặc thông tư cụ thể, ví dụ Bộ luật Dân sự, Luật Thương mại, Nghị định 123/2015/NĐ-CP",
    "họ tên người": "họ và tên của một người, ví dụ Nguyễn Văn An, Trần Thị Bình",
}
CONTRACT_BLOCKS_PER_READ = 8
CONTRACT_ENTITY_THRESHOLD = 0.5
CONTRACT_CHUNK_WORDS = 384
# Default max_width=8 cuts Vietnamese company names and law citations (9-12 tokens); SpanMarkerV0 has no width weights.
CONTRACT_ENTITY_MAX_WIDTH = 16
# The labels whose spans are kept (validate_mentions); a decoy's spans are dropped.
ENTITY_LABELS = dict.fromkeys(
    ENTITY_DETECTION_LABELS[:-4]
    + list(CONTRACT_GLINER25_LABELS),
    "ENTITY",
)


# ========================================================================================
# DÙNG CHUNG: khối chữ nào được dùng
# ========================================================================================


# Được gọi bởi: source_retrieval_eligible, extract_graph_entities, enrich_layout_references,
#   document_graph_service._mention_edges
def source_layout_excluded(leaf):
    """Khối này là đầu trang, chân trang nên không tạo liên kết nhắc tới.

    Suppress MENTIONS only; page headers/footers remain NER and embedding sources."""
    from .document_structure_service import normalize_layout

    return normalize_layout(leaf.get("layout_type")) in {"page_header", "page_footer"}


# Được gọi bởi: source_retrieval_eligible, extract_graph_entities, enrich_layout_references
def source_text_eligible(leaf):
    """Khối này có phải chữ gốc dùng được không.

    Select real source text by provenance, never by its words or name shape."""
    meta = leaf.get("structure_metadata") or {}
    return (
        bool(leaf.get("text", "").strip())
        and meta.get("ocr_status") not in {"skipped", "failed", "rejected", "empty", "unresolved"}
        and meta.get("text_source") != "visual_display_label"
        and not meta.get("display_only")
        and meta.get("visual_ocr_status") != "failed"
    )


# Được gọi bởi: contract_pipeline_service._leaves_to_index,
#   contract_pipeline_service.prune_old_run_points, document_graph_service.infer_related_passages
def source_retrieval_eligible(leaf):
    """Đoạn này có được đưa vào tìm kiếm không.

    Page furniture stays searchable, including older trees with its legacy exclusion flag."""
    return source_text_eligible(leaf) and (
        not leaf.get("retrieval_excluded") or source_layout_excluded(leaf)
    )


# ========================================================================================
# DÙNG CHUNG: nạp, giữ và gỡ mô hình GLiNER2
# ========================================================================================


# Được gọi bởi: infer_entities, contract_clause_service.infer_contract_clauses
class Gliner2Spans:
    """Bọc mô hình GLiNER2 để mọi nơi gọi theo cùng một kiểu.

    GLiNER2 answering GLiNER's flat-NER call, so callers keep reading spans the same way."""

    def __init__(self, model):
        """Bọc mô hình GLiNER2 để gọi theo một kiểu chung."""
        self.model = model
        self.device = getattr(model, "device", "cuda")

    # Được gọi bởi: infer_entities, contract_clause_service._read_spans
    def inference(self, texts, labels, threshold, **_):
        """Tìm thực thể trong từng văn bản, bỏ các cụm chồng lên nhau."""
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


# Được gọi bởi: infer_entities
class ContractSpans:
    """Bọc mô hình đọc thực thể hợp đồng, có bộ nhãn và cách xử lý cụm chồng nhau riêng.

    Contract NER by gliner2.5 with its own labels and overlap policy; overlaps across windows are settled by
    flat_source_entities."""

    batch = CONTRACT_BLOCKS_PER_READ

    def __init__(self, gliner25):
        """Bọc mô hình đọc thực thể hợp đồng để gọi theo một kiểu chung."""
        self.model = gliner25
        self.device = getattr(gliner25, "device", "cuda")

    # Được gọi bởi: infer_entities
    def inference(self, texts, labels, threshold, **_):
        """Đọc nhiều khối liền nhau cùng lúc để tên không bị cắt, rồi chia kết quả về từng khối."""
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
        return [sorted(spans, key=lambda s: s["start"]) for spans in results]


_gliner25 = None


# Được gọi bởi: infer_entities, contract_clause_service.infer_contract_clauses,
#   gliner_identity_classifier.run_with_classifier
def run_with_gliner25(operation):
    """Chạy một việc với mô hình GLiNER2.5, giữ mô hình trong GPU cho lần sau.

    Run operation with gliner2.5, kept loaded between requests like GLiNER2 (reloading it cost about 25 s per
    64-block batch); release_classifier() frees both when the GPU runs short."""
    import contextlib
    import torch
    from .inference_runtime_service import MODEL_BYTES, make_room

    global _gliner25
    cpu = os.getenv("GLINER2_DEVICE", "cuda") == "cpu"
    if not cpu and _gliner25 is None:
        make_room("gliner25", MODEL_BYTES)
    if _gliner25 is None:
        from gliner2 import AutoExtractor

        _gliner25 = AutoExtractor.from_pretrained(
            os.getenv("GLINER25_MODEL_PATH", GLINER25_MODEL_PATH),
            map_location="cpu" if cpu else "cuda",
            local_files_only=True,
        ).eval()
        _gliner25.max_width = CONTRACT_ENTITY_MAX_WIDTH
        if getattr(_gliner25, "config", None) is not None:
            _gliner25.config.max_width = CONTRACT_ENTITY_MAX_WIDTH
        span_layer = getattr(getattr(_gliner25, "span_rep", None), "span_rep_layer", None)
        if span_layer is not None and hasattr(span_layer, "max_width"):
            span_layer.max_width = CONTRACT_ENTITY_MAX_WIDTH
    precision = contextlib.nullcontext() if cpu else torch.autocast("cuda", dtype=torch.float16)
    with torch.inference_mode(), precision:
        return operation(_gliner25)


# Được gọi bởi: unload, gliner_identity_classifier.release_classifier
def release_gliner25():
    """Gỡ mô hình khỏi bộ nhớ GPU."""
    global _gliner25
    if _gliner25 is None:
        return
    _gliner25 = None
    gc.collect()
    import torch

    if torch.cuda.is_available():
        torch.cuda.empty_cache()


# Được gọi bởi: inference_service.with_surya, inference_service.release_idle_models
def unload():
    """Gỡ GLiNER2 khỏi bộ nhớ.

    Release the resident GLiNER2 model (gliner2-multi-v1)."""
    release_gliner25()
    return dict(model=MODEL_ID, loaded=False)


# ========================================================================================
# LUỒNG 1a: tìm thực thể, phần chạy trên máy GPU
# cắt cửa sổ -> mô hình đọc -> kiểm tra khớp chữ gốc -> bỏ chồng nhau
# ========================================================================================


# Được gọi bởi: validate_mentions, _check_entity_batch,
#   gliner_identity_classifier.decision_supported
def valid_score(value, threshold):
    """Điểm tin cậy có hợp lệ và đạt ngưỡng không."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and threshold <= value <= 1
    )


# Được gọi bởi: infer_entities, contract_clause_service.find_clause_numbers
def text_windows(text, words_per_window=160, overlap=24):
    """Cắt văn bản dài thành các cửa sổ chồng lên nhau.

    Keep exact character offsets; overlap protects entities at window boundaries."""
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


# Được gọi bởi: infer_entities, _read_entity_batches, extract_graph_entities
def mention_key(item):
    """Mã nhận diện một lần nhắc tới thực thể, theo vị trí và loại."""
    return hashlib.sha256(
        json.dumps(
            [item["source_id"], item["start"], item["end"], item["entity_type"]], ensure_ascii=False
        ).encode()
    ).hexdigest()


# Được gọi bởi: infer_entities, _clause_batches
def even_parts(items, most):
    """Chia danh sách thành các phần gần bằng nhau.

    items cut into the fewest parts of at most `most`, all of about the same size: 42 blocks give 21 + 21, not
    32 + 10, so that no block is read with almost nothing around it."""
    count = -(-len(items) // most)
    size = -(-len(items) // count) if items else 0
    return [items[i : i + size] for i in range(0, len(items), size)] if items else []


# Được gọi bởi: infer_entities
def validate_mentions(text, mentions, threshold=0.65):
    """Chỉ giữ thực thể khớp đúng chữ trong văn bản gốc.

    A label/score never substitutes for an exact source span."""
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


# Được gọi bởi: infer_entities
def flat_source_entities(items):
    """Bỏ các thực thể chồng nhau, giữ cái có điểm cao hơn.

    Apply GLiNER's confidence-first flat decoding across window boundaries.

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


# Được gọi bởi: inference_views.gliner_entities
def infer_entities(units, predictor=None, *, contract=False):
    """Chạy mô hình trên máy GPU để tìm thực thể, chia văn bản dài thành từng cửa sổ."""
    started = time.perf_counter()
    threshold = CONTRACT_ENTITY_THRESHOLD if contract else float(os.getenv("GLINER_ENTITY_THRESHOLD", ".5"))
    if not 0 <= threshold <= 1:
        raise ValueError("Invalid extraction threshold")
    pending = [
        (unit["id"], text, offset)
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
        if isinstance(predictor, ContractSpans):
            # A contract is read clause by clause (the unit's group, set from the structure): read in fixed runs of
            # blocks, "ÔNG PHAN VĂN Y" came out whole among the parties' introduction and cut among the signatures.
            group_of = {u["id"]: u.get("group") for u in units}
            groups = {}
            for item in pending:
                groups.setdefault(group_of[item[0]], []).append(item)
            reads = [part for group in groups.values() for part in even_parts(group, predictor.batch)]
        else:
            reads = [pending[i : i + 8] for i in range(0, len(pending), 8)]
        done = 0
        for batch in reads:
            done += len(batch)
            # ContractSpans reads its own gliner2.5 labels; the labels here are GLiNER2's for laws.
            predictions = predictor.inference(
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
            for (source, text, offset), mentions in zip(batch, predictions):
                for mention in validate_mentions(text, mentions, threshold):
                    start, end = offset + mention["start"], offset + mention["end"]
                    key = (source, start, end, mention["entity_type"])
                    # Overlapping windows read a name twice; the higher confidence wins.
                    if key in entities and mention["score"] <= entities[key]["confidence"]:
                        continue
                    entities[key] = dict(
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


# ========================================================================================
# LUỒNG 1b: tìm thực thể, phần chạy ở web
# gửi từng lô sang máy GPU -> kiểm tra kết quả -> sửa tên bị đọc thiếu
# ========================================================================================


# Được gọi bởi: request_entities, request_reference_entities
def _request_runtime(route, payload, timeout=600, *, expected_model=MODEL_ID):
    """Gọi một API của máy GPU và kiểm tra đúng mô hình."""
    import requests
    from django.conf import settings
    from .layout_extractor import NGROK_HEADERS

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


# Được gọi bởi: _read_entity_batches
def request_entities(units, contract=False):
    """Nhờ máy GPU tìm thực thể và kiểm tra đúng phiên bản nhãn."""
    result = _request_runtime(
    # [TRÍCH XUẤT HỢP ĐỒNG 52] gửi các đoạn văn sang máy GPU. MỞ TỆP views/inference_views.py, hàm gliner_entities
        "gliner_entities", dict(units=units, contract=contract), timeout=(5, None),
        expected_model=MODEL_ID,
    )
    if result.get("provider") != "gliner":
        raise ValueError("Invalid entity provider")
    if result.get("entity_schema") != (CONTRACT_ENTITY_SCHEMA if contract else ENTITY_SCHEMA):
        raise ValueError("GLiNER runtime is outdated; restart AI Extract to load the entity schema")
    if result.get("extraction_mode") != "entities_only" or result.get("relations") != []:
        raise ValueError("Source extraction must return entities only, without semantic relations")
    return result


# Được gọi bởi: _read_entity_batches
def _check_entity_batch(result, sources, contract):
    """Kiểm tra kết quả thực thể từ máy GPU.

    Raise ValueError unless the runtime answer is flat, grounded in the sources and scored."""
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
                item.get("confidence"),
                CONTRACT_ENTITY_THRESHOLD if contract else float(os.getenv("GLINER_ENTITY_THRESHOLD", ".5")),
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


# Được gọi bởi: extract_graph_entities
def complete_cut_names(items, texts):
    """Sửa tên bị đọc thiếu, dựa vào chỗ khác đọc đủ tên đó.

    A mention the model read shorter than it read the same name elsewhere in the document is given that reading:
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


# Được gọi bởi: extract_graph_entities
def _clause_batches(units, tree, readable, size):
    """Chia các đoạn của hợp đồng thành lô mà không cắt đôi điều khoản.

    Each block goes with the clause it belongs to, and a request carries whole clauses; a page number is its
    own group, so that it does not split the clause it sits in."""
    kinds = {n["id"]: n.get("kind") for n in tree.get("nodes", [])}
    node_of = {l["chunk_id"]: l.get("node_id") for l in readable}
    groups = {}
    for unit in units:
        node = node_of[unit["id"]]
        group = unit["id"] if not node or kinds.get(node) == "page_footer" else node
        groups.setdefault(group, []).append(dict(unit, group=group))
    batches = []
    for group in groups.values():
        for part in even_parts(group, size):
            if not batches or len(batches[-1]) + len(part) > size:
                batches.append([])
            batches[-1].extend(part)
    return batches


# Được gọi bởi: extract_graph_entities
def _read_entity_batches(batches, request_model, contract):
    """Hỏi GLiNER2 từng lô; trả về (thực thể, mã đoạn đã đọc, lỗi, số liệu). Lô lỗi thì bỏ qua, đọc tiếp lô sau."""
    entities, completed, errors, metrics = {}, [], [], []
    for index, batch in enumerate(batches):
        sources = {u["id"]: u["text"] for u in batch}
        try:
            result = request_model(batch) if request_model else request_entities(batch, contract)
            # [TRÍCH XUẤT HỢP ĐỒNG 51] hỏi máy GPU một lô (request_entities)
            # Validate the whole batch before accepting any proposal.
            _check_entity_batch(result, sources, contract)
            for item in result.get("entities", []):
                key = mention_key(item)
                entities[key] = dict(
                    item,
                    key=key,
                    source_ids=[item["source_id"]],
                    origin=item.get("origin", "gliner_source_span"),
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
    return list(entities.values()), completed, errors, metrics


# Được gọi bởi: layout_service._stage_entities
def extract_graph_entities(tree, request_model=None, contract=False):
    """Tìm thực thể trong toàn tài liệu, theo từng lô đoạn văn."""
    if len({l["chunk_id"] for l in tree["leaves"]}) != len(tree["leaves"]):
        raise ValueError("Duplicate entity source IDs")
    readable = [l for l in tree["leaves"] if l.get("text", "").strip()]
    excluded_layout = sorted({l["chunk_id"] for l in readable if source_layout_excluded(l)})
    excluded = sorted({l["chunk_id"] for l in readable if not source_text_eligible(l)})
    originals = {l["chunk_id"]: l["text"] for l in readable if source_text_eligible(l)}
    units = [dict(id=i, text=text) for i, text in originals.items()]
    size = ENTITY_SOURCE_BATCH_SIZE
    batches = (
        _clause_batches(units, tree, readable, size)
        if contract
        else [units[i : i + size] for i in range(0, len(units), size)]
    )
    entities, completed, errors, metrics = _read_entity_batches(batches, request_model, contract)
    # [TRÍCH XUẤT HỢP ĐỒNG 50] đọc từng lô đoạn văn
    if contract:
        # After every batch: the longer reading of a name is often in another batch than the cut one.
        entities = complete_cut_names(entities, originals)
        entities = list({mention_key(e): dict(e, key=mention_key(e)) for e in entities}.values())
    mentioned = {e["source_id"] for e in entities}
    without_entity = [i for i in completed if i not in mentioned]
    print(
        json.dumps(
            dict(
                event="gliner_coverage",
                eligible=len(units),
                completed=len(completed),
                without_entity=len(without_entity),
                excluded_ocr=len(excluded),
                mention_excluded=len(excluded_layout),
            )
        ),
        flush=True,
    )
    if errors:
        status = "partial" if completed else "unavailable"
    else:
        status = "complete" if units else "empty"
    return dict(
        model=MODEL_ID,
        provider="gliner",
        schema=CONTRACT_ENTITY_SCHEMA if contract else ENTITY_SCHEMA,
        extraction_mode="entities_only",
        status=status,
        entities=entities,
        relations=[],
        source_relations=[],
        errors=errors,
        metrics=metrics,
        relation_proposals=[],
        relation_reviews=[],
        source_count=len(units),
        source_coverage=dict(
            eligible_ids=[u["id"] for u in units],
            completed_ids=completed,
            without_entity_ids=without_entity,
            excluded_ocr_ids=excluded,
            excluded_layout_ids=[],
            mention_excluded_ids=excluded_layout,
        ),
        validation_scope="source_region_spans_and_allowlist_not_semantic_accuracy",
    )


# ========================================================================================
# LUỒNG 2a: nối tham chiếu tới bảng, hình, mục, phần chạy trên máy GPU
# tìm cụm tham chiếu và nhãn ("Bảng 3") trong từng khối
# ========================================================================================


# Its own origin: clause references (passage_reference_service) use gliner2_described_relation, and each linker
# replaces only the links it made itself.
LAYOUT_REFERENCE_ORIGIN = "gliner2_layout_reference"
LAYOUT_REFERENCE_SCHEMA = "gliner2-identified-entities-linked-v10-mmae"  # aligned with MultiModelAndExtract
# A contract's references ("mục 4.1", "điều 10.8", "Điều 5") are read by gliner2-multi-v1, MultiModelAndExtract's model,
# with the Vietnamese cross-reference label of passage_reference_service.LAW_MENTION_LABEL: it read 5 of 6 such
# references of contract 1000312, gliner2.5 none with any label (scratch/entity-eval/ref_model_probe.py).
CONTRACT_LAYOUT_REFERENCE_SCHEMA = LAYOUT_REFERENCE_SCHEMA + "-contract-gliner2-multi-v4"
# In a long definitions passage the label scored "mục 5.1" 0.29, "mục 4.1" 0.25, "điều 4.4" 0.38 (contract 1000312,
# scratch/entity-eval/ref_block_probe.py); a numberless span (a defined term) is dropped, so the label's floor is lower.
# shortcut: tuned on one contract; measure on more contracts before trusting it.
CONTRACT_REFERENCE_THRESHOLD = 0.25
CONTRACT_REFERENCE_LABELS = ["điều khoản hoặc mục được dẫn chiếu"]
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


# Được gọi bởi: _reference_span
def extract_json(model, text, structures, threshold):
    """Cho GLiNER2 trả kết quả dạng JSON mà không bịa trường bị thiếu.

    model.extract_json with the legacy aggregate decoder: on gliner2.5 (records enabled) extract_json makes every
    str field required_one, so a reference with no "khoản" still got one invented."""
    schema = model.create_schema()
    for parent, fields in structures.items():
        builder = schema.structure(parent, mode=None)
        for spec in fields:
            name, dtype, choices, description = model._parse_field_spec(spec)
            builder.field(name, dtype=dtype, choices=choices, description=description)
    return model.extract(text, schema, threshold=threshold)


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


# Được gọi bởi: infer_reference_entities, request_reference_entities, enrich_layout_references
def layout_reference_policy(contract=False):
    """Cấu hình nhãn và ngưỡng dùng để tìm tham chiếu bảng, hình, mục."""
    from .gliner_identity_classifier import MODEL_ID as model, REVISION

    return dict(
        model=model,
        revision=REVISION,
        schema=CONTRACT_LAYOUT_REFERENCE_SCHEMA if contract else LAYOUT_REFERENCE_SCHEMA,
        mention_labels=REFERENCE_MENTION_LABELS + (CONTRACT_REFERENCE_LABELS if contract else []),
        contract_mention_threshold=CONTRACT_REFERENCE_THRESHOLD if contract else None,
        mention_threshold=REFERENCE_MENTION_THRESHOLD,
        self_labels=REFERENCE_SELF_LABELS,
        identifier_schema=REFERENCE_IDENTIFIER_SCHEMA,
        directions=REFERENCE_DIRECTIONS,
        part_labels=REFERENCE_PART_LABELS,
        linking="same_kind_and_number_else_bge_m3_closest_same_kind_in_reading_direction",
        description_margin=REFERENCE_DESCRIPTION_MARGIN,
    )


# Được gọi bởi: infer_reference_entities
def cjk_aware_splitter(default):
    """Tách từng chữ Trung, Nhật, Hàn thành một từ.

    Give every CJK character its own word while keeping Latin diacritics intact."""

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


# Được gọi bởi: _read_reference_spans
def _reference_span(model, block, span, entity_type, identities, contract):
    """Tạo bản ghi cho một cụm tham chiếu; không phải tham chiếu thì trả None.

    The stored record of one span GLiNER2 found, or None when it is no reference."""
    text = span["text"]
    if text not in identities:  # the same words are identified once per request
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
    identifiers = identities[text]
    role = "label" if entity_type in REFERENCE_SELF_LABELS else "reference"
    if role == "label":
        kind = entity_type.split()[0]
        identifiers = [[kind, n] for _, n in identifiers if n] or [[kind, None]]
    item = dict(
        block_id=block["id"],
        start=span["start"],
        end=span["end"],
        text=span["text"],
        kind=identifiers[0][0],
        number=identifiers[0][1],
        identifiers=identifiers,
        confidence=float(span["confidence"]),
        direction=None,
        role=role,
    )
    if role == "label":
        return item
    if not item["number"] and (
        entity_type in CONTRACT_REFERENCE_LABELS or item["confidence"] < REFERENCE_MENTION_THRESHOLD
    ):
        # The contract label also takes defined terms ("Giá Mua"); below MMAE's 0.4 only a numbered
        # span counts ("mục 5.1" scored 0.29 as "reference to an earlier ... passage").
        return None
    if (
        entity_type in CONTRACT_REFERENCE_LABELS
        and item["number"]
        and item["kind"] not in {"table", "figure", "equation", "footnote"}
    ):
        # The label names an Điều/khoản, so it cites a clause also when GLiNER2 gave no kind
        # ("điều khoản 10.8", OCR's "Diều 6"); other labels keep their kind ("Phụ lục 4" is no clause).
        item["kind"] = "clause"
        item["identifiers"] = identifiers = [["clause", n] for _, n in identifiers if n]
    if contract and item["number"] and "." in item["number"]:
        # "mục 4.1" cites Điều 4 (the clause label) and its passage 4.1 (enrich_layout_references).
        article = item["number"].split(".")[0]
        item.update(part=item["number"], number=article,
                    identifiers=[[k, article] for k, n in identifiers if n])
    if not item["number"]:
        raw = model.classify_text(
            "Reference: " + span["text"] + "\nPassage: " + block["text"][:400],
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
    return item


# Được gọi bởi: infer_reference_entities
def _read_reference_spans(model, blocks, policy, contract):
    """Dùng GLiNER2 tìm các cụm tham chiếu trong từng khối."""
    identities = {}
    spans = []
    for block in blocks:
        text = block["text"][:2000]
        seen = set()
        labels = policy["mention_labels"] + (
            REFERENCE_SELF_LABELS if block.get("layout") in SELF_LABEL_LAYOUTS else []
        )
        found = model.extract_entities(
            text,
            labels,
            threshold=CONTRACT_REFERENCE_THRESHOLD if contract else REFERENCE_MENTION_THRESHOLD,
            include_spans=True,
            include_confidence=True,
        )
        for entity_type, rows in found.get("entities", {}).items():
            floor = CONTRACT_REFERENCE_THRESHOLD if contract else REFERENCE_MENTION_THRESHOLD
            for span in rows:
                key = (span.get("start"), span.get("end"))
                if (
                    span.get("confidence", 1.0) < floor
                    or key in seen
                    or type(key[0]) is not int
                    or text[key[0] : key[1]] != span.get("text")
                ):
                    continue
                seen.add(key)
                item = _reference_span(model, block, span, entity_type, identities, contract)
                if item:
                    spans.append(item)
    return dict(
        model=policy["model"],
        revision=policy["revision"],
        schema=policy["schema"],
        spans=spans,
    )


# Được gọi bởi: inference_views.gliner2_references
def infer_reference_entities(blocks, predictor=None, contract=False):
    """Phần chạy trên máy GPU: tìm cụm tham chiếu và nhãn của bảng, hình.

    Runtime: GLiNER2 identifies reference expressions and item labels without linking."""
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

    if not blocks:
        return dict(
            model=policy["model"],
            revision=policy["revision"],
            schema=policy["schema"],
            spans=[],
        )

    def read(model):
        processor = getattr(model, "processor", None)
        default = getattr(processor, "word_splitter", None)
        if default is None:
            return _read_reference_spans(model, blocks, policy, contract)
        processor.word_splitter = cjk_aware_splitter(default)
        try:
            return _read_reference_spans(model, blocks, policy, contract)
        finally:
            processor.word_splitter = default

    return run_with_classifier(read, predictor)


# ========================================================================================
# LUỒNG 2b: nối tham chiếu tới bảng, hình, mục, phần chạy ở web
# có số thì nối đúng số; không có số thì ghi là REFERENCES_UNCERTAIN
# ========================================================================================


# Được gọi bởi: enrich_layout_references
def request_reference_entities(blocks, contract=False):
    """Nhờ máy GPU tìm các cụm tham chiếu."""
    policy = layout_reference_policy(contract)
    result = _request_runtime(
    # [TRÍCH XUẤT HỢP ĐỒNG 77] gửi các đoạn sang máy GPU. MỞ TỆP views/inference_views.py, hàm gliner2_references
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


# Được gọi bởi: enrich_layout_references
def footnote_mark_spans(blocks):
    """Tìm dấu chú thích như "*1".

    Footnote marks as spans; a mark opening a non-table block makes it a footnote line."""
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


# Được gọi bởi: enrich_layout_references
def _clause_labels(tree, texts):
    """Nhãn số của từng điều khoản, để "Điều 8" nối được tới đúng điều."""
    # A contract's clause headings are the targets of "Điều 8" / "Section 19": GLiNER2 reads references, not the heading
    # that owns a number, so the number GLiNER2 already found for each clause (contract_clause_service) labels the
    # block the clause starts with, under both kinds a model may give the reference.
    from .contract_clause_service import _number_value

    clause_labels = []
    clause_blocks = {}
    for clause in (tree.get("contract_clauses") or {}).get("clauses", []):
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
    return clause_labels, clause_blocks


# Được gọi bởi: link_reference_entities
def _register_labels(spans, layout, texts):
    """Ghi lại khối nào mang nhãn nào, ví dụ "Bảng 3".

    (registry, label_blocks, labelled): which block labels which (kind, number), found from where the spans sit."""
    by_block = {}
    for span in spans:
        by_block.setdefault(span["block_id"], []).append(span)
    found = []  # (block, span that labels it)
    labelled = set()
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
            label = closing[-1] if layout[block] in ("formula", "equation") and closing else own[0]
            found.append((block, label))
            labelled.add(id(label))
        for span in numbered:
            if span["start"] <= 3 and span["kind"] in SELF_LABEL_KINDS and id(span) not in labelled:
                found.append((block, span))
                labelled.add(id(span))
        markers = [s for s in items if s["kind"] == "footnote" and s["number"]]
        if markers and markers[0]["start"] <= 3 and layout[block] not in ("table",):
            for span in markers:
                found.append((block, span))
                labelled.add(id(span))
    registry = {}
    label_blocks = {}
    for block, span in found:
        registry.setdefault((span["kind"], span["number"]), []).append((block, span))
        label_blocks.setdefault(block, span)
    return registry, label_blocks, labelled


# Được gọi bởi: link_reference_entities
def _reference_link(span, target, label, method):
    """Tạo một liên kết từ chỗ tham chiếu tới đích."""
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


# Được gọi bởi: enrich_layout_references
def link_reference_entities(blocks, spans, embed=None):
    """Nối tham chiếu với đích: có số thì theo số, không có số thì theo độ giống nghĩa.

    Link numbered mentions by exact (kind, number) and numberless mentions via BGE-M3 similarity."""
    order = {b["id"]: i for i, b in enumerate(blocks)}
    layout = {b["id"]: b.get("layout") for b in blocks}
    texts = {b["id"]: b["text"][:2000] for b in blocks}
    registry, label_blocks, labelled = _register_labels(spans, layout, texts)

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
        # Numberless mentions ("the table below") go to the label block closest in meaning.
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


# Được gọi bởi: layout_service._stage_layout_references
def enrich_layout_references(tree, knowledge, request_model=None, embedding=None, clauses=False):
    """Bước nối tham chiếu tới bảng, hình, chú thích.

    Run v7 GLiNER2 label-matching reference linking while preserving clause references of passage_reference_service.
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
    texts = {b["id"]: b["text"] for b in blocks}
    clause_labels, clause_blocks = _clause_labels(tree, texts) if clauses else ([], {})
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
        from .contract_pipeline_service import HybridBackend  # lazy: imports this module

        embedding = HybridBackend().embedding
    result = request_model(blocks) if request_model else request_reference_entities(blocks, clauses)
    # [TRÍCH XUẤT HỢP ĐỒNG 76] hỏi máy GPU các cụm tham chiếu (request_reference_entities)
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
