"""Deterministic lexical retrieval and evidence checks; no model loading."""

import hashlib
import json
import math
import re
import unicodedata
from collections import Counter


# ========================================================================================
# TỪ và câu hỏi
# ========================================================================================


# Được gọi bởi: identifiers, query_policy, lexical_search, evidence_window,
#   contract_pipeline_service.validate_answer, gliner_identity_classifier.find_similar_names,
#   contract_repository.IndexedCorpus.keyword_search, contract_repository.replace_snapshot,
#   knowledge_search_service.cross_document_context, search_evidence_service.select_retrieval_seeds
def tokens(text):
    """Tách văn bản thành các từ viết thường."""
    text = unicodedata.normalize("NFC", str(text)).casefold()
    return re.findall(r"[^\W_]+(?:[-./][^\W_]+)*", text, re.UNICODE)


# Được gọi bởi: query_policy, evidence_window, knowledge_search_service._find_candidates
def identifiers(text):
    """Lấy các từ có cả chữ và số, ví dụ mã hợp đồng."""
    return {t for t in tokens(text) if any(c.isdigit() for c in t) and any(c.isalpha() for c in t)}


# Được gọi bởi: contract_pipeline_service.retrieve_hybrid_candidates
def query_policy(query):
    """Đặt trọng số cho từng cách tìm và ghi loại câu hỏi; hiện các trọng số bằng nhau."""
    words = set(tokens(query))
    # Equal baseline until a held-out contract benchmark supports tuning.
    # Intent remains descriptive; it does not silently change weights.
    weights = {"dense": 1.0, "keyword": 1.0, "graph": 1.0}
    intent = "semantic"
    if words & {"hình", "vẽ", "diagram", "drawing", "connector", "sơ", "ảnh"}:
        intent = "visual"
    if identifiers(query):
        intent = "exact_identifier"
    return {"intent": intent, "weights": weights, "version": "equal-baseline-v2"}


# Được gọi bởi: LexicalOnlyReranker.reciprocal_rank_fusion
def fusion_rank(stream_name, record, ordinal):
    """Thứ hạng của đoạn khi gộp các danh sách; hiện giữ nguyên thứ tự gốc."""
    return ordinal


# ========================================================================================
# TÌM THEO TỪ KHOÁ (BM25)
# ========================================================================================


# Được gọi bởi: LexicalOnlyReranker.rerank, contract_pipeline_service._gate_similarity_neighbours,
#   contract_pipeline_service.retrieve_hybrid_candidates,
#   contract_pipeline_service.structural_retrieve
def lexical_search(query, records, limit=30):
    """Tìm theo từ khoá bằng BM25 trên toàn bộ các đoạn.

    BM25 with token boundaries, IDF and length normalization over all chunks."""
    records = [r for r in records if not r.get("retrieval_excluded")]
    terms = set(tokens(query))
    if not terms or not records:
        return []
    counts = [
        Counter(tokens(r.get("text", "") + " " + r.get("original_name", ""))) for r in records
    ]
    lengths = [sum(c.values()) for c in counts]
    avg_length = sum(lengths) / len(lengths) or 1
    frequencies = Counter(t for c in counts for t in terms if t in c)
    ranked = []
    for record, counts_i, length in zip(records, counts, lengths):
        score = 0.0
        for term in terms:
            tf = counts_i[term]
            if tf:
                idf = math.log(
                    1 + (len(records) - frequencies[term] + 0.5) / (frequencies[term] + 0.5)
                )
                score += idf * tf * 2.5 / (tf + 1.5 * (0.25 + 0.75 * length / avg_length))
        if score > 0:
            ranked.append(dict(record, lexical_score=round(score, 6), score=score))
    return sorted(ranked, key=lambda r: r["lexical_score"], reverse=True)[:limit]


# Được gọi bởi: contract_repository.IndexedCorpus.keyword_search
def rank_indexed_records(terms, rows, count, average, limit=60):
    """Chấm điểm BM25 cho các đoạn đã lập chỉ mục sẵn.

    BM25 over authorized postings supplied by a repository; no database access."""
    import math
    from collections import Counter

    frequencies = Counter(t for _, counts, _ in rows for t in terms if t in counts)
    ranked = []
    for record, counts, length in rows:
        score = sum(
            math.log(1 + (count - frequencies[t] + 0.5) / (frequencies[t] + 0.5))
            * counts[t]
            * 2.5
            / (counts[t] + 1.5 * (0.25 + 0.75 * length / average))
            for t in terms
            if counts.get(t)
        )
        if score > 0:
            ranked.append(dict(record, lexical_score=round(score, 6), score=score))
    return sorted(ranked, key=lambda r: r["lexical_score"], reverse=True)[:limit]


# Được gọi bởi: LexicalOnlyReranker.reciprocal_rank_fusion,
#   knowledge_search_service._merge_questions, knowledge_search_service.whole_clauses,
#   search_evidence_service.select_answer_sources
def evidence_identity(item):
    """Tạo mã nhận dạng cho một đoạn nguồn, để nhận ra đoạn trùng."""
    doc = item.get("document_id") or item.get("original_name") or "unknown"
    page = item.get("page_number", 1)
    chunk = item.get("chunk_id")
    if chunk is None:
        chunk = hashlib.sha256(str(item.get("text", "")).encode()).hexdigest()[:16]
    return f"{doc}:{page}:{chunk}"


