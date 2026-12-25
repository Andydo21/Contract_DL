"""Search the authorized knowledge corpus using BM25, A3 fusion and reranking."""

from collections import defaultdict
from threading import Lock
import time
from ai.ai_extract.services.inference_runtime_service import logger
from django.conf import settings
from ai.ai_extract.services.contract_pipeline_service import (
    HybridBackend,
    hydrate,
    expand_retrieval_context,
    plan_retrieval_questions,
)
from ai.retrieval.retrieval import LexicalOnlyReranker, evidence_identity, identifiers
from ai.legal_ai.repositories import contract_repository, knowledge_repository
from shared.ai_provider import ContextPool
from . import knowledge_answer_service
from .search_job_service import reserve_search, finish_search, update_progress
from .errors import KnowledgeError
from .search_evidence_service import (
    matched_structure_nodes,
    select_answer_sources,
    select_retrieval_seeds,
    visual_source_context,
)


# ========================================================================================
# CHỈ MỤC: lấy và làm mới
# ========================================================================================


# Được gọi bởi: indexed_corpus, layout_service.PageExtractionSession._cleanup_and_link,
#   layout_service.enrich_entity_graph
def refresh_snapshot(version):
    """Dựng lại bản chỉ mục tìm kiếm của một phiên bản.

    Build the source tree in the service; repository persists its index atomically."""
    from django.db import transaction
    from ai.ai_extract.services.document_structure_service import structure_for_version
    from ai.ai_extract.services.document_graph_service import graph_scope

    with transaction.atomic():
        snapshot, version = contract_repository.lock_snapshot(version)
        run = contract_repository.completed_extraction_run(version)
        records = contract_repository.version_sources(version)
        tree = structure_for_version(version, records, version.contract.title)
        scope = (
            graph_scope(run, tree)
            if run and tree.get("graph_index", {}).get("status") == "ready"
            else {}
        )
        return contract_repository.replace_snapshot(snapshot, version, run, records, tree, scope)


# Được gọi bởi: _retrieve
def indexed_corpus(versions, runs):
    """Chuẩn bị kho tìm theo từ khoá; chỉ mục nào cũ thì dựng lại."""
    snapshots = contract_repository.retrieval_snapshots(versions)
    rebuilt = 0
    for version in versions:
        snapshot = snapshots.get(version.pk)
        if (
            snapshot is None
            or snapshot.dirty
            or snapshot.schema != 1
            or snapshot.run_id != getattr(runs.get(version.pk), "pk", None)
            or snapshot.metadata_key != contract_repository.metadata_key(version)
        ):
            snapshots[version.pk] = refresh_snapshot(version)
            rebuilt += 1
    return contract_repository.IndexedCorpus(snapshots, rebuilt)


# Được gọi bởi: _retrieve
class SearchBackend(HybridBackend):
    """Phần tìm kiếm dùng trong một câu hỏi, nhớ vector đã tính để không tính lại."""

    def __init__(self):
        """Tạo chỗ nhớ các vector đã tính."""
        self.embeddings = {}
        self.embedding_lock = Lock()

    # Được gọi bởi: SearchBackend.embedding
    @staticmethod
    def _cached(cache, key, lock, operation, argument):
        """Lấy kết quả đã nhớ, chưa có thì tính; lỗi cũng được nhớ để không thử lại nhiều lần."""
        # Shared by parallel document searches. Store failures too so an
        # unavailable model is not retried once for every selected document.
        with lock:
            if key not in cache:
                try:
                    cache[key] = operation(argument)
                except Exception as error:
                    cache[key] = error
            result = cache[key]
        if isinstance(result, Exception):
            raise result
        return result

    # Được gọi bởi: HybridBackend.dense, HybridBackend.dense_knowledge (class cha,
    #   contract_pipeline_service)
    def embedding(self, texts, purpose="query"):
        """Đổi câu hỏi thành vector, câu đã tính thì dùng lại."""
        # This backend embeds only questions and their planned parts.
        parent = super().embedding
        return self._cached(
            self.embeddings,
            tuple(texts),
            self.embedding_lock,
            lambda t: parent(t, purpose="query"),
            texts,
        )

    # Được gọi bởi: _retrieve
    def prime_embeddings(self, queries):
        """Tính trước vector cho câu hỏi và mọi câu hỏi con trong một lần gọi.

        One BGE batch for the question and all model-planned parts."""
        with self.embedding_lock:
            pending = [q for q in dict.fromkeys(queries) if (q,) not in self.embeddings]
            if not pending:
                return
            try:
                vectors = super().embedding(pending, purpose="query")
                if len(vectors) != len(pending):
                    raise ValueError("Incomplete query embedding batch")
            except Exception as error:
                for query in pending:
                    self.embeddings[(query,)] = error
            else:
                for query, vector in zip(pending, vectors):
                    self.embeddings[(query,)] = [vector]


