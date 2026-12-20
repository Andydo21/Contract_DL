"""Build source-bound A2 expert citations and discover indexed structure nodes."""

from urllib.parse import urlencode
import math
from django.conf import settings
from ai.ai_extract.services.document_graph_service import graph_scope
from ai.retrieval.retrieval import evidence_identity, tokens


# Được gọi bởi: knowledge_search_service._retrieve
def select_retrieval_seeds(candidates, limit=None):
    """Chọn các đoạn tốt nhất, sao cho mỗi ý của câu hỏi đều có nguồn và ít bị trùng.

    Cover requested parts, then balance ranked relevance and marginal information.

    Ranks are produced by the existing retrieval/reranker, never inferred from
    document language or domain. Similar passages are downranked, not discarded:
    different versions, quantities, conditions and provenance remain available.
    """
    limit = limit if limit is not None else getattr(settings, "A2_ANSWER_SOURCE_LIMIT", 24)
    # Keep legacy callers' order when they have no cross-query ranking metadata.
    if not any(c.get("retrieval_ranks") for c in candidates):
        return candidates[:limit]
    remaining = list(range(len(candidates)))
    selected, covered, documents = [], set(), set()
    words, parts, relevance, fusion, docs = [], [], [], [], []
    for index, source in enumerate(candidates):
        words.append(set(tokens(source.get("text", ""))))
        parts.append({h["part"] for h in source.get("retrieval_hints", [])})
        ranks = [h["rank"] for h in source.get("retrieval_ranks", [])] or [index + 1]
        relevance.append(max(1 / (1 + math.log2(rank)) for rank in ranks))
        fusion.append(sum(1 / (60 + rank) for rank in ranks))
        docs.append(source.get("document_id") or source.get("version_id"))
    overlap = [0.0] * len(candidates)
    while remaining and len(selected) < limit:
        # Coverage first; novelty adjusts relevance without equal document quotas.
        chosen = max(
            remaining,
            key=lambda i: (
                len(parts[i] - covered),
                relevance[i] - 0.35 * overlap[i] + (0.05 if docs[i] not in documents else 0),
                fusion[i],
            ),
        )
        remaining.remove(chosen)
        selected.append(candidates[chosen])
        covered.update(parts[chosen])
        documents.add(docs[chosen])
        for i in remaining:
            overlap[i] = max(
                overlap[i], len(words[i] & words[chosen]) / max(1, len(words[i] | words[chosen]))
            )
    return selected


# Được gọi bởi: knowledge_search_service._expand_in_documents
def visual_source_context(seeds, leaves):
    """Lấy thêm chữ bên trong và chú thích gần các hình được chọn.

    Keep Surya child text and nearby caption candidates with selected figures."""
    from ai.ai_extract.services.document_graph_service import figure_caption_candidates

    pages = {}
    for leaf in leaves:
        pages.setdefault(leaf.get("page_number"), []).append(leaf)
    output = []
    for figure in seeds:
        if figure.get("layout_type") != "figure" or not figure.get("chunk_id"):
            continue
        page = pages.get(figure.get("page_number"), [])
        meta = figure.get("structure_metadata") or {}
        region = meta.get("surya_region_id")
        target = figure["chunk_id"]
        for leaf in page:
            child = leaf.get("structure_metadata") or {}
            if (
                region
                and child.get("surya_parent_region_id") == region
                and child.get("source_parent_status") != "unresolved"
                and leaf.get("text", "").strip()
                and not leaf.get("retrieval_excluded")
            ):
                output.append(
                    dict(
                        leaf,
                        expansion_reason="visual_source_child",
                        visual_context_links=[dict(figure_chunk_id=target, kind="surya_child")],
                    )
                )
        for candidate_figure, caption, edge in figure_caption_candidates(page):
            if candidate_figure["chunk_id"] == target:
                output.append(
                    dict(
                        caption,
                        expansion_reason="visual_caption_candidate",
                        visual_context_links=[
                            dict(
                                figure_chunk_id=target,
                                kind="nearby_caption_candidate",
                                spatial_relation=edge["kind"],
                            )
                        ],
                    )
                )
    return output