# Được gọi bởi: contract_pipeline_service.retrieve_hybrid_candidates,
#   knowledge_search_service._find_candidates
class LexicalOnlyReranker:
    """Gộp và xếp hạng kết quả tìm kiếm mà không cần mô hình.

    Explicit degraded mode for demos without neural runtime dependencies."""

    # Được gọi bởi: contract_pipeline_service.retrieve_hybrid_candidates,
    #   knowledge_search_service._find_candidates
    @staticmethod
    def reciprocal_rank_fusion(ranked_lists, k=60, weights=None):
        """Gộp nhiều danh sách kết quả thành một theo thứ hạng (RRF)."""
        weights = weights or {}
        fused = {}
        for name, stream in ranked_lists.items():
            seen = set()
            for rank, record in enumerate(stream, 1):
                key = evidence_identity(record)
                if key in seen:
                    continue
                seen.add(key)
                item = fused.setdefault(key, dict(record, rrf_score=0, retrieval_streams=[]))
                item["rrf_score"] += weights.get(name, 1) / (k + fusion_rank(name, record, rank))
                item["retrieval_streams"].append(name)
        return sorted(fused.values(), key=lambda r: r["rrf_score"], reverse=True)

    # Được gọi bởi: chưa có chỗ nào trong hệ thống, chỉ có test dùng
    @staticmethod
    def rerank(query, candidates, top_k=8, max_context_tokens=3000, **kwargs):
        """Xếp hạng chỉ theo từ khoá và giới hạn tổng độ dài."""
        ranked = lexical_search(query, candidates, limit=top_k)
        output = []
        remaining = max_context_tokens
        for item in ranked:
            # This is not a neural score: the generation gate must remain closed.
            item.update(rerank_score=0, fusion_method="lexical_only_degraded")
            size = len(item.get("text", "").split()) * 1.35 + 12
            if size <= remaining:
                output.append(item)
                remaining -= size
        return output


# ========================================================================================
# TRÍCH DẪN: kiểm tra mã nguồn, cắt đoạn trích
# ========================================================================================


# Được gọi bởi: contract_pipeline_service.review_contract, contract_pipeline_service.validate_answer
def check_citation_ids(answer, citations):
    """Kiểm tra các mã trích dẫn [E1], [E2]... trong câu trả lời có thật không."""
    valid = {c["evidence_id"] for c in citations}
    used = set(re.findall(r"\[(E\d+)\]", answer))
    return {
        "valid": bool(used) and used <= valid,
        "unknown_ids": sorted(used - valid),
        "used_ids": sorted(used),
        "scope": "identifier_validation_only",
    }


# Được gọi bởi: contract_search_service._review_whole_contract,
#   contract_search_service.search_contract, knowledge_answer_service._withheld_answer,
#   knowledge_answer_service.generate_checked_answer
def source_excerpt(citations):
    """Chép vài đoạn nguồn để hiển thị khi không có câu trả lời tổng hợp."""
    lines = ["Chưa thể xác minh câu trả lời tổng hợp. Các đoạn nguồn để đối chiếu:"]
    for c in citations[:4]:
        location = c.get("source_location") or f"trang {c.get('page_number', 1)}"
        lines.append(
            f"[{c['evidence_id']}] {c.get('original_name', 'Tài liệu')} — "
            f"{location}\n{c.get('text', '')[:1200]}"
        )
    return "\n\n".join(lines)


# Được gọi bởi: contract_pipeline_service._rerank_passage
def evidence_window(query, text, max_chars=2000):
    """Cắt đoạn chữ quanh từ khoá quan trọng nhất của câu hỏi.

    A bounded, verbatim source window containing the best exact query term."""
    if len(text) <= max_chars:
        return text
    terms = sorted(
        set(tokens(query)), key=lambda t: (t in identifiers(query), len(t)), reverse=True
    )
    hit = None
    for term in terms:
        hit = re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.IGNORECASE)
        if hit:
            break
    start = max(0, hit.start() - max_chars // 3) if hit else 0
    start = min(start, max(0, len(text) - max_chars))
    return text[start : start + max_chars]


# ========================================================================================
# BỘ NHỚ ĐỆM kết quả mô hình
# ========================================================================================


# Được gọi bởi: cached_inference, cache_inference
def _inference_key(namespace, identity):
    """Tạo khoá lưu tạm cho một kết quả của mô hình."""
    return (
        "inference:v1:"
        + namespace
        + ":"
        + hashlib.sha256(
            json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
    )


# Được gọi bởi: chưa có chỗ nào trong hệ thống
def cached_inference(namespace, identity):
    """Lấy kết quả mô hình đã lưu tạm."""
    from django.core.cache import cache

    try:
        return cache.get(_inference_key(namespace, identity))
    except Exception:
        return None


# Được gọi bởi: chưa có chỗ nào trong hệ thống
def cache_inference(namespace, identity, value, timeout=1800):
    """Lưu tạm một kết quả của mô hình."""
    from django.core.cache import cache

    try:
        cache.set(_inference_key(namespace, identity), value, timeout)
    except Exception:
        pass  # A cache outage must not prevent real inference.