# ========================================================================================
# MỞ RỘNG: đoạn ở tài liệu khác và toàn văn điều khoản
# ========================================================================================


# Passages from other documents a question may add through a seed: at most this many after the reranker,
# and per shared entity at most PER_ENTITY candidates before it.
CROSS_DOCUMENT_LIMIT = 6
PER_ENTITY = 3


# Được gọi bởi: _add_cross_documents
def cross_document_context(query, candidates, trees, runs, backend):
    """Tìm thêm đoạn liên quan ở tài liệu khác, chỉ giữ đoạn được reranker chấm là phù hợp.

    Passages of other documents reached from the seeds, kept only when the reranker finds them relevant.

    Two ways across: citation links (a seed cites a provision of another law, or is cited by one), both kept by
    each document at extraction; and entity names GLiNER2 confirmed as the same thing in two documents, read from
    both contexts at extraction. Candidates of one entity are fused (words shared with the question, entities
    shared with the seed) before the reranker scores them against the question; below zero they are left out.
    """
    from collections import Counter
    from ai.ai_extract.services.gliner_identity_classifier import identity_name_key
    from ai.retrieval.retrieval import tokens

    by_run = {run.pk: version_id for version_id, run in runs.items()}
    seeds = defaultdict(set)
    for candidate in candidates:
        if candidate.get("version_id") in runs:
            seeds[candidate["version_id"]].update(
                [candidate["chunk_id"], *candidate.get("clause_source_ids", [])]
            )
    if not seeds:
        return [], dict(state="no_seeds")
    proposals = {}
    confirmed = set()
    for run in runs.values():
        summary = (getattr(run, "structure", None) or {}).get("cross_document_links") or {}
        for link in summary.get("links", []):
            a, b = by_run.get(link.get("from_run")), by_run.get(link.get("to_run"))
            target = link.get("target_source_leaf_id")
            if a is None or b is None or not target:
                continue
            if link.get("source_leaf_id") in seeds.get(a, ()):
                proposals[(b, target)] = "cross_document_citation"
            if target in seeds.get(b, ()):
                proposals[(a, link["source_leaf_id"])] = "cross_document_citation"
        for row in summary.get("entity_links", []):
            confirmed.add((tuple(row["runs"]), row["name_key"]))
    mentions = {}
    for version_id, run in runs.items():
        found = defaultdict(set)
        for entity in ((getattr(run, "structure", None) or {}).get("knowledge_graph") or {}).get(
            "entities", []
        ):
            for source in entity.get("source_ids", []):
                found[source].add(identity_name_key(entity["name"]))
        mentions[version_id] = found
    words = Counter(tokens(query))
    for version_id, seed_ids in seeds.items():
        names = (
            set().union(*(mentions[version_id].get(i, set()) for i in seed_ids))
            if seed_ids
            else set()
        )
        for other, other_run in runs.items():
            if other == version_id:
                continue
            pair = tuple(sorted([runs[version_id].pk, other_run.pk]))
            shared = {n for n in names if (pair, n) in confirmed}
            if not shared:
                continue
            leaves = {leaf["chunk_id"]: leaf for leaf in trees[other]["leaves"]}
            for name in shared:
                holders = [i for i, held in mentions[other].items() if name in held and i in leaves]
                # Fusion: rank by words shared with the question and, apart, by entities shared with the seed.
                by_words = sorted(
                    holders, key=lambda i: -sum(words[t] for t in set(tokens(leaves[i]["text"])))
                )
                by_entities = sorted(holders, key=lambda i: -len(mentions[other][i] & names))
                fused = Counter()
                for ranking in (by_words, by_entities):
                    for rank, chunk in enumerate(ranking, 1):
                        fused[chunk] += 1 / (60 + rank)
                for chunk, _ in fused.most_common(PER_ENTITY):
                    proposals.setdefault((other, chunk), "cross_document_entity")
    sources = []
    for (version_id, chunk), reason in proposals.items():
        if chunk in seeds.get(version_id, ()):
            continue
        leaf = next((l for l in trees[version_id]["leaves"] if l["chunk_id"] == chunk), None)
        if leaf is not None and not leaf.get("retrieval_excluded"):
            sources.append(dict(leaf, version_id=version_id, expansion_reason=reason))
    if not sources:
        return [], dict(state="no_candidates", proposals=len(proposals))
    try:
        ranked = backend.rerank(query, sources)
    except Exception as error:
        return [], dict(
            state="reranker_unavailable", error_type=type(error).__name__, proposals=len(sources)
        )
    kept = sorted(
        [s for s in ranked if s.get("neural_logit", float("-inf")) >= 0],
        key=lambda s: -s["neural_logit"],
    )[:CROSS_DOCUMENT_LIMIT]
    return kept, dict(
        state="ready",
        proposals=len(sources),
        kept=len(kept),
        reasons=dict(Counter(s["expansion_reason"] for s in kept)),
    )