# Được gọi bởi: knowledge_search_service._final_sources, knowledge_search_service._retrieve
def select_answer_sources(candidates, limit=None):
    """Giới hạn số đoạn chính và giữ đủ ngữ cảnh của chúng.

    Bound ranked seeds, preserving all source context of admitted seeds."""
    limit = limit if limit is not None else getattr(settings, "A2_ANSWER_SOURCE_LIMIT", 24)
    matches, context, seen, text_seen = [], [], {}, {}
    for contextual in (False, True):
        for source in candidates:
            identity = evidence_identity(source)
            version = source.get("document_id") or source.get("version_id")
            text_key = (
                version,
                source.get("source_role"),
                source.get("evidence_kind"),
                tuple(source.get("heading_path", [])),
                " ".join(source.get("text", "").split()) or identity,
            )
            is_context = source.get("expansion_reason", "query_match") != "query_match"
            if is_context != contextual:
                continue
            previous = seen.get(identity) or text_seen.get(text_key)
            if previous is not None:
                for key in ("retrieval_hints", "retrieval_ranks", "visual_context_links"):
                    if source.get(key):
                        hints = previous.setdefault(key, [])
                        hints.extend(h for h in source[key] if h not in hints)
                continue
            source = dict(source)
            for key in ("retrieval_hints", "retrieval_ranks"):
                if key in source:
                    source[key] = list(source[key])
            (context if contextual else matches).append(source)
            seen[identity] = text_seen[text_key] = source
    selected = matches[:limit]
    represented = {s.get("document_id") or s.get("version_id") for s in selected}
    selected.extend(
        s for s in context if (s.get("document_id") or s.get("version_id")) in represented
    )
    return [dict(source, evidence_id=f"E{index}") for index, source in enumerate(selected, 1)]


EXPERT_INSTRUCTION = (
    "Distinguish document facts from approved expert opinions. "
    "Expert cases are conditional advice, not facts established by the source document. State their author, "
    "revision and applicability; do not assume they apply to the current document. "
    "Never omit an expert case applicability condition or its verification limits. "
    "Expert units marked draft are unreviewed user submissions, not approved procedures. "
    "Expert questions describe what someone asked, never evidence that its premise is true. "
    "State the author and review status when citing expert submissions; preserve conditions."
)


# Được gọi bởi: contract_search_service.search_contract, knowledge_search_service._matched_nodes
def matched_structure_nodes(tree, citations, version, run=None):
    """Tìm các mục trong cây cấu trúc chứa những đoạn được trích.

    Node lookup through authorized retrieved leaves, not unscoped graph names."""
    by_id = {n["id"]: n for n in tree.get("nodes", [])}
    matches = {}
    scope = (
        graph_scope(run, tree)
        if run and tree.get("graph_index", {}).get("status") == "ready"
        else None
    )
    if scope and tree["graph_index"].get("fingerprint") != scope["fingerprint"]:
        scope = None
    for citation in citations:
        if citation.get("evidence_kind") == "expert_opinion":
            continue
        source_identity = "leaf:" + citation.get("chunk_id", "")
        source_node = dict(
            node_id=source_identity,
            title=citation.get("text", "")[:100] or "Vùng ảnh",
            kind=citation.get("layout_type", "evidence"),
            contract_id=version.contract_id,
            version_id=version.pk,
            evidence_ids=[citation.get("evidence_id")],
            retrieval_basis="retrieved_source_leaf",
            vector_unit="source_leaf",
            vector_index_status=getattr(run, "dense_index_status", "NOT_INDEXED"),
            source_url=citation.get("source_url", ""),
        )
        if scope:
            params = urlencode(
                dict(version_id=version.pk, graph_node=scope["key"] + ":" + source_identity)
            )
            source_node["graph_url"] = (
                f"/ai-extract/contracts/{version.contract_id}/pages/{citation.get('page_number', 1)}/?{params}#neo4j-graph"
            )
        matches.setdefault(source_identity, source_node)
        for identity in citation.get("ancestor_ids", []):
            node = by_id.get(identity)
            if not node or node.get("kind") == "document":
                continue
            item = matches.setdefault(
                identity,
                dict(
                    node_id=identity,
                    title=node["title"],
                    kind=node["kind"],
                    contract_id=version.contract_id,
                    version_id=version.pk,
                    evidence_ids=[],
                    retrieval_basis="retrieved_leaf_ancestor",
                    independently_vectorized=False,
                    source_url=citation.get("source_url", ""),
                ),
            )
            if citation.get("evidence_id") not in item["evidence_ids"]:
                item["evidence_ids"].append(citation.get("evidence_id"))
            if scope:
                page = citation.get("page_number", 1)
                params = urlencode(
                    dict(version_id=version.pk, graph_node=scope["key"] + ":node:" + identity)
                )
                item["graph_url"] = (
                    f"/ai-extract/contracts/{version.contract_id}/pages/{page}/?{params}#neo4j-graph"
                )
    return list(matches.values())[:30]
