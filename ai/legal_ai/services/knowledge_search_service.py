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


# Được gọi bởi: search_knowledge
def indexed_corpus(versions, runs, knowledge):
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
    return contract_repository.IndexedCorpus(snapshots, knowledge, rebuilt)


# Được gọi bởi: search_knowledge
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

    # Được gọi bởi: search_knowledge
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


# Được gọi bởi: search_knowledge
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


# Được gọi bởi: search_knowledge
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
# CẢ LUỒNG: tìm trong kho rồi chấm lại điểm
# ========================================================================================


# Được gọi bởi: search_knowledge
def rerank_query(query, focused):
    """Ghép câu hỏi con với câu hỏi gốc để chấm điểm liên quan.

    The part being answered leads; the whole request follows so a passage about another subject
    still ranks lower. Led by the whole request, "where is it filed" ranked the competent-authority
    article 22nd behind the documents article; led by the part, 13th."""
    return query if focused == query else f"{focused}\nPart of the request: {query}"


# Được gọi bởi: search_knowledge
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


# Được gọi bởi: ai_internal_views.knowledge_search, clause_risk_service.review_version,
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
    """Hỏi đáp trên kho tài liệu: tách câu hỏi, tìm nguồn, chấm lại rồi trả lời; đây là hàm chính.

    Search stored knowledge once per vector space, then rerank all sources together.
    corpus='legal' searches only documents marked as legal. contract holds the passages and
    instruction of a contract compared with that law; keywords cannot cross languages, so vector or
    rerank failure stops a comparison rather than reporting less law than exists."""
    if corpus not in {"knowledge", "legal"}:
        raise ValueError("Kho tìm kiếm không hợp lệ.")
    legal = corpus == "legal"
    started = time.perf_counter()
    timings = {}
    checkpoint = started

    def mark(stage):
        nonlocal checkpoint
        now = time.perf_counter()
        timings[stage] = round((now - checkpoint) * 1000, 2)
        checkpoint = now

    receipt = existing_receipt
    if receipt is not None:
        comparing = contract is not None and receipt.scope in {
            "legal_compare",
            "contract_knowledge",
        }
        if (
            receipt.user_id != user.pk
            or (receipt.version_id is not None and not comparing)
            or (receipt.scope not in {"knowledge", "company"} and not comparing)
            or receipt.query != query.strip()
        ):
            raise KnowledgeError("Search job scope mismatch.", 403)
    else:
        receipt = reserve_search(user, query, scope="knowledge", generated=generate)
    if receipt is None:
        raise KnowledgeError("Search quota reached; retry after one minute.", 429)
    try:
        query = query.strip()
        update_progress(receipt, "retrieving")
        versions, total = contract_repository.latest_visible_versions(
            user, indexed_only=False, limit=None, load_sources=False, legal=legal
        )
        if contract is not None and not legal:
            legal_versions, _ = contract_repository.latest_visible_versions(
                user, indexed_only=False, limit=None, load_sources=False, legal=True
            )
            seen_vids = {v.pk for v in versions}
            versions = [*versions, *(v for v in legal_versions if v.pk not in seen_vids)]
        if contract is not None and receipt.version_id is not None:
            versions = [v for v in versions if v.pk != receipt.version_id]
        by_version = {v.pk: v for v in versions}
        dense_runs, runs = {}, {}
        for version in versions:
            run = contract_repository.completed_extraction_run(version)
            if run:
                runs[version.pk] = run
                if run.dense_index_status == "COMPLETED":
                    dense_runs[version.pk] = run.pk
        knowledge = []
        by_key = {}
        # Keyword lookup is one corpus stream, not a separate expert-case path.
        trees = indexed_corpus(versions, runs, knowledge)
        mark("corpus_index")
        backend = SearchBackend()

        def collect(query):
            streams = {"keyword": trees.keyword_search(query, limit=60)}
            diagnostics = {"keyword": dict(state="ready", candidates=len(streams["keyword"]))}
            if getattr(settings, "A3_HYBRID_ENABLED", True):
                import qdrant_client.models  # Avoid concurrent cold-import cycles.

                if dense_runs or knowledge:
                    try:
                        hits = backend.dense_knowledge(
                            query, versions, dense_runs, records=knowledge
                        )
                        selected = []
                        document_hits = {}
                        for hit in hits:
                            payload = hit.payload or {}
                            if payload.get("source_kind") == "knowledge_text":
                                record = by_key.get(payload.get("knowledge_key"))
                                if (
                                    record
                                    and payload.get("source_app") == "contract_dl"
                                    and payload.get("company_id") == record["company_id"]
                                    and payload.get("content_sha256") == record["content_sha256"]
                                ):
                                    selected.append(
                                        dict(record, vector_rank_score=float(hit.score))
                                    )
                                continue
                            version = by_version.get(payload.get("version_id"))
                            if (
                                version
                                and version.pk in dense_runs
                                and payload.get("source_app") == "contract_dl"
                                and payload.get("company_id") == version.contract.company_id
                                and payload.get("contract_id") == version.contract_id
                                and payload.get("contract_dl_run_id") == dense_runs.get(version.pk)
                            ):
                                document_hits.setdefault(version.pk, []).append(hit)
                        for identity, points in document_hits.items():
                            selected.extend(
                                hydrate(
                                    points,
                                    trees[identity]["leaves"],
                                    by_version[identity],
                                    runs[identity].pk,
                                    visual=False,
                                    query=query,
                                )
                            )
                        selected.sort(key=lambda r: r.get("vector_rank_score", 0), reverse=True)
                        streams["dense"] = selected
                        diagnostics["dense"] = dict(
                            state="ready" if selected else "empty", candidates=len(selected)
                        )
                    except Exception as error:
                        diagnostics["dense"] = dict(
                            state="unavailable", error_type=type(error).__name__, candidates=0
                        )
            diagnostics.setdefault(
                "dense",
                dict(
                    state="not_indexed"
                    if getattr(settings, "A3_HYBRID_ENABLED", True)
                    else "disabled",
                    candidates=0,
                ),
            )
            candidates = LexicalOnlyReranker.reciprocal_rank_fusion(streams)
            requested = identifiers(query)
            matched_documents = trees.identifier_documents(requested)
            if matched_documents:
                candidates = [r for r in candidates if r.get("document_id") in matched_documents]
            candidate_count = len(candidates)
            candidates = candidates[: max(1, int(getattr(settings, "A2_RERANK_CANDIDATES", 20)))]
            return candidates, diagnostics, matched_documents, candidate_count

        planning = planning or (
            plan_retrieval_questions(query)
            if generate
            else dict(status="not_requested", queries=[query])
        )
        mark("question_planning")
        search_queries = list(dict.fromkeys([query, *planning["queries"]]))
        if getattr(settings, "A3_HYBRID_ENABLED", True) and (dense_runs or knowledge):
            backend.prime_embeddings(search_queries)
        mark("query_embedding")
        searches = collect_questions(search_queries, collect)
        require_knowledge = bool(contract and contract.get("require_knowledge", True))
        if require_knowledge and any(s[2]["dense"]["state"] != "ready" for s in searches):
            raise KnowledgeError(
                "Kho luật chưa tìm được theo ngữ nghĩa nên chưa thể so sánh. Hãy kiểm tra runtime và chỉ mục văn bản pháp luật."
            )
        # All embedding lookups precede reranking: keep each GPU model resident
        # for its stage instead of swapping models for every subquestion.
        mark("candidate_search")
        merged, question_results, source_hints, source_ranks = {}, [], {}, {}
        reranker_state = "disabled"
        candidate_count = 0
        reranked = None
        rerank_failed = False
        if getattr(settings, "A3_HYBRID_ENABLED", True) and any(s[1] for s in searches):
            update_progress(receipt, "reranking", candidates=sum(len(s[1]) for s in searches))
            try:
                reranked = backend.rerank_many(
                    [(rerank_query(query, s[0]), s[1]) for s in searches]
                )
            except Exception:
                rerank_failed = True
                if require_knowledge:
                    raise KnowledgeError(
                        "Chưa xếp hạng được văn bản pháp luật nên chưa thể so sánh. Hãy kiểm tra runtime."
                    )
        for search_index, (search_query, ranked, current, documents, count) in enumerate(searches):
            candidate_count += count
            if search_query == query:
                diagnostics, matched_documents = current, documents
            state = "disabled"
            if ranked and getattr(settings, "A3_HYBRID_ENABLED", True):
                update_progress(receipt, "reranking", candidates=len(ranked))
                if not rerank_failed:
                    # Fusing this with the retrieval order was measured worse (7 of 12 gold
                    # passages admitted against 9 of 12), so the reranker order stands.
                    ranked = reranked[search_index]
                    state = "ready"
                else:
                    state = "unavailable"
                    if generate:
                        ranked = []
            if state == "ready" or reranker_state != "ready":
                reranker_state = state
            question_results.append(
                dict(query=search_query, reranker_state=state, eligible_candidates=len(ranked))
            )
            for rank, source in enumerate(ranked, 1):
                identity = evidence_identity(source)
                source_ranks.setdefault(identity, []).append(
                    dict(query=search_queries.index(search_query), rank=rank)
                )
                if generate and search_query in planning["queries"]:
                    parts = planning.get("answer_parts") or [
                        dict(question=q, retrieval_query=q) for q in planning["queries"]
                    ]
                    source_hints.setdefault(identity, []).extend(
                        dict(part=i, rank=rank)
                        for i, part in enumerate(parts, 1)
                        if part["retrieval_query"] == search_query
                    )
                previous = merged.get(identity)
                if previous is None or source.get("neural_logit", float("-inf")) > previous.get(
                    "neural_logit", float("-inf")
                ):
                    merged[identity] = dict(source)
                if identity in source_hints:
                    merged[identity]["retrieval_hints"] = source_hints[identity]
                merged[identity]["retrieval_ranks"] = source_ranks[identity]
        mark("reranking")
        # Deduplicate before admission, then select across all subquestions.
        # Only admitted seeds may expand graph context; discarded documents do
        # not consume graph reads or prompt space.
        seed_sources = list(merged.values())
        from .knowledge_answer_service import eligible_answer_sources

        seed_sources = whole_clauses(eligible_answer_sources(seed_sources), runs)
        eligible = select_answer_sources(seed_sources, limit=len(seed_sources))
        seed_limit = getattr(settings, "A2_ANSWER_SOURCE_LIMIT", 24)
        if generate:
            # Atomic searches improve coverage without multiplying graph expansion.
            groups = 1 + planning.get("seed_group_count", len(planning["queries"]))
            parts = len(planning.get("answer_parts") or planning["queries"])
            seed_limit = min(
                seed_limit,
                max(parts, max(1, int(getattr(settings, "A2_SEEDS_PER_QUESTION", 3))) * groups),
            )
        candidates = select_retrieval_seeds(eligible, limit=seed_limit)
        identity_discovery = dict(
            state="disabled", candidates=0, policy="document_local_graphs_only"
        )
        for item in question_results:
            ordinal = search_queries.index(item["query"])
            item["selected_seeds"] = sum(
                any(h["query"] == ordinal for h in c.get("retrieval_ranks", [])) for c in candidates
            )
        # Only context expansion is document-specific. No second vector lookup.
        candidates_by_version = defaultdict(list)
        for candidate in candidates:
            if candidate.get("source_kind") != "knowledge_text":
                candidates_by_version[candidate.get("version_id")].append(candidate)
        selected_versions = [v for v in versions if v.pk in candidates_by_version]
        details, expanded, matched_nodes = [], [], []
        update_progress(receipt, "reading_graph", documents_total=len(selected_versions))
        for index, version in enumerate(selected_versions, 1):
            ranked = candidates_by_version[version.pk]
            context, coverage = expand_retrieval_context(
                query,
                trees[version.pk],
                version,
                ranked,
                dict(
                    retrieval_mode="unified_corpus",
                    retrieval_streams=diagnostics,
                    reranker_state=reranker_state,
                    rerank_stage="shared_corpus",
                    fusion="equal_weight_rrf",
                ),
                backend=backend,
            )
            expanded.extend(c for c in context if c["expansion_reason"] != "query_match")
            expanded.extend(visual_source_context(ranked, trees[version.pk]["leaves"]))
            details.append(dict(version_id=version.pk, coverage=coverage))
            update_progress(
                receipt,
                "reading_graph",
                documents_done=index,
                documents_total=len(selected_versions),
            )
        # A passage already inside an admitted clause adds nothing to its full text.
        inside = {
            (c.get("version_id"), i) for c in candidates for i in c.get("clause_source_ids", [])
        }
        expanded = [c for c in expanded if (c.get("version_id"), c.get("chunk_id")) not in inside]
        # Other documents reached through citations and GLiNER2-confirmed shared entities, gated by the reranker.
        # trees loads a document's tree only when a link or a confirmed entity reaches it.
        cross_sources, cross_diagnostics = (
            cross_document_context(query, candidates, trees, runs, backend)
            if getattr(settings, "A2_CROSS_DOCUMENT_EXPANSION", True)
            else ([], dict(state="disabled"))
        )
        if isinstance(diagnostics, dict):
            diagnostics["cross_document"] = cross_diagnostics
        known = {
            (c.get("version_id"), c.get("chunk_id")) for c in [*candidates, *expanded]
        } | inside
        expanded.extend(
            c for c in cross_sources if (c.get("version_id"), c.get("chunk_id")) not in known
        )
        if require_knowledge and not candidates:
            raise KnowledgeError(
                "Không tìm được văn bản pháp luật liên quan đến hợp đồng này trong kho."
            )
        results = (
            select_answer_sources(
                [dict(c, expansion_reason="query_match") for c in candidates] + expanded
            )
            if contract is None
            else (
                select_answer_sources(
                    [
                        *contract["sources"],
                        *[dict(c, expansion_reason="query_match") for c in candidates],
                        *expanded,
                    ],
                    limit=len(contract["sources"]) + len(candidates),
                )
            )
        )
        if legal or contract is not None:
            # Each legal source states its status, including any graph context expanded from it.
            stated = knowledge_repository.legal_fields(versions)
            for row in results:
                if row.get("version_id") in stated:
                    row.update(stated[row["version_id"]])
        citations = results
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
        for version in selected_versions:
            matched_nodes.extend(
                matched_structure_nodes(
                    trees[version.pk],
                    [
                        c
                        for c in citations
                        if c.get("version_id") == version.pk
                        and c.get("source_kind") != "knowledge_text"
                    ],
                    version,
                    runs.get(version.pk),
                )
            )
        for citation in citations:
            if citation.get("source_kind") == "knowledge_text":
                matched_nodes.append(
                    dict(
                        node_id=citation.get("graph_node_key", citation["chunk_id"]),
                        title=citation.get("text", "")[:100],
                        kind=citation.get("unit_kind", "expert_text"),
                        evidence_ids=[citation["evidence_id"]],
                        source_url=citation["source_url"],
                        retrieval_basis="unified_knowledge_hit",
                        review_status=citation.get("review_status"),
                    )
                )
        graph_contexts = []
        result = dict(
            success=True,
            results=results,
            citations=citations,
            matched_nodes=matched_nodes[:30],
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
                indexed_versions=len(set(dense_runs)),
                query_planning=planning,
                requested_parts=[p["question"] for p in planning.get("answer_parts", [])]
                or planning["queries"],
                answer_parts=planning.get("answer_parts", []),
                retrieval_questions=question_results,
                source_selection=dict(
                    policy="part_coverage_ranked_novelty_before_graph",
                    eligible_seeds=len(eligible),
                    selected_seeds=len(candidates),
                    seed_limit=seed_limit,
                    omitted_seeds=len(eligible) - len(candidates),
                ),
                shared_entity_discovery=identity_discovery,
                versions_deeply_searched=len(selected_versions),
                latest_versions_only=True,
                identifier_matched_versions=[
                    v.pk for v in versions if f"contract-version-{v.pk}" in matched_documents
                ],
                partial=candidate_count > max(1, int(getattr(settings, "A2_RERANK_CANDIDATES", 20)))
                or len(versions) < total
                or len(eligible) > len(candidates),
                retrieval_streams=diagnostics,
                dense_state=diagnostics["dense"]["state"],
                reranker_state=reranker_state,
                knowledge_records=len(knowledge),
                version_details=details,
                corpus=corpus,
                graph_contexts=graph_contexts,
                external_web_search=False,
            ),
        )
        mark("source_and_graph_expansion")
        result["retrieval_latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
        if generate:
            _log_retrieval(query, citations, result["retrieval_latency_ms"], receipt.pk)
        if generate and reranker_state == "unavailable" and not citations:
            result.update(
                answer="Dịch vụ tìm kiếm nguồn tạm không sẵn sàng. Chưa thể kết luận tài liệu thiếu thông tin; vui lòng thử lại khi dịch vụ hoạt động.",
                generation_status="retrieval_unavailable",
                generation_diagnostics=dict(state="retrieval_unavailable"),
            )
        elif generate:
            from .knowledge_answer_service import answer_from_sources

            result.update(
                answer_from_sources(
                    query,
                    citations,
                    result["context_coverage"],
                    progress=lambda stage: update_progress(receipt, stage),
                    instruction=contract and contract["instruction"],
                )
            )
        mark("answer_generation")
        result["stage_timings_ms"] = timings
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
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