# Được gọi bởi: _retrieve
def whole_clauses(sources, runs):
    """Thay các đoạn rời bằng toàn văn điều khoản chứa chúng.

    One source per clause the clause step found, holding the clause's full text. Passages of one
    article otherwise fill the seeds: four of six for a birth-registration question were Điều 16,
    and the competent-authority article had no seat. The best rank of any passage stands for the
    clause in each search; a passage outside every clause stays as it is."""
    owner = {}
    for run in runs.values():
        clauses = (getattr(run, "structure", None) or {}).get("contract_clauses") or {}
        if clauses.get("status") != "complete":
            continue
        for index, clause in enumerate(clauses["clauses"]):
            for source_id in clause["source_ids"]:
                owner[(run.version_id, source_id)] = (run.version_id, index, clause)
    grouped, order = {}, []
    for source in sources:
        found = owner.get((source.get("version_id"), source.get("chunk_id")))
        key = found[:2] if found else evidence_identity(source)
        if key not in grouped:
            order.append(key)
            grouped[key] = dict(source, retrieval_ranks=[], retrieval_hints=[])
            if found:
                grouped[key].update(
                    text=found[2]["content"],
                    clause_source_ids=list(found[2]["source_ids"]),
                    clause_title=found[2].get("title", ""),
                    clause_number=found[2].get("number", ""),
                )
        merged = grouped[key]
        for field, slot in (("retrieval_ranks", "query"), ("retrieval_hints", "part")):
            best = {h[slot]: h for h in merged[field]}
            for hint in source.get(field, []):
                if hint[slot] not in best or hint["rank"] < best[hint[slot]]["rank"]:
                    best[hint[slot]] = hint
            merged[field] = sorted(best.values(), key=lambda h: h[slot])
        if source.get("neural_logit", float("-inf")) > merged.get("neural_logit", float("-inf")):
            merged["neural_logit"] = source["neural_logit"]
    return [grouped[key] for key in order]


# ========================================================================================
# CÁC BƯỚC CỦA MỘT LẦN TÌM, theo đúng thứ tự search_knowledge gọi
# ========================================================================================


# Được gọi bởi: _find_candidates, _rerank, _retrieve
def _hybrid_enabled():
    """Có đang bật tìm bằng vector và chấm lại điểm không."""
    return getattr(settings, "A3_HYBRID_ENABLED", True)


# Được gọi bởi: _find_candidates, _retrieve
def _rerank_limit():
    """Số đoạn tối đa của mỗi câu hỏi được đưa đi chấm điểm."""
    return max(1, int(getattr(settings, "A2_RERANK_CANDIDATES", 20)))


# Được gọi bởi: search_knowledge
def _check_receipt(receipt, user, query, contract):
    """Phiếu câu hỏi lấy từ hàng đợi phải đúng người hỏi, đúng câu hỏi và đúng phạm vi."""
    comparing = contract is not None and receipt.scope in {"legal_compare", "contract_knowledge"}
    if (
        receipt.user_id != user.pk
        or (receipt.version_id is not None and not comparing)
        or (receipt.scope not in {"knowledge", "company"} and not comparing)
        or receipt.query != query.strip()
    ):
        raise KnowledgeError("Search job scope mismatch.", 403)


# Được gọi bởi: _retrieve
def _searchable_versions(user, receipt, legal, contract):
    """Các tài liệu được tìm: những bản người hỏi được xem, trừ chính hợp đồng đang hỏi."""
    versions, total = contract_repository.latest_visible_versions(
        user, indexed_only=False, limit=None, load_sources=False, legal=legal
    )
    if contract is not None and not legal:
        legal_versions, _ = contract_repository.latest_visible_versions(
            user, indexed_only=False, limit=None, load_sources=False, legal=True
        )
        seen = {v.pk for v in versions}
        versions = [*versions, *(v for v in legal_versions if v.pk not in seen)]
    if contract is not None and receipt.version_id is not None:
        versions = [v for v in versions if v.pk != receipt.version_id]
    return versions, total


# Được gọi bởi: _retrieve
def _completed_runs(versions):
    """Lần trích xuất đã xong của mỗi tài liệu, và riêng những lần đã có vector."""
    runs, dense_runs = {}, {}
    for version in versions:
        run = contract_repository.completed_extraction_run(version)
        if run:
            runs[version.pk] = run
            if run.dense_index_status == "COMPLETED":
                dense_runs[version.pk] = run.pk
    return runs, dense_runs


# Được gọi bởi: _find_candidates
def _dense_sources(query, versions, runs, dense_runs, trees, backend):
    """Tìm bằng vector trong mọi tài liệu, bỏ điểm không khớp công ty, hợp đồng hoặc lần trích xuất."""
    by_version = {v.pk: v for v in versions}
    hits_by_version = {}
    for hit in backend.dense_knowledge(query, versions, dense_runs):
        payload = hit.payload or {}
        version = by_version.get(payload.get("version_id"))
        if (
            version
            and version.pk in dense_runs
            and payload.get("source_app") == "contract_dl"
            and payload.get("company_id") == version.contract.company_id
            and payload.get("contract_id") == version.contract_id
            and payload.get("contract_dl_run_id") == dense_runs[version.pk]
        ):
            hits_by_version.setdefault(version.pk, []).append(hit)
    sources = []
    for version_id, hits in hits_by_version.items():
        sources.extend(
            hydrate(
                hits,
                trees[version_id]["leaves"],
                by_version[version_id],
                runs[version_id].pk,
                visual=False,
                query=query,
            )
        )
    return sorted(sources, key=lambda r: r.get("vector_rank_score", 0), reverse=True)


# Được gọi bởi: _retrieve
def _find_candidates(query, versions, runs, dense_runs, trees, backend):
    """Tìm một câu hỏi bằng từ khoá và vector, gộp hai thứ hạng rồi giữ các đoạn đứng đầu.

    Câu hỏi có mã số thì chỉ giữ tài liệu chứa đủ các mã đó.
    Trả về (các đoạn, tình trạng từng cách tìm, tài liệu khớp mã số, số đoạn trước khi cắt)."""
    keyword = trees.keyword_search(query, limit=60)
    streams = {"keyword": keyword}
    states = {"keyword": dict(state="ready", candidates=len(keyword))}
    if not _hybrid_enabled():
        states["dense"] = dict(state="disabled", candidates=0)
    elif not dense_runs:
        states["dense"] = dict(state="not_indexed", candidates=0)
    else:
        try:
            dense = _dense_sources(query, versions, runs, dense_runs, trees, backend)
            streams["dense"] = dense
            states["dense"] = dict(state="ready" if dense else "empty", candidates=len(dense))
        except Exception as error:
            states["dense"] = dict(
                state="unavailable", error_type=type(error).__name__, candidates=0
            )
    candidates = LexicalOnlyReranker.reciprocal_rank_fusion(streams)
    matched_documents = trees.identifier_documents(identifiers(query))
    if matched_documents:
        candidates = [r for r in candidates if r.get("document_id") in matched_documents]
    return candidates[: _rerank_limit()], states, matched_documents, len(candidates)


# Được gọi bởi: _retrieve
def collect_questions(queries, collect):
    """Tìm nguồn cho nhiều câu hỏi con song song, giữ đúng thứ tự.

    Bound corpus I/O, preserve question order and close worker DB connections."""
    workers = min(2, max(1, int(getattr(settings, "A2_SEARCH_WORKERS", 1))))
    if workers == 1 or len(queries) < 2:
        return [(q, *collect(q)) for q in queries]

    def run(query):
        from django.db import connections, close_old_connections

        close_old_connections()
        try:
            return (query, *collect(query))
        finally:
            connections.close_all()

    with ContextPool(max_workers=workers, thread_name_prefix="a2-questions") as pool:
        return list(pool.map(run, queries))


# Được gọi bởi: _rerank
def rerank_query(query, focused):
    """Ghép câu hỏi con với câu hỏi gốc để chấm điểm liên quan.

    The part being answered leads; the whole request follows so a passage about another subject
    still ranks lower. Led by the whole request, "where is it filed" ranked the competent-authority
    article 22nd behind the documents article; led by the part, 13th."""
    return query if focused == query else f"{focused}\nPart of the request: {query}"


# Được gọi bởi: _retrieve
def _rerank(query, searches, backend, receipt, generate, require_knowledge):
    """Chấm lại điểm các đoạn của mọi câu hỏi trong một lần gọi.

    Trả về mỗi câu hỏi một cặp (các đoạn theo thứ tự mới, tình trạng). Lỗi chấm điểm: so sánh với luật
    thì dừng hẳn, trả lời câu hỏi thì không dùng đoạn nào, chỉ tra cứu thì giữ thứ tự cũ."""
    if not _hybrid_enabled() or not any(s[1] for s in searches):
        return [(s[1], "disabled") for s in searches]
    update_progress(receipt, "reranking", candidates=sum(len(s[1]) for s in searches))
    try:
        reranked = backend.rerank_many([(rerank_query(query, s[0]), s[1]) for s in searches])
    except Exception:
        if require_knowledge:
            raise KnowledgeError(
                "Chưa xếp hạng được văn bản pháp luật nên chưa thể so sánh. Hãy kiểm tra runtime."
            )
        return [([] if generate else s[1], "unavailable" if s[1] else "disabled") for s in searches]
    # Fusing this with the retrieval order was measured worse (7 of 12 gold
    # passages admitted against 9 of 12), so the reranker order stands.
    return [(rows, "ready") if s[1] else ([], "disabled") for s, rows in zip(searches, reranked)]


# Được gọi bởi: _retrieve
def _merge_questions(search_queries, ranked, planning, generate):
    """Gộp đoạn của mọi câu hỏi, mỗi đoạn một lần, kèm thứ hạng của nó ở từng câu hỏi và từng ý."""
    parts = planning.get("answer_parts") or [
        dict(question=q, retrieval_query=q) for q in planning["queries"]
    ]
    merged, hints, ranks = {}, {}, {}
    for index, (search_query, (rows, _)) in enumerate(zip(search_queries, ranked)):
        answered = (
            [i for i, part in enumerate(parts, 1) if part["retrieval_query"] == search_query]
            if generate and search_query in planning["queries"]
            else None
        )
        for rank, source in enumerate(rows, 1):
            identity = evidence_identity(source)
            ranks.setdefault(identity, []).append(dict(query=index, rank=rank))
            if answered is not None:
                hints.setdefault(identity, []).extend(dict(part=i, rank=rank) for i in answered)
            previous = merged.get(identity)
            if previous is None or source.get("neural_logit", float("-inf")) > previous.get(
                "neural_logit", float("-inf")
            ):
                merged[identity] = dict(source)
            if identity in hints:
                merged[identity]["retrieval_hints"] = hints[identity]
            merged[identity]["retrieval_ranks"] = ranks[identity]
    return list(merged.values())


# Được gọi bởi: _retrieve
def _seed_limit(planning, generate):
    """Số đoạn được chọn làm hạt giống; câu hỏi nhiều ý thì được nhiều hơn."""
    limit = getattr(settings, "A2_ANSWER_SOURCE_LIMIT", 24)
    if not generate:
        return limit
    # Atomic searches improve coverage without multiplying graph expansion.
    groups = 1 + planning.get("seed_group_count", len(planning["queries"]))
    parts = len(planning.get("answer_parts") or planning["queries"])
    per_question = max(1, int(getattr(settings, "A2_SEEDS_PER_QUESTION", 3)))
    return min(limit, max(parts, per_question * groups))


# Được gọi bởi: _retrieve
def _expand_in_documents(query, seeds, versions, trees, backend, trace, receipt, adaptive=False):
    """Trong từng tài liệu có hạt giống, lấy thêm đoạn nối bằng cạnh đồ thị và hình liên quan.

    Only context expansion is document-specific. No second vector lookup."""
    seeds_by_version = defaultdict(list)
    for seed in seeds:
        seeds_by_version[seed.get("version_id")].append(seed)
    selected = [v for v in versions if v.pk in seeds_by_version]
    expanded, details = [], []
    update_progress(receipt, "reading_graph", documents_total=len(selected))
    for done, version in enumerate(selected, 1):
        own_seeds = seeds_by_version[version.pk]
        context, coverage = expand_retrieval_context(
            query,
            trees[version.pk],
            version,
            own_seeds,
            dict(trace),
            backend=backend,
            adaptive=adaptive,
        )
        expanded.extend(c for c in context if c["expansion_reason"] != "query_match")
        expanded.extend(visual_source_context(own_seeds, trees[version.pk]["leaves"]))
        details.append(dict(version_id=version.pk, coverage=coverage))
        update_progress(
            receipt, "reading_graph", documents_done=done, documents_total=len(selected)
        )
    return selected, expanded, details


# Được gọi bởi: _retrieve
def _add_cross_documents(query, seeds, expanded, trees, runs, backend):
    """Bỏ đoạn mở rộng đã nằm trong điều khoản hạt giống, rồi thêm đoạn liên quan ở tài liệu khác.

    Other documents are reached through citations and GLiNER2-confirmed shared entities, gated by the reranker.
    trees loads a document's tree only when a link or a confirmed entity reaches it."""

    def key(source):
        return source.get("version_id"), source.get("chunk_id")

    inside = {(s.get("version_id"), i) for s in seeds for i in s.get("clause_source_ids", [])}
    expanded = [c for c in expanded if key(c) not in inside]
    if not getattr(settings, "A2_CROSS_DOCUMENT_EXPANSION", True):
        return expanded, dict(state="disabled")
    sources, diagnostics = cross_document_context(query, seeds, trees, runs, backend)
    known = {key(c) for c in [*seeds, *expanded]} | inside
    return expanded + [c for c in sources if key(c) not in known], diagnostics


# Được gọi bởi: _retrieve
def _final_sources(seeds, expanded, versions, legal, contract):
    """Chọn các nguồn trả về và đánh số E1, E2…; có hợp đồng thì các đoạn hợp đồng đứng đầu."""
    seeds = [dict(s, expansion_reason="query_match") for s in seeds]
    if contract is None:
        results = select_answer_sources(seeds + expanded)
    else:
        results = select_answer_sources(
            [*contract["sources"], *seeds, *expanded],
            limit=len(contract["sources"]) + len(seeds),
        )
    if legal or contract is not None:
        # Each legal source states its status, including any graph context expanded from it.
        stated = knowledge_repository.legal_fields(versions)
        for row in results:
            row.update(stated.get(row.get("version_id"), {}))
    return results


# Được gọi bởi: _retrieve
def _link_figures(citations):
    """Ghi vào mỗi đoạn chữ mã nguồn (E…) của các hình đi cùng nó."""
    ids = {(c.get("version_id"), c.get("chunk_id")): c["evidence_id"] for c in citations}
    for citation in citations:
        links = []
        for link in citation.get("visual_context_links", []):
            figure_id = ids.get((citation.get("version_id"), link.get("figure_chunk_id")))
            if figure_id:
                links.append(
                    dict(
                        figure_evidence_id=figure_id,
                        kind=link["kind"],
                        spatial_relation=link.get("spatial_relation"),
                        review_status="source_supplied"
                        if link["kind"] == "surya_child"
                        else "unverified_candidate",
                    )
                )
        if links:
            citation["visual_context"] = links


# Được gọi bởi: _retrieve
def _matched_nodes(citations, selected_versions, trees, runs):
    """Các mục trong cây cấu trúc chứa nguồn đã chọn, để giao diện hiển thị; nhiều nhất 30."""
    nodes = []
    for version in selected_versions:
        own = [c for c in citations if c.get("version_id") == version.pk]
        nodes.extend(
            matched_structure_nodes(trees[version.pk], own, version, runs.get(version.pk))
        )
    return nodes[:30]


# Được gọi bởi: search_knowledge
def _generate_answer(query, result, receipt, contract):
    """Cho Qwen trả lời từ các nguồn đã chọn; không chấm được điểm và không có nguồn thì báo dịch vụ lỗi."""
    coverage = result["context_coverage"]
    if coverage["reranker_state"] == "unavailable" and not result["citations"]:
        return dict(
            answer="Dịch vụ tìm kiếm nguồn tạm không sẵn sàng. Chưa thể kết luận tài liệu thiếu thông tin; vui lòng thử lại khi dịch vụ hoạt động.",
            generation_status="retrieval_unavailable",
            generation_diagnostics=dict(state="retrieval_unavailable"),
        )
    return knowledge_answer_service.answer_from_sources(
        query,
        result["citations"],
        coverage,
        progress=lambda stage: update_progress(receipt, stage),
        instruction=contract and contract["instruction"],
    )


# Được gọi bởi: search_knowledge
def _log_retrieval(query, citations, latency_ms, search_id):
    """Ghi các nguồn tìm được ra log."""
    lines = [
        f"[RETRIEVAL #{search_id}] {len(citations)} sources ({latency_ms:.0f} ms) | query={str(query or '')[:160]!r}"
    ]
    for idx, c in enumerate(citations, 1):
        doc = c.get("document") or c.get("contract_title") or f"v{c.get('version_id', '?')}"
        page = c.get("page_number")
        reason = c.get("expansion_reason") or "query_match"
        eid = c.get("evidence_id") or c.get("chunk_id") or "?"
        score = c.get("score")
        score_str = f" score={score:.3f}" if isinstance(score, (int, float)) else ""
        head = c.get("clause_title") or " > ".join(c.get("heading_path") or [])[:80]
        snippet = " ".join((c.get("text") or "").split())[:220]
        lines.append(
            f"  [{idx}] {eid} | {doc}" + (f" p.{page}" if page else "") + f" | {reason}{score_str}"
            + (f" | {head}" if head else "") + f"\n      {snippet}"
        )
    logger.info("\n".join(lines))


# ========================================================================================
# CẢ LUỒNG: tìm trong kho rồi trả lời
# ========================================================================================


# Được gọi bởi: ai_service_client.search_for_user, clause_risk_service.review_version,
#   pilot_freeze.retrieve, pilot_mainflow.retrieve, contract_search_service.answer_with_knowledge,
#   contract_search_service.compare_with_law, search_job_service._process_job,
#   knowledge_views.search_knowledge
def search_knowledge(
    user,
    query,
    generate=False,
    existing_receipt=None,
    corpus="knowledge",
    planning=None,
    contract=None,
):
    """Hỏi đáp trên kho tài liệu: kiểm tra phiếu câu hỏi, tìm và trả lời, rồi lưu kết quả; đây là hàm chính.

    corpus='legal' searches only documents marked as legal. contract holds the passages and
    instruction of a contract compared with that law; keywords cannot cross languages, so vector or
    rerank failure stops a comparison rather than reporting less law than exists."""
    if corpus not in {"knowledge", "legal"}:
        raise ValueError("Kho tìm kiếm không hợp lệ.")
    started = time.perf_counter()
    receipt = existing_receipt
    if receipt is not None:
        _check_receipt(receipt, user, query, contract)
    else:
        receipt = reserve_search(user, query, scope="knowledge", generated=generate)
    if receipt is None:
        raise KnowledgeError("Search quota reached; retry after one minute.", 429)
    query = query.strip()
    try:
        result, timings = _retrieve(user, query, receipt, generate, corpus, planning, contract)
        retrieved = time.perf_counter()
        result["retrieval_latency_ms"] = round((retrieved - started) * 1000, 2)
        if generate:
            _log_retrieval(query, result["citations"], result["retrieval_latency_ms"], receipt.pk)
            result.update(_generate_answer(query, result, receipt, contract))
        finished = time.perf_counter()
        timings["answer_generation"] = round((finished - retrieved) * 1000, 2)
        result["stage_timings_ms"] = timings
        result["latency_ms"] = round((finished - started) * 1000, 2)
        if generate and result.get("answer"):
            logger.info(
                "[AI ANSWER #%s] status=%s (%.0f ms)\n%s",
                receipt.pk,
                result.get("generation_status"),
                result["latency_ms"],
                str(result["answer"])[:3000],
            )
        finish_search(receipt, result)
        return result
    finally:
        if receipt.status == "RUNNING":
            receipt.status = "FAILED"
            knowledge_repository.save_search(receipt, "status")


# Được gọi bởi: _retrieve
def drop_irrelevant(sources):
    """Bỏ đoạn bị reranker chấm dưới 0 khi đã có đoạn đạt; không đoạn nào đạt thì giữ nguyên.

    Seed selection rewards novelty, so a bare heading of an unrelated law ("Mục 3", -6.3) became a seed and the graph
    brought its whole section. Risk analysis does not use this."""
    relevant = [s for s in sources if s.get("neural_logit", float("-inf")) >= 0]
    return relevant or sources


# Được gọi bởi: search_knowledge
def _retrieve(user, query, receipt, generate, corpus, planning, contract):
    """Tìm nguồn cho câu hỏi, đi lần lượt qua các bước ở trên; trả về (kết quả chưa có câu trả lời, thời gian từng bước)."""
    timings = {}
    checkpoint = time.perf_counter()

    def mark(stage):
        nonlocal checkpoint
        now = time.perf_counter()
        timings[stage] = round((now - checkpoint) * 1000, 2)
        checkpoint = now

    # 1. Chọn tài liệu được tìm và chuẩn bị chỉ mục.
    legal = corpus == "legal"
    update_progress(receipt, "retrieving")
    versions, total = _searchable_versions(user, receipt, legal, contract)
    runs, dense_runs = _completed_runs(versions)
    trees = indexed_corpus(versions, runs)
    backend = SearchBackend()
    mark("corpus_index")

    # 2. Tách câu hỏi thành các ý.
    planning = planning or (
        plan_retrieval_questions(query)
        if generate
        else dict(status="not_requested", queries=[query])
    )
    search_queries = list(dict.fromkeys([query, *planning["queries"]]))
    mark("question_planning")

    # 3. Tìm bằng từ khoá và vector. All embedding lookups precede reranking: keep each GPU model
    # resident for its stage instead of swapping models for every subquestion.
    if _hybrid_enabled() and dense_runs:
        import qdrant_client.models  # noqa: F401  Avoid cold-import cycles in the search threads.

        backend.prime_embeddings(search_queries)
    mark("query_embedding")
    searches = collect_questions(
        search_queries,
        lambda q: _find_candidates(q, versions, runs, dense_runs, trees, backend),
    )
    _, _, diagnostics, matched_documents, _ = searches[0]  # câu hỏi gốc luôn đứng đầu
    require_knowledge = bool(contract and contract.get("require_knowledge", True))
    if require_knowledge and any(s[2]["dense"]["state"] != "ready" for s in searches):
        raise KnowledgeError(
            "Kho luật chưa tìm được theo ngữ nghĩa nên chưa thể so sánh. Hãy kiểm tra runtime và chỉ mục văn bản pháp luật."
        )
    mark("candidate_search")

    # 4. Chấm lại điểm rồi gộp đoạn của các câu hỏi.
    ranked = _rerank(query, searches, backend, receipt, generate, require_knowledge)
    states = [state for _, state in ranked]
    reranker_state = "ready" if "ready" in states else states[-1]
    merged = _merge_questions(search_queries, ranked, planning, generate)
    mark("reranking")

    # 5. Chọn hạt giống. Only admitted seeds may expand graph context; discarded documents do
    # not consume graph reads or prompt space.
    if generate:
        merged = drop_irrelevant(merged)
    clauses = whole_clauses(knowledge_answer_service.eligible_answer_sources(merged), runs)
    eligible = select_answer_sources(clauses, limit=len(clauses))
    seed_limit = _seed_limit(planning, generate)
    seeds = select_retrieval_seeds(eligible, limit=seed_limit)
    if require_knowledge and not seeds:
        raise KnowledgeError(
            "Không tìm được văn bản pháp luật liên quan đến hợp đồng này trong kho."
        )

    # 6. Mở rộng từ hạt giống rồi chọn nguồn cuối cùng.
    trace = dict(
        retrieval_mode="unified_corpus",
        retrieval_streams=diagnostics,
        reranker_state=reranker_state,
        rerank_stage="shared_corpus",
        fusion="equal_weight_rrf",
    )
    selected_versions, expanded, details = _expand_in_documents(
        query, seeds, versions, trees, backend, trace, receipt, adaptive=generate
    )
    expanded, diagnostics["cross_document"] = _add_cross_documents(
        query, seeds, expanded, trees, runs, backend
    )
    citations = _final_sources(seeds, expanded, versions, legal, contract)
    _link_figures(citations)

    # 7. Đóng gói kết quả và số liệu về lần tìm.
    question_results = [
        dict(
            query=search_query,
            reranker_state=state,
            eligible_candidates=len(rows),
            selected_seeds=sum(
                any(h["query"] == index for h in s.get("retrieval_ranks", [])) for s in seeds
            ),
        )
        for index, (search_query, (rows, state)) in enumerate(zip(search_queries, ranked))
    ]
    answer_parts = planning.get("answer_parts", [])
    result = dict(
        success=True,
        results=citations,
        citations=citations,
        matched_nodes=_matched_nodes(citations, selected_versions, trees, runs),
        search_id=receipt.pk,
        generation_status="discovery_sources",
        score_kind="retrieval_ranking_not_accuracy",
        context_coverage=dict(
            mode="unified_knowledge",
            access_scope="all_companies" if user.is_superuser else "authorized_documents",
            versions_total=total,
            versions_scanned=len(versions),
            indexed_only=False,
            versions_with_sources=sum(bool(s.passage_count) for s in trees.snapshots.values()),
            retrieval_index=dict(
                rebuilt_versions=trees.rebuilt, hydrated_versions=len(trees.loaded)
            ),
            indexed_versions=len(dense_runs),
            query_planning=planning,
            requested_parts=[p["question"] for p in answer_parts] or planning["queries"],
            answer_parts=answer_parts,
            retrieval_questions=question_results,
            source_selection=dict(
                policy="part_coverage_ranked_novelty_before_graph",
                eligible_seeds=len(eligible),
                selected_seeds=len(seeds),
                seed_limit=seed_limit,
                omitted_seeds=len(eligible) - len(seeds),
            ),
            versions_deeply_searched=len(selected_versions),
            latest_versions_only=True,
            identifier_matched_versions=[
                v.pk for v in versions if f"contract-version-{v.pk}" in matched_documents
            ],
            partial=sum(s[4] for s in searches) > _rerank_limit()
            or len(versions) < total
            or len(eligible) > len(seeds),
            retrieval_streams=diagnostics,
            dense_state=diagnostics["dense"]["state"],
            reranker_state=reranker_state,
            version_details=details,
            corpus=corpus,
            external_web_search=False,
        ),
    )
    mark("source_and_graph_expansion")
    return result, timings
