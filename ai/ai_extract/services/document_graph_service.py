"""Project source-grounded structure and model-proposed knowledge into Neo4j."""

import math
import hashlib
import json
import logging
import time
from django.conf import settings
from ai.ai_extract import SEMANTIC_RELATIONS, SEMANTIC_EDGE_TYPES
from ai.ai_extract.repositories import document_graph_repository as repository

SOURCE_RELATIONS = {
    "NEXT",
    "CONTAINS",
    "HAS_EVIDENCE",
    "HAS_ROW",
    "HAS_CELL",
    "HAS_VISUAL",
    "APPEARS_IN",
    "LEFT_OF",
    "ABOVE",
}
logger = logging.getLogger(__name__)


def infer_related_passages(
    tree,
    backend=None,
    *,
    candidate_limit=5,
    link_limit=2,
    min_logit=0.0,
    reviewer=None,
    previous=None,
):
    """Build source-to-source retrieval links during ingestion, without an LLM.

    Scores select navigation candidates. They do not establish a reference,
    semantic entailment, entity identity, or the truth of either passage.
    """
    import numpy as np
    from .contract_pipeline_service import HybridBackend
    from .gliner_entity_service import source_retrieval_eligible
    from .gliner_identity_classifier import (
        request_passage_links,
        PASSAGE_REVIEW_SCHEMA,
        passage_link_supported,
        passage_pair_digest,
        MODEL_ID,
        REVISION,
    )

    if (
        type(candidate_limit) is not int
        or not 1 <= candidate_limit <= 20
        or type(link_limit) is not int
        or not 1 <= link_limit <= candidate_limit
        or type(min_logit) not in (int, float)
        or not math.isfinite(min_logit)
    ):
        raise ValueError("Invalid related-passage retrieval policy")
    leaves = [l for l in tree.get("leaves", []) if source_retrieval_eligible(l)]
    if len({l["chunk_id"] for l in leaves}) != len(leaves):
        raise ValueError("Duplicate source passage IDs")
    policy = dict(
        schema="bge-related-passages-v5-topic-reviewed",
        embedding_model="BAAI/bge-m3",
        topic_review_schema=PASSAGE_REVIEW_SCHEMA,
        topic_review_model=MODEL_ID,
        topic_review_revision=REVISION,
        scoring_input="source_text_only",
        duplicate_policy="reject_before_link_creation_and_reject_invalid_publication_batch",
        reranker_model="BAAI/bge-reranker-v2-m3",
        candidate_limit=candidate_limit,
        link_limit=link_limit,
        min_reranker_logit=min_logit,
        semantics="content_similarity_navigation_only",
        score_semantics="reranker_logit_not_reference_or_truth_probability",
    )
    fingerprint = hashlib.sha256(
        json.dumps(
            [
                policy,
                [
                    (l["chunk_id"], l.get("source_chunk_id"), l.get("heading_path", []), l["text"])
                    for l in leaves
                ],
            ],
            ensure_ascii=False,
            sort_keys=True,
        ).encode()
    ).hexdigest()
    # Same passages, headings and policy as the stored result: the links would come out the same.
    if (
        previous
        and previous.get("fingerprint") == fingerprint
        and previous.get("status") in ("complete", "empty")
    ):
        return dict(previous, reused=True)
    result = dict(
        policy,
        status="empty",
        fingerprint=fingerprint,
        source_count=len(leaves),
        candidate_pairs=0,
        links=[],
    )
    if len(leaves) < 2:
        return result
    backend = backend or HybridBackend()
    # Shared document headings can swamp short passages and create spurious links.
    # Score the quoted text itself; preserve headings on the original source nodes.
    texts = [l["text"] for l in leaves]
    vectors = np.asarray(backend.embedding(texts), dtype=np.float32)
    if vectors.shape != (len(leaves), 1024) or not np.isfinite(vectors).all():
        raise ValueError("Invalid related-passage embeddings")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or (norms == 0).any():
        raise ValueError("Empty related-passage embedding")
    vectors = vectors / norms
    groups = []
    bindings = []
    for offset in range(0, len(leaves), 128):
        similarities = vectors[offset : offset + 128] @ vectors.T
        for local, scores in enumerate(similarities):
            i = offset + local
            source = leaves[i]
            source_block = source.get("source_chunk_id")
            choices = [
                j
                for j in np.argsort(-scores, kind="stable")
                if j != i
                and not (source_block and leaves[j].get("source_chunk_id") == source_block)
            ][:candidate_limit]
            if not choices:
                continue
            candidates = [
                dict(leaves[j], heading_path=[], dense_similarity=float(scores[j])) for j in choices
            ]
            groups.append((texts[i], candidates))
            bindings.append(source)
    ranked_groups = backend.rerank_many(groups) if groups else []
    if len(ranked_groups) != len(groups):
        raise ValueError("Incomplete related-passage reranking")
    proposals = []
    for source, (_, candidates), ranked in zip(bindings, groups, ranked_groups):
        originals = {c["chunk_id"]: c for c in candidates}
        if (
            len(ranked) != len(candidates)
            or {c.get("chunk_id") for c in ranked} != set(originals)
            or any(
                type(c.get("neural_logit")) not in (int, float)
                or not math.isfinite(c["neural_logit"])
                for c in ranked
            )
        ):
            raise ValueError("Invalid related-passage ranking")
        selected = [
            c
            for c in sorted(ranked, key=lambda c: c["neural_logit"], reverse=True)
            if c["neural_logit"] >= min_logit
        ][:link_limit]
        for rank, item in enumerate(selected, 1):
            target = originals[item["chunk_id"]]
            proposals.append((source, target, rank, float(item["neural_logit"])))
    pending = []
    pairs = set()
    targets = set()
    rejected = dict(
        self_pair=0, identical_text=0, repeated_target_text=0, reciprocal_or_duplicate=0
    )
    for source, target, rank, logit in sorted(
        proposals, key=lambda p: (-p[3], str(p[0]["chunk_id"]), str(p[1]["chunk_id"]))
    ):
        source_id, target_id = source["chunk_id"], target["chunk_id"]
        reason = repository.passage_pair_rejection(
            source_id, target_id, source["text"], target["text"], pairs, targets
        )
        if reason:
            rejected[reason] += 1
            continue
        pairs.add(frozenset((source_id, target_id)))
        targets.add((source_id, " ".join(target["text"].split())))
        pending.append(
            dict(
                from_id=source_id,
                to_id=target_id,
                quote=source["text"],
                target_quote=target["text"],
                dense_similarity=target["dense_similarity"],
                rerank_logit=logit,
                retrieval_rank=rank,
                origin="bge_passage_retrieval",
                review_status="candidate",
                relation_semantics=policy["semantics"],
                score_semantics=policy["score_semantics"],
            )
        )
    links = []
    reviews = []
    review_pairs = [
        dict(id=str(i), source=l["quote"], target=l["target_quote"]) for i, l in enumerate(pending)
    ]
    for offset in range(0, len(review_pairs), 128):
        batch = review_pairs[offset : offset + 128]
        response = (reviewer or request_passage_links)(batch)
        decisions = response.get("decisions", [])
        if (
            response.get("schema") != PASSAGE_REVIEW_SCHEMA
            or response.get("model") != MODEL_ID
            or response.get("revision") != REVISION
            or len(decisions) != len(batch)
            or {d.get("id") for d in decisions} != {p["id"] for p in batch}
        ):
            raise ValueError("Incomplete passage topic review")
        by_id = {p["id"]: p for p in batch}
        for decision in decisions:
            if (
                decision.get("pair_digest") != passage_pair_digest(by_id[decision["id"]])
                or type(decision.get("accepted")) is not bool
                or decision["accepted"] != passage_link_supported(decision)
            ):
                raise ValueError("Ungrounded or inconsistent passage topic review")
            reviews.append(decision)
            if decision["accepted"]:
                links.append(
                    dict(
                        pending[int(decision["id"])],
                        relation_review_json=json.dumps(
                            dict(
                                schema=PASSAGE_REVIEW_SCHEMA,
                                model=MODEL_ID,
                                revision=REVISION,
                                **decision,
                            ),
                            ensure_ascii=False,
                        ),
                    )
                )
    repository.validate_passage_links(links)
    return dict(
        result,
        status="complete",
        candidate_pairs=sum(len(g[1]) for g in groups),
        links=links,
        rejected_duplicate_candidates=rejected,
        topic_review=dict(
            status="complete",
            decisions=reviews,
            accepted=len(links),
            withheld=len(pending) - len(links),
        ),
    )


def graph_scope(run, tree):
    contract = run.version.contract
    scope = dict(
        company_id=contract.company_id,
        contract_id=contract.pk,
        version_id=run.version_id,
        run_id=run.pk,
        fingerprint=tree.get("source_fingerprint", ""),
    )
    if not scope["company_id"] or not scope["fingerprint"]:
        raise ValueError("Graph requires tenant and source fingerprint")
    scope["key"] = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    return scope


def projection(run, tree):
    from .gliner_entity_service import source_layout_excluded

    scope = graph_scope(run, tree)
    nodes, edges, seen_edges = [], [], set()

    def key(logical):
        return scope["key"] + ":" + logical

    def node(logical, **props):
        nodes.append(dict(key=key(logical), snapshot_key=scope["key"], **props))

    def edge(a, b, kind, predicate="", quote="", source="", origin="source_structure", **metadata):
        record = dict(
            from_key=key(a),
            to_key=key(b),
            type=kind,
            predicate=predicate,
            quote=quote,
            source_leaf_id=source,
            origin=origin,
            **metadata,
        )
        identity = json.dumps(record, sort_keys=True, ensure_ascii=False)
        if identity not in seen_edges:
            edges.append(record)
            seen_edges.add(identity)

    node_ids = {n["id"] for n in tree["nodes"]}
    for n in tree["nodes"]:
        node(
            "node:" + n["id"],
            category="structure",
            title=n.get("title", ""),
            kind=n["kind"],
            origin=n.get("structure_source", "source_structure"),
        )
        if n.get("parent_id") in node_ids:
            model_structure = n.get("structure_source", "").startswith("surya")
            edge(
                "node:" + n["parent_id"],
                "node:" + n["id"],
                "CONTAINS",
                origin="surya_model_structure" if model_structure else "source_structure",
                review_status="unreviewed" if model_structure else "source_extracted",
            )
    leaf_ids = {l["chunk_id"] for l in tree["leaves"]}
    for leaf in tree["leaves"]:
        meta = leaf.get("structure_metadata") or {}
        leaf_props = {
            k: leaf[k]
            for k in (
                "reading_stream_id",
                "reading_stream_kind",
                "reading_stream_status",
                "reading_stream_position",
                "parent_reading_stream_id",
                "reading_document_position",
                "source_reading_stream_id",
                "source_reading_stream_position",
                "source_parent_reading_stream_id",
                "layout_type",
            )
            if k in leaf
        }
        if meta.get("caption_text"):
            leaf_props["caption_text"] = meta["caption_text"]
        if meta.get("in_image_text"):
            leaf_props["in_image_text_json"] = json.dumps(meta["in_image_text"], ensure_ascii=False)
        if meta.get("summary_description"):
            leaf_props["summary_description"] = meta["summary_description"]
        if meta.get("table_structure_status"):
            leaf_props["table_structure_status"] = meta["table_structure_status"]
            warnings = (meta.get("table_structure_review") or {}).get("structure_warnings") or []
            if warnings:
                leaf_props["table_structure_warnings"] = warnings
            if meta["table_structure_status"] == "unresolved":
                leaf_props["table_structure_reason"] = meta.get("table_structure_review", {}).get(
                    "reason", ""
                )
        node(
            "leaf:" + leaf["chunk_id"],
            category="evidence",
            leaf_id=leaf["chunk_id"],
            source_id=leaf.get("source_chunk_id", ""),
            text=leaf["text"],
            page_number=leaf.get("page_number", 1),
            bbox_json=json.dumps(leaf.get("bbox", [])),
            image_path=leaf.get("image_path", ""),
            **leaf_props,
        )
        # Ancestors reach this source through CONTAINS; bind only its nearest
        # owner instead of repeating the same evidence edge at every level.
        owner = next((a for a in reversed(leaf.get("ancestor_ids", [])) if a in node_ids), None)
        if owner is not None:
            predicted = (leaf.get("structure_metadata") or {}).get(
                "layout_source"
            ) == "surya" and owner != "root"
            edge(
                "node:" + owner,
                "leaf:" + leaf["chunk_id"],
                "HAS_EVIDENCE",
                origin="surya_heading_sequence" if predicted else "source_structure",
                review_status="unreviewed" if predicted else "source_extracted",
            )
    # Surya-supplied parent bindings are structural evidence, not semantic
    # assertions. Do not infer an association for captions without a parent.
    figures = {}
    for leaf in tree["leaves"]:
        meta = leaf.get("structure_metadata") or {}
        if leaf.get("layout_type") == "figure" and meta.get("surya_region_id"):
            figures.setdefault((leaf.get("page_number"), meta["surya_region_id"]), []).append(leaf)
    for child in tree["leaves"]:
        meta = child.get("structure_metadata") or {}
        parent = meta.get("surya_parent_region_id")
        if (
            not parent
            or meta.get("source_parent_status") == "unresolved"
            or not child.get("text", "").strip()
            or child.get("retrieval_excluded")
        ):
            continue
        for figure in figures.get((child.get("page_number"), parent), []):
            edge(
                "leaf:" + figure["chunk_id"],
                "leaf:" + child["chunk_id"],
                "HAS_FIGURE_TEXT",
                "surya_parent",
                child["text"],
                figure["chunk_id"],
                "surya_source_parent",
                target_source_leaf_id=child["chunk_id"],
                review_status="unreviewed",
                relation_semantics="source_parent_not_verified_reference",
            )
    for figure, caption, spatial in figure_caption_candidates(tree.get("leaves", [])):
        edge(
            "leaf:" + figure["chunk_id"],
            "leaf:" + caption["chunk_id"],
            "FIGURE_CAPTION_CANDIDATE",
            "nearby_caption_candidate",
            caption["text"],
            figure["chunk_id"],
            "source_bbox_neighbor_candidate",
            target_source_leaf_id=caption["chunk_id"],
            review_status="candidate",
            relation_semantics="layout_proximity_only_not_verified_ownership",
        )
    originals = {l["chunk_id"]: l for l in tree["leaves"]}
    knowledge = tree.get("knowledge_graph", {})
    entities = {e["key"]: e for e in knowledge.get("entities", [])}
    contract = tree.get("contract_clauses") or {}
    contract_current = contract.get("status") == "complete" and contract.get(
        "source_fingerprint"
    ) == tree.get("source_fingerprint")
    entity_nodes = {}
    entity_groups = {}
    for entity in entities.values():
        logical = "entity:" + str(entity.get("canonical_key") or entity["key"])
        entity_nodes[entity["key"]] = logical
        entity_groups.setdefault(logical, []).append(entity)
    for logical, occurrences in entity_groups.items():
        first = occurrences[0]
        node(
            logical,
            category="entity",
            kind="entity",
            name=first["name"],
            occurrence_count=len(occurrences),
            occurrences_json=json.dumps(
                [
                    {
                        k: e.get(k)
                        for k in ("key", "name", "source_ids", "start", "end", "confidence")
                    }
                    for e in occurrences
                ],
                ensure_ascii=False,
            ),
            origin="gliner_source_span",
            review_status="unreviewed",
        )
        for entity in occurrences:
            for source in entity["source_ids"]:
                if source in leaf_ids and not source_layout_excluded(originals[source]):
                    edge(
                        "leaf:" + source,
                        logical,
                        "MENTIONS",
                        quote=entity["name"],
                        source=source,
                        origin=entity.get("origin", "source_structure"),
                        review_status="unreviewed",
                        occurrence_key=entity["key"],
                        from_char_start=entity.get("start"),
                        from_char_end=entity.get("end"),
                        confidence=entity.get("confidence"),
                    )
    # Look-alike names the identity stage could not settle stay two nodes, joined by a candidate edge that the
    # answering model judges from both passages (as REFERENCES_UNCERTAIN).
    for row in (tree.get("identity_resolution") or {}).get("look_alike", []):
        keys = row.get("keys") or []
        a, b = (entity_nodes.get(keys[0]), entity_nodes.get(keys[1])) if len(keys) == 2 else (None, None)
        if row.get("decision") == "uncertain" and a and b and a != b:
            edge(
                a,
                b,
                "SAME_AS_UNCERTAIN",
                "same_as_uncertain",
                " / ".join(row["names"]),
                origin="look_alike_identity",
                review_status="candidate",
                rerank_logit=row.get("rerank"),
                identity_model_status=row.get("gliner2", ""),
            )
    from .gliner_entity_service import CHECKED_LINK_METHODS

    for link in knowledge.get("source_relations", []):
        if link["from_id"] in leaf_ids and link["to_id"] in leaf_ids:
            typed = link.get("origin") in {
                "gliner_relex_source_span",
                "gliner2_described_relation",
                "gliner2_layout_reference",
            }
            kind = SEMANTIC_RELATIONS.get(link["kind"], "RELATED") if typed else "RELATED"
            a, b = entities.get(link.get("from_key"), {}), entities.get(link.get("to_key"), {})
            described = link.get("link_method") in CHECKED_LINK_METHODS
            if described and kind == "REFERENCES":
                kind = "REFERENCES_UNCERTAIN"
            edge(
                "leaf:" + link["from_id"],
                "leaf:" + link["to_id"],
                kind,
                link["kind"],
                link["from_quote"],
                link["from_id"],
                link["origin"],
                target_quote=link["to_quote"],
                review_status="candidate" if described else "unreviewed",
                link_method=link.get("link_method", ""),
                target_source_leaf_id=link["to_id"],
                confidence=link.get("confidence"),
                reference_type=link.get("reference_type", ""),
                mention=link.get("mention"),
                matched_title=link.get("matched_title"),
                rerank_logit=link.get("rerank_logit"),
                endpoint_confidences_json=json.dumps(link.get("endpoint_confidences", {})),
                score_semantics=link.get("score_semantics", "legacy_model_score"),
                from_char_start=a.get("start", link.get("from_char_start")),
                from_char_end=a.get("end", link.get("from_char_end")),
                to_char_start=b.get("start", link.get("to_char_start")),
                to_char_end=b.get("end", link.get("to_char_end")),
            )
    leaf_map = {leaf["chunk_id"]: leaf for leaf in tree.get("leaves", [])}
    passage_links = tree.get("related_passages", {}).get("links", [])
    for link in passage_links:
        source, target = leaf_map.get(link.get("from_id")), leaf_map.get(link.get("to_id"))
        if (
            not source
            or not target
            or source["chunk_id"] == target["chunk_id"]
            or link.get("quote") != source["text"]
            or link.get("target_quote") != target["text"]
            or any(
                type(link.get(k)) not in (int, float) or not math.isfinite(link[k])
                for k in ("dense_similarity", "rerank_logit")
            )
        ):
            raise ValueError(
                "Related-passage edge must bind both original sources and finite relevance scores"
            )
    repository.validate_passage_links(passage_links)
    for link in passage_links:
        source, target = leaf_map[link["from_id"]], leaf_map[link["to_id"]]
        edge(
            "leaf:" + source["chunk_id"],
            "leaf:" + target["chunk_id"],
            "RELATED_PASSAGE",
            "content_related",
            source["text"],
            source["chunk_id"],
            "bge_passage_retrieval",
            target_quote=target["text"],
            target_source_leaf_id=target["chunk_id"],
            review_status="candidate",
            dense_similarity=link["dense_similarity"],
            rerank_logit=link["rerank_logit"],
            retrieval_rank=link["retrieval_rank"],
            relation_review_json=link.get("relation_review_json"),
            relation_semantics="content_similarity_navigation_only",
            score_semantics="reranker_logit_not_reference_or_truth_probability",
        )
    append_layout_edges(tree, node, edge)
    edges = compact_relations(edges)
    if contract_current:

        def link(a, b, kind, **metadata):
            edges.append(
                dict(
                    from_key=key(a),
                    to_key=key(b),
                    type=kind,
                    predicate="",
                    quote="",
                    source_leaf_id="",
                    origin="gliner_contract_clause",
                    **metadata,
                )
            )

        existing = {n["key"] for n in nodes}
        for ordinal, clause in enumerate(contract["clauses"]):
            node(
                f"clause:{ordinal}",
                category="contract_clause",
                kind=clause["clause_type"],
                title=clause["title"],
                content=clause["content"],
                ordinal=ordinal,
            )
            if "root" in node_ids:
                link("node:root", f"clause:{ordinal}", "HAS_CLAUSE")
            blocks = []
            for leaf_id in clause["source_ids"]:
                if leaf_id in leaf_ids:
                    link(f"clause:{ordinal}", "leaf:" + leaf_id, "HAS_EVIDENCE")
                    leaf = originals[leaf_id]
                    block = f"layout-block:{leaf.get('page_number', 1)}:{leaf.get('source_chunk_id') or leaf_id}"
                    if key(block) in existing and block not in blocks:
                        blocks.append(block)
                        # A clause running over several Surya blocks is contained by each of them.
                        link(block, f"clause:{ordinal}", "CONTAINS")
    return scope, nodes, edges


def compact_relations(edges):
    """Remove redundant graph paths without inferring new semantic facts.

    Directional geometry and bounding boxes remain available. A generic
    association is redundant only when its full evidence and qualifiers match
    a specific assertion; sharing endpoints alone is not sufficient.
    """

    def assertion(edge):
        return json.dumps(
            {k: v for k, v in edge.items() if k != "type"}, sort_keys=True, ensure_ascii=False
        )

    specific = {assertion(e) for e in edges if e["type"] in SEMANTIC_EDGE_TYPES}
    return [
        e
        for e in edges
        if e["type"] != "NEAR"
        and not (e["type"] == "RELATED" and assertion(e) in specific)
    ]


def sync_graph(run):
    tree = run.structure
    if not getattr(settings, "A3_GRAPH_ENABLED", False):
        return dict(status="disabled")
    if not getattr(settings, "NEO4J_URI", "") or not getattr(settings, "NEO4J_PASSWORD", ""):
        return dict(status="not_configured")
    try:
        if getattr(settings, "A3_KNOWLEDGE_ENABLED", False):
            validate_prepared(tree)
        scope, nodes, edges = projection(run, tree)
        identity = tree.get("identity_resolution")
        if tree.get("pregraph_analysis") and identity:
            scope.update(
                identity_prepared=True,
                entity_compacted=True,
                entity_resolution_result=json.dumps(
                    {
                        k: identity[k]
                        for k in (
                            "schema",
                            "status",
                            "model",
                            "revision",
                            "mentions",
                            "linked",
                            "unresolved",
                            "canonical_entities",
                        )
                    },
                    ensure_ascii=False,
                ),
            )
        from neo4j.exceptions import ServiceUnavailable, SessionExpired, TransientError

        for attempt in range(3):
            try:
                repository.replace_snapshot(scope, nodes, edges)
                break
            except (ServiceUnavailable, SessionExpired, TransientError):
                if attempt == 2:
                    raise
                logger.warning(
                    "Neo4j graph publication failed temporarily; retry %s/2",
                    attempt + 1,
                    exc_info=True,
                )
                time.sleep(2**attempt)
        return dict(
            status="ready",
            fingerprint=scope["fingerprint"],
            nodes=len(nodes),
            edges=len(edges),
            entity_nodes=sum(n.get("category") == "entity" for n in nodes),
            entity_occurrences=len(tree.get("knowledge_graph", {}).get("entities", [])),
            structure_review="not_requested",
        )
    except Exception as exc:
        logger.exception("Neo4j graph publication failed for run %s", getattr(run, "id", None))
        return dict(status="unavailable", error_type=type(exc).__name__)


def cleanup_old_run_graphs(run):
    """Only a persisted completed run with a ready graph may retire history."""
    if run.status != "COMPLETED" or run.structure.get("graph_index", {}).get("status") != "ready":
        return dict(status="skipped", deleted_snapshots=0)
    try:
        scope = graph_scope(run, run.structure)
        if run.structure["graph_index"].get("fingerprint") != scope["fingerprint"]:
            return dict(status="skipped_stale_graph", deleted_snapshots=0)
        return dict(status="completed", deleted_snapshots=repository.prune_old_runs(scope))
    except Exception as error:
        # Cleanup failure must not turn a successfully persisted extraction
        # into FAILED. A later successful run can retry the scoped deletion.
        return dict(status="failed", error_type=type(error).__name__)


def read_context_graph(run, tree, selected, seed_ids=None):
    """Hydrate stored edge identities from current A3 data, never Neo4j text."""
    empty = dict(state="not_indexed", nodes=[], edges=[], partial=False)
    if (
        not getattr(settings, "A3_GRAPH_ENABLED", False)
        or tree.get("graph_index", {}).get("status") != "ready"
    ):
        return empty
    try:
        scope = graph_scope(run, tree)
        if tree["graph_index"].get("fingerprint") != scope["fingerprint"]:
            return dict(empty, state="stale")
        selected_ids = {leaf["chunk_id"] for leaf in selected}
        if not selected_ids:
            return dict(empty, state="empty")
        stored = repository.context_edges(
            scope,
            sorted(selected_ids),
            seed_ids=sorted(selected_ids if seed_ids is None else selected_ids & set(seed_ids)),
        )
        _, nodes, edges = projection(run, tree)
        identity = lambda edge: (
            edge["from_key"],
            edge["to_key"],
            edge["type"],
            edge.get("predicate", ""),
            edge.get("source_leaf_id", ""),
        )
        current_edges = {}
        for edge in edges:
            current_edges.setdefault(identity(edge), []).append(edge)
        accepted = []
        seen = set()
        for stored_edge in stored["edges"]:
            for edge in current_edges.get(identity(stored_edge), []):
                if stored_edge.get("occurrence_key") and stored_edge["occurrence_key"] != edge.get(
                    "occurrence_key"
                ):
                    continue
                signature = json.dumps(edge, sort_keys=True, ensure_ascii=False)
                if signature not in seen:
                    accepted.append(edge)
                    seen.add(signature)
        node_map = {node["key"]: node for node in nodes}
        bindings = {
            node["key"]: {node["leaf_id"]} & selected_ids
            for node in nodes
            if node.get("category") == "evidence"
        }
        # Bind headings, table cells and image/object context to actual source
        # leaves. CONTAINS propagates up only; root membership never binds all
        # children to the same paragraph.
        while True:
            changed = False
            for edge in edges:
                a, b, kind = edge["from_key"], edge["to_key"], edge["type"]
                pairs = (
                    [(a, b)]
                    if kind in {"HAS_EVIDENCE", "CONTAINS"}
                    else [(b, a)]
                    if kind in {"MENTIONS", "HAS_VISUAL", "EXPLAINS", "HAS_ROW", "HAS_CELL"}
                    else [(a, b)]
                    if kind == "APPEARS_IN" and node_map[a].get("category") == "visual_object"
                    else []
                )
                for target, origin in pairs:
                    before = len(bindings.setdefault(target, set()))
                    bindings[target].update(bindings.get(origin, set()))
                    changed |= len(bindings[target]) != before
            if not changed:
                break
        keys = sorted(
            {
                edge[side]
                for edge in accepted
                for side in ("from_key", "to_key")
                if bindings.get(edge[side])
            }
            | {
                key
                for key, node in node_map.items()
                if node.get("category") == "evidence" and bindings.get(key)
            }
        )
        aliases = {key: f"v{run.version_id}:n{i}" for i, key in enumerate(keys, 1)}
        result_nodes = []
        for key in keys:
            node = node_map[key]
            item = dict(
                id=aliases[key],
                kind=node.get("kind") or node["category"],
                label=node.get("title")
                or node.get("name")
                or node.get("text", "")
                or node.get("source_id")
                or node["category"],
                source_leaf_ids=sorted(bindings[key]),
                origin=node.get("origin", "source_structure"),
            )
            if node.get("bbox_json"):
                item["bbox"] = json.loads(node["bbox_json"])
            for field in (
                "page_number",
                "image_path",
                "reading_stream_id",
                "reading_stream_kind",
                "reading_stream_status",
                "reading_stream_position",
                "parent_reading_stream_id",
                "reading_document_position",
                "table_structure_status",
                "table_structure_reason",
            ):
                if field in node:
                    item[field] = node[field]
            if node.get("row_index") is not None:
                item["row"] = node["row_index"]
            if node.get("column_index") is not None:
                item["column"] = node["column_index"]
            for field in ("rowspan", "colspan", "header"):
                if node.get(field) is not None:
                    item[field] = node[field]
            result_nodes.append(item)
        result_edges = []
        for edge in accepted:
            if edge["from_key"] not in aliases or edge["to_key"] not in aliases:
                continue
            item = dict(
                from_id=aliases[edge["from_key"]],
                to_id=aliases[edge["to_key"]],
                type=edge["type"],
                predicate=edge.get("predicate", ""),
                origin=edge.get("origin", "source_structure"),
                review_status=edge.get(
                    "review_status",
                    "unreviewed"
                    if edge["type"] in ("RELATED", "EXPLAINS", *SEMANTIC_EDGE_TYPES)
                    else "source_extracted",
                ),
                source_leaf_ids=[edge["source_leaf_id"]]
                if edge.get("source_leaf_id") in selected_ids
                else [],
            )
            target = edge.get("target_source_leaf_id")
            if target in selected_ids and target not in item["source_leaf_ids"]:
                item["source_leaf_ids"].append(target)
            for field in (
                "quote",
                "target_quote",
                "confidence",
                "polarity",
                "modality",
                "condition_quotes",
                "scope_quote",
                "qualification_quote",
                "relation_review_json",
                "reading_stream_id",
                "occurrence_key",
                "from_char_start",
                "from_char_end",
                "to_char_start",
                "to_char_end",
                "dense_similarity",
                "rerank_logit",
                "retrieval_rank",
                "relation_semantics",
                "score_semantics",
                "mention",
                "matched_title",
            ):
                if (
                    edge.get(field)
                    or field
                    in {
                        "from_char_start",
                        "from_char_end",
                        "to_char_start",
                        "to_char_end",
                        "dense_similarity",
                        "rerank_logit",
                        "retrieval_rank",
                    }
                    and edge.get(field) is not None
                ):
                    item[field] = edge[field]
            result_edges.append(item)
        return dict(
            state="ready",
            version_id=run.version_id,
            run_id=run.pk,
            retrieved_edges=len(stored["edges"]),
            delivered_edges=len(result_edges),
            delivered_nodes=len(result_nodes),
            seed_leaf_ids=sorted(
                selected_ids if seed_ids is None else selected_ids & set(seed_ids)
            ),
            context_scope="direct_seed_relations_and_source_paths",
            nodes=result_nodes,
            edges=result_edges,
            omitted_edges=len(stored["edges"]) - len(result_edges),
            partial=stored["truncated"] or len(result_edges) < len(stored["edges"]),
            policy="source_bound_graph_context_not_verified_semantic_truth",
        )
    except Exception as error:
        return dict(empty, state="unavailable", error_type=type(error).__name__)


# Such a neighbour must also be relevant to the question: sharing a party, a name, a page position
# or a topic does not connect two passages by itself. "cá nhân" names one concept in a law, not one
# person, and links dozens of articles. Any other link to it admits it directly.
QUERY_GATED_REASONS = {
    "retrieval_similarity",
    "shared_party_mention",
    "shared_entity_mention",
    "spatial_candidate",
}


def expand_graph(run, tree, seeds):
    """Rehydrate current authorized leaves; never trust graph text as evidence."""
    status = tree.get("graph_index", {}).get("status", "not_indexed")
    if not getattr(settings, "A3_GRAPH_ENABLED", False) or status != "ready" or not seeds:
        return tree, dict(state=status, candidates=0)
    try:
        scope = graph_scope(run, tree)
        if tree["graph_index"].get("fingerprint") != scope["fingerprint"]:
            return tree, dict(state="stale", candidates=0)
        rows = repository.neighbors(scope, [s["chunk_id"] for s in seeds])
        allowed = {leaf["chunk_id"] for leaf in tree["leaves"]}
        seed_ids = {s["chunk_id"] for s in seeds}
        by_seed = {seed: [] for seed in seed_ids}
        reasons = {}
        seed_reasons = {}
        for row in rows:
            seed, target = row.get("seed_id"), row.get("leaf_id")
            if seed in by_seed and target in allowed and target not in by_seed[seed]:
                by_seed[seed].append(target)
            if seed in by_seed and target in allowed:
                reasons.setdefault(target, set()).add(row.get("reason", "source_relation"))
                seed_reasons.setdefault(seed, {}).setdefault(target, set()).add(
                    row.get("reason", "source_relation")
                )
        similarity_only = {target for target, why in reasons.items() if why <= QUERY_GATED_REASONS}
        reference_only = {
            target for target, why in reasons.items() if why == {"described_reference"}
        }
        related = {target for targets in by_seed.values() for target in targets}
        leaves = [
            dict(
                leaf,
                graph_related_chunk_ids=by_seed[leaf["chunk_id"]],
                graph_relation_reasons={
                    target: sorted(why)
                    for target, why in seed_reasons.get(leaf["chunk_id"], {}).items()
                },
                graph_similarity_only_chunk_ids=sorted(
                    similarity_only & set(by_seed[leaf["chunk_id"]])
                ),
                graph_described_reference_chunk_ids=sorted(
                    reference_only & set(by_seed[leaf["chunk_id"]])
                ),
            )
            if leaf["chunk_id"] in by_seed
            else leaf
            for leaf in tree["leaves"]
        ]
        return dict(tree, leaves=leaves), dict(
            state="ready",
            candidates=len(related),
            seed_neighbors=by_seed,
            unreviewed_relations_retrieval_only=True,
        )
    except Exception as exc:
        return tree, dict(state="unavailable", candidates=0, error_type=type(exc).__name__)


def valid_bbox(box):
    if not isinstance(box, list) or len(box) != 4:
        raise ValueError("Expected an image-normalized bounding box")
    if any(
        isinstance(v, bool)
        or not isinstance(v, (int, float))
        or not math.isfinite(v)
        or not 0 <= v <= 1000
        for v in box
    ):
        raise ValueError("Invalid bounding box coordinates")
    if box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("Empty or reversed bounding box")
    return box


def spatial_relations(objects, near_distance=80):
    """Local, aligned, unobstructed neighbors; never semantic connectivity.

    Coordinates are normalized to 0..1000. Keep one nearest right/below
    neighbor per box, and at most two mutual NEAR neighbors per box.
    """
    if not math.isfinite(near_distance) or not 0 <= near_distance <= 300:
        raise ValueError("Invalid adjacency threshold")
    boxes = [valid_bbox(obj["bbox"]) for obj in objects]
    nearest, nearby = {}, {i: [] for i in range(len(objects))}

    def blocked(source, target, corridor):
        return any(
            k not in (source, target)
            and min(c[2], corridor[2]) > max(c[0], corridor[0])
            and min(c[3], corridor[3]) > max(c[1], corridor[1])
            for k, c in enumerate(boxes)
        )

    def directional(source, target, kind):
        a, b = boxes[source], boxes[target]
        if kind == "LEFT_OF":
            gap = b[0] - a[2]
            lo, hi = max(a[1], b[1]), min(a[3], b[3])
            overlap = (hi - lo) / min(a[3] - a[1], b[3] - b[1])
            corridor = [a[2], lo, b[0], hi]
        else:
            gap = b[1] - a[3]
            lo, hi = max(a[0], b[0]), min(a[2], b[2])
            overlap = (hi - lo) / min(a[2] - a[0], b[2] - b[0])
            corridor = [lo, a[3], hi, b[1]]
        if not 0 <= gap <= near_distance or overlap < 0.5:
            return
        # Another block in the shared corridor separates these endpoints.
        if blocked(source, target, corridor):
            return
        rank = (gap, -overlap, str(objects[target]["key"]))
        key = (source, kind)
        if key not in nearest or rank < nearest[key][0]:
            nearest[key] = (rank, target)

    for i, a in enumerate(boxes):
        for j in range(i + 1, len(boxes)):
            b = boxes[j]
            if a[2] <= b[0]:
                directional(i, j, "LEFT_OF")
            elif b[2] <= a[0]:
                directional(j, i, "LEFT_OF")
            if a[3] <= b[1]:
                directional(i, j, "ABOVE")
            elif b[3] <= a[1]:
                directional(j, i, "ABOVE")
            dx, dy = max(a[0] - b[2], b[0] - a[2], 0), max(a[1] - b[3], b[1] - a[3], 0)
            overlaps = min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])
            distance = math.hypot(dx, dy)
            if not overlaps and distance <= near_distance:
                x = sorted((min(a[2], b[2]), max(a[0], b[0])))
                y = sorted((min(a[3], b[3]), max(a[1], b[1])))
                if not blocked(i, j, [x[0], y[0], x[1], y[1]]):
                    nearby[i].append((distance, str(objects[j]["key"]), j))
                    nearby[j].append((distance, str(objects[i]["key"]), i))
    close = {i: {row[2] for row in sorted(rows)[:2]} for i, rows in nearby.items()}
    pairs = [(i, target, kind) for (i, kind), (_, target) in nearest.items()]
    directional_pairs = {frozenset((i, j)) for i, j, _ in pairs}
    pairs.extend(
        (i, j, "NEAR")
        for i, targets in close.items()
        for j in targets
        if str(objects[i]["key"]) < str(objects[j]["key"])
        and i in close[j]
        and frozenset((i, j)) not in directional_pairs
    )
    return [
        dict(
            from_key=objects[i]["key"],
            to_key=objects[j]["key"],
            kind=kind,
            origin="local_bbox_neighbors_not_semantics",
            review_status="unreviewed",
            threshold=near_distance,
        )
        for i, j, kind in sorted(
            pairs, key=lambda p: (str(objects[p[0]]["key"]), str(objects[p[1]]["key"]), p[2])
        )
    ]


def figure_caption_candidates(leaves):
    """Offer nearby text as unverified layout candidates, never as ownership."""
    pages = {}
    for leaf in leaves:
        if leaf.get("layout_type") not in {
            "figure",
            "figure_caption",
            "paragraph",
            "title",
            "list_item",
            "list_group",
            "footnote",
            "code",
            "formula",
        }:
            continue
        box = leaf.get("bbox") or []
        if (
            len(box) != 4
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
            or not (0 <= box[0] < box[2] <= 1000 and 0 <= box[1] < box[3] <= 1000)
        ):
            continue
        pages.setdefault(leaf.get("page_number"), []).append(leaf)
    result = []
    for page in pages.values():
        by_id = {leaf["chunk_id"]: leaf for leaf in page}
        figure_regions = {
            (leaf.get("structure_metadata") or {}).get("surya_region_id")
            for leaf in page
            if leaf.get("layout_type") == "figure"
        }
        figure_regions.discard(None)
        for relation in spatial_relations(
            [dict(key=leaf["chunk_id"], bbox=leaf["bbox"]) for leaf in page]
        ):
            a, b = by_id[relation["from_key"]], by_id[relation["to_key"]]
            if (a.get("layout_type") == "figure") == (b.get("layout_type") == "figure"):
                continue
            figure, caption = (a, b) if a["layout_type"] == "figure" else (b, a)
            meta = caption.get("structure_metadata") or {}
            if (
                caption.get("text", "").strip()
                and not caption.get("retrieval_excluded")
                and meta.get("surya_parent_region_id") not in figure_regions
            ):
                result.append((figure, caption, relation))
    return result


def append_layout_edges(tree, node, edge):
    pages, spatial_pages, blocks, tables, created, contained = {}, {}, {}, {}, set(), set()
    row_sources = []
    table_sources = {}
    structure_nodes = {n["id"]: n for n in tree.get("nodes", [])}
    owner_sources = {}
    for leaf in tree.get("leaves", []):
        owner_sources.setdefault(leaf.get("node_id"), set()).add(
            leaf.get("source_chunk_id") or leaf["chunk_id"]
        )

    def add(identity, **props):
        if identity not in created:
            node(identity, **props)
            created.add(identity)

    for leaf in tree.get("leaves", []):
        page = leaf.get("page_number", 1)
        image = leaf.get("page_image_path") or leaf.get("image_path")
        if image:
            image_id = "layout-image:" + hashlib.sha256(image.encode()).hexdigest()
            add(image_id, category="source_image", image_path=image, page_number=page)
            edge("leaf:" + leaf["chunk_id"], image_id, "HAS_VISUAL", origin="source_image_path")
        source = str(leaf.get("source_chunk_id") or leaf["chunk_id"])
        identity = f"layout-block:{page}:{source}"
        box = leaf.get("bbox") or []
        if (
            identity not in blocks
            and len(box) == 4
            and box[0] < box[2]
            and box[1] < box[3]
            and all(0 <= x <= 1000 for x in box)
        ):
            source_metadata = leaf.get("structure_metadata") or {}
            blocks[identity] = dict(
                key=identity,
                bbox=box,
                stream_id=leaf.get("reading_stream_id"),
                order_unresolved=source_metadata.get("reading_order_unresolved", False)
                or leaf.get("reading_stream_status") == "unresolved",
                order_source=source_metadata.get("reading_order_source", ""),
                rank=source_metadata.get("reading_order"),
            )
            add(
                identity,
                category="layout_block",
                kind=leaf.get("layout_type", "paragraph"),
                bbox_json=json.dumps(box),
                page_number=page,
                image_path=image or "",
                reading_order=source_metadata.get("reading_order"),
                reading_order_source=source_metadata.get("reading_order_source", ""),
                reading_order_scope=source_metadata.get("reading_order_scope", "page"),
                reading_order_unresolved=blocks[identity]["order_unresolved"],
                **{
                    k: leaf[k]
                    for k in (
                        "reading_stream_id",
                        "reading_stream_kind",
                        "reading_stream_status",
                        "reading_stream_position",
                        "parent_reading_stream_id",
                        "reading_document_position",
                    )
                    if k in leaf
                },
            )
            if image:
                edge(identity, image_id, "APPEARS_IN", origin="source_page_coordinates")
            # Page reading and reading inside each picture are separate sequences.
            scope = (
                source_metadata.get("reading_order_scope")
                or source_metadata.get("surya_parent_region_id")
                or "page"
            )
            pages.setdefault(
                (page, image or "", leaf.get("reading_stream_id") or scope), []
            ).append(blocks[identity])
            spatial_pages.setdefault((page, image or ""), []).append(blocks[identity])
        if identity in blocks:
            edge(identity, "leaf:" + leaf["chunk_id"], "HAS_EVIDENCE", origin="source_block_id")
        metadata = leaf.get("structure_metadata") or {}
        if metadata.get("ocr_status") in {"failed", "rejected", "empty", "unresolved"}:
            continue
        if metadata.get("table_structure_status") in {
            "unresolved",
            "unavailable",
            "rejected",
            "failed",
        }:
            continue
        rows = metadata.get("table_rows")
        if not rows and isinstance(metadata.get("table_values"), list):
            rows = [metadata["table_values"]]
        if not isinstance(rows, list) or not rows:
            continue
        owner = structure_nodes.get(leaf.get("node_id"), {})
        native_owner = owner.get("kind") == "table" and owner_sources.get(owner["id"]) == {source}
        table_id = (
            "node:" + owner["id"]
            if native_owner
            else f"layout-table:{page}:" + str(metadata.get("table_id") or source)
        )
        model_cells = metadata.get("table_header_origin") in {
            "surya_html_unreviewed",
            "surya_cell_source_headers_unreviewed",
        }
        cell_origin = (
            "surya_cell_ocr"
            if metadata.get("table_structure_status") == "cell_aware"
            else "surya_html"
            if metadata.get("table_header_origin") == "surya_html_unreviewed"
            else "granite_table_values_source_aligned"
            if model_cells
            else "source_table_cells"
        )
        cell_review = "unreviewed" if model_cells else "source_extracted"
        if not native_owner:
            add(table_id, category="table", origin=cell_origin, review_status=cell_review)
        if not native_owner:
            edge(table_id, "leaf:" + leaf["chunk_id"], "HAS_EVIDENCE", origin=cell_origin)
        table_sources.setdefault(table_id, set()).add(leaf["chunk_id"])
        if identity in blocks and (identity, table_id) not in contained:
            contained.add((identity, table_id))
            edge(identity, table_id, "CONTAINS", origin="source_table_block")
        for i, values in enumerate(rows):
            if not isinstance(values, list):
                continue
            row_index = metadata.get("table_row", i + 1) if len(rows) == 1 else i + 1
            row_id = f"{table_id}:row:{row_index}"
            if row_id in tables:
                continue
            tables[row_id] = True
            add(
                row_id,
                category="table_row",
                row_index=row_index,
                origin=cell_origin,
                review_status=cell_review,
            )
            edge(table_id, row_id, "HAS_ROW", origin=cell_origin, review_status=cell_review)
            row_sources.append((table_id, row_id, leaf["chunk_id"]))
            explicit = metadata.get("table_cells")
            cells = (
                [c for c in explicit if c["row"] == row_index]
                if isinstance(explicit, list)
                else [dict(column=col, text=value) for col, value in enumerate(values, 1)]
            )
            for cell in cells:
                col, value = cell["column"], cell["text"]
                cell_id = f"{row_id}:cell:{col}"
                add(
                    cell_id,
                    category="table_cell",
                    row_index=row_index,
                    column_index=col,
                    bbox_json=json.dumps(cell["bbox"])
                    if metadata.get("table_cell_bbox_scope") == "page_normalized_1000"
                    and cell.get("bbox")
                    else None,
                    page_number=page,
                    image_path=image or "",
                    header=cell.get("header") if type(cell.get("header")) is bool else None,
                    rowspan=cell.get("rowspan", 1),
                    colspan=cell.get("colspan", 1),
                    table_leaf_id=leaf["chunk_id"],
                    text=str(value or ""),
                    origin=cell_origin,
                    review_status=cell_review,
                )
                edge(row_id, cell_id, "HAS_CELL", origin=cell_origin, review_status=cell_review)
    # A one-source table already identifies every row's source. With multiple
    # source fragments retain row bindings to avoid mixing their provenance.
    for table_id, row_id, source_id in row_sources:
        if len(table_sources[table_id]) > 1:
            edge(row_id, "leaf:" + source_id, "HAS_EVIDENCE")
    for group in pages.values():
        native = any(
            b["order_source"] in {"surya_layout_model", "surya_full_page_model"}
            for b in group
        )
        if native:
            ranks = [b["rank"] for b in group]
            valid = all(type(rank) is int and rank >= 0 for rank in ranks)
            if (
                not valid
                or len(set(ranks)) != len(ranks)
                or any(b["order_unresolved"] for b in group)
            ):
                continue
            group = sorted(group, key=lambda b: b["rank"])
        # The chosen source/model stream is separate from spatial relations.
        # Ambiguous order must not produce NEXT edges.
        for a, b in zip(group, group[1:]):
            if a["order_unresolved"] or b["order_unresolved"]:
                continue
            provider = (
                a["order_source"]
                if a["order_source"] == b["order_source"] and a["order_source"]
                else "observed_source_order"
            )
            edge(a["key"], b["key"], "NEXT", origin=provider, reading_stream_id=a.get("stream_id"))
    for group in spatial_pages.values():
        for relation in spatial_relations(group):
            edge(
                relation["from_key"],
                relation["to_key"],
                relation["kind"],
                origin="source_bbox_geometry_not_semantics",
                threshold=relation.get("threshold"),
            )


PREGRAPH_PIPELINE_SCHEMA = "specific-entity-relations-with-related-passages-v5"


def validate_prepared(tree):
    proof = tree.get("pregraph_analysis", {})
    fingerprint = tree.get("source_fingerprint")
    if (
        proof.get("schema") != PREGRAPH_PIPELINE_SCHEMA
        or proof.get("status") != "complete"
        or not fingerprint
        or proof.get("source_fingerprint") != fingerprint
    ):
        raise ValueError("Whole-document model analysis must finish before graph publication")
    entities = tree.get("knowledge_graph", {}).get("entities", [])
    # Runs extracted before generic entities were dropped still carry them, and with them their identity stage.
    for key in ("reading_analysis", "identity_resolution") if entities else ("reading_analysis",):
        stage = tree.get(key, {})
        if stage.get("status") != "complete" or stage.get("source_fingerprint") != fingerprint:
            raise ValueError("Missing or stale pregraph stage: " + key)
    from .gliner_identity_classifier import identity_name_key

    grouped_names = {}
    for entity in entities:
        if entity.get("entity_type") != "ENTITY":
            raise ValueError("Graph entities must not carry semantic subtypes")
        if not entity.get("canonical_key"):
            raise ValueError("An identity-bearing mention lacks a precomputed canonical ID")
        grouped_names.setdefault(entity["canonical_key"], set()).add(
            identity_name_key(entity["name"])
        )
    # Several names share a node only through look-alike merges the identity stage accepted, each pair directly
    # (a chain "A"~"B"~"C" does not join "A" and "C").
    joined = {
        frozenset(identity_name_key(name) for name in row["names"])
        for row in tree.get("identity_resolution", {}).get("look_alike", [])
        if row.get("merged")
    }
    for names in grouped_names.values():
        if any(frozenset((a, b)) not in joined for a in names for b in names if a != b):
            raise ValueError("Different entity names cannot share a compacted graph node")


# ================================================================== Graph & structure visualization payloads
from django.urls import reverse
from ai.ai_extract import SEMANTIC_EDGE_TYPES, RETRIEVAL_EDGE_TYPES, VISUAL_SOURCE_EDGE_TYPES
from ai.ai_extract.repositories import document_graph_repository
from ai.ai_extract.repositories import layout_repository

RELATIONS = tuple(
    dict.fromkeys(
        (
            "CONTAINS",
            "HAS_EVIDENCE",
            "HAS_VISUAL",
            "APPEARS_IN",
            "HAS_ROW",
            "HAS_CELL",
            "NEXT",
            "HAS_CLAUSE",
            "HAS_PARTY",
            "NAMES_PARTY",
            "LEFT_OF",
            "ABOVE",
            "NEAR",
            "MENTIONS",
            "RELATED",
            "EXPLAINS",
        )
        + SEMANTIC_EDGE_TYPES
        + RETRIEVAL_EDGE_TYPES
        + VISUAL_SOURCE_EDGE_TYPES
    )
)
STRUCTURAL = (
    RELATIONS[:7] + ("MENTIONS", "RELATED") + SEMANTIC_EDGE_TYPES + VISUAL_SOURCE_EDGE_TYPES
)


def source_text(node, leaves):
    """The words a graph node stands for, from the extraction in PostgreSQL: the graph store keeps ids, not text."""
    if node.get("category") == "evidence" and node.get("leaf_id") in leaves:
        return leaves[node["leaf_id"]].get("text", "")
    leaf = leaves.get(node.get("table_leaf_id"))
    if node.get("category") == "table_cell" and leaf:
        metadata = leaf.get("structure_metadata") or {}
        for cell in metadata.get("table_cells") or []:
            if cell.get("row") == node.get("row_index") and cell.get("column") == node.get(
                "column_index"
            ):
                return str(cell.get("text") or "")
        rows = metadata.get("table_rows")
        if not rows and isinstance(metadata.get("table_values"), list):
            rows = [metadata["table_values"]]
        rows = rows if isinstance(rows, list) else []
        row = 0 if len(rows) == 1 else (node.get("row_index") or 0) - 1
        column = (node.get("column_index") or 0) - 1
        if 0 <= row < len(rows) and isinstance(rows[row], list) and 0 <= column < len(rows[row]):
            return str(rows[row][column] or "")
    return node.get("text", "")


def graph_payload(
    run, contract_id, version_id, page=None, relation="structure", offset=0, focus=None
):
    if focus and (not isinstance(focus, str) or len(focus) > 256):
        raise ValueError("Node graph không hợp lệ.")
    if relation not in ("structure", "all", *RELATIONS):
        raise ValueError("Loại quan hệ không hợp lệ.")
    if page and (not str(page).isdecimal() or int(page) < 1):
        raise ValueError("Trang graph không hợp lệ.")
    if not str(offset).isdecimal() or int(offset) > 100000:
        raise ValueError("Vị trí graph không hợp lệ.")
    page = int(page) if page else None
    result = dict(
        status="not_indexed",
        nodes=[],
        edges=[],
        counts={},
        total_nodes=0,
        total_edges=0,
        matched_edges=0,
        offset=int(offset),
        limit=60,
    )
    if (
        run
        and (run.structure or {}).get("source_fingerprint")
        and (run.structure or {}).get("graph_index", {}).get("status") == "ready"
    ):
        try:
            kinds = (
                STRUCTURAL
                if relation == "structure"
                else RELATIONS
                if relation == "all"
                else (relation,)
            )
            result = document_graph_repository.visualization(
                graph_scope(run, run.structure), kinds, page, int(offset), focus=focus or None
            )
        except Exception:
            logger.exception("Unable to read AI Extract graph snapshot for run %s", run.pk)
            result["status"] = "unavailable"
    leaves = (
        {leaf["chunk_id"]: leaf for leaf in (run.structure or {}).get("leaves", [])} if run else {}
    )

    def source_url(page_number, source_id=""):
        if not page_number:
            return ""
        url = f"/ai-extract/contracts/{contract_id}/pages/{page_number}/?version_id={version_id}"
        return url + (
            "#block-" + source_id.split(":", 1)[1] if source_id.startswith("block:") else ""
        )

    source_ids = {}
    for node in result["nodes"]:
        source = node.get("source_id", "")
        if node.get("category") == "layout_block" and ":block:" in node["key"]:
            source = "block:" + node["key"].rsplit(":block:", 1)[1]
        if source.startswith("block:") and source.split(":", 1)[1].isdecimal():
            source_ids[node["key"]] = source.split(":", 1)[1]
    originals = layout_repository.graph_source_blocks(run, set(source_ids.values())) if run else {}
    kind_names = {
        "paragraph": "Văn bản",
        "title": "Tiêu đề",
        "table": "Bảng",
        "figure": "Hình",
        "figure_caption": "Chú thích hình",
        "code": "Mã",
        "formula": "Công thức",
        "list_item": "Mục danh sách",
        "page_header": "Đầu trang",
        "page_footer": "Chân trang",
    }
    for node in result["nodes"]:
        node["text"] = source_text(node, leaves)
        node["label"] = (
            node.get("title")
            or node.get("name")
            or node.get("text")
            or (
                "Trang " + str(node["page_number"])
                if node.get("category") == "source_image"
                else ""
            )
            or (f"Hàng {node['row_index']}" if node.get("category") == "table_row" else "")
            or node.get("kind")
            or node.get("category")
            or "Node"
        )
        node["source_url"] = source_url(node.get("page_number"), node.get("source_id", ""))
        node["text"] = node["text"][:1800]
        original = originals.get(source_ids.get(node["key"]))
        if original:
            node["source_id"] = "block:" + str(original["id"])
            node["block_order"] = original["block_order"]
            node["page_number"] = original["page__page_number"]
            if node["category"] == "layout_block":
                node["text"] = original["text"][:1800]
            kind = (
                kind_names.get(node.get("kind"), node.get("kind", ""))
                if node["category"] == "layout_block"
                else "Đoạn nguồn"
            )
            node["display_label"] = f"P{node['page_number']} · #{node['block_order']} · {kind}"
            node["preview"] = " ".join(node["text"].split())[:80] or "Vùng không có chữ"
            node["label"] = node["display_label"] + " — " + node["preview"]
            node["source_url"] = source_url(node["page_number"], node["source_id"])
    for edge in result["edges"]:
        leaf = leaves.get(edge.get("source_leaf_id"), {})
        edge["source_url"] = source_url(leaf.get("page_number"), leaf.get("source_chunk_id", ""))
    # Table keys encode the source page when the node has no page property.
    # This is a navigation link only, not a new model observation.
    for node in result["nodes"]:
        if not node["source_url"] and ":layout-table:" in node["key"]:
            stored_page = node["key"].split(":layout-table:", 1)[1].split(":", 1)[0]
            if stored_page.isdecimal():
                node["source_url"] = source_url(int(stored_page))
    result.update(
        page=page,
        relation=relation,
        focus_key=focus or "",
        run_id=run.pk if run else None,
        version_id=version_id,
        relation_options=RELATIONS,
        previous_offset=max(0, result["offset"] - result["limit"]),
        next_offset=result["offset"] + len(result["edges"]),
        has_next=result["offset"] + len(result["edges"]) < result["matched_edges"],
    )
    return result


def tree_payload(tree, contract_id, version_id):
    nodes = [
        dict(
            id=n["id"],
            parent_id=n.get("parent_id"),
            kind=n.get("kind"),
            title=n.get("title", ""),
            origin=n.get("structure_source", ""),
            level=n.get("level"),
            hierarchy_status=n.get("hierarchy_status"),
            hierarchy_level_status=n.get("hierarchy_level_status"),
        )
        for n in tree.get("nodes", [])
    ]
    leaves = []
    for leaf in tree.get("leaves", []):
        page = leaf.get("page_number")
        source = str(leaf.get("source_chunk_id", ""))
        url = (
            reverse("ai_extract_page", args=[contract_id, page]) + f"?version_id={version_id}"
            if page
            else ""
        )
        if source.startswith("block:"):
            url += "#block-" + source.split(":", 1)[1]
        leaves.append(
            dict(
                id=leaf["chunk_id"],
                node_id=leaf["node_id"],
                source_id=source,
                page=page,
                text=leaf.get("text", "")[:600],
                text_is_preview=len(leaf.get("text", "")) > 600,
                source_url=url,
            )
        )
    knowledge = tree.get("knowledge_graph", {})
    entities = {e["key"]: e for e in knowledge.get("entities", [])}
    relations = [
        dict(
            predicate=r["predicate"],
            quote=r["quote"],
            source_id=r["source_id"],
            polarity=r.get("polarity", "unspecified"),
            modality=r.get("modality", "unspecified"),
            condition_quotes=r.get("condition_quotes", []),
            review_status=r.get("review_status", "unreviewed"),
            from_name=entities.get(r["from_key"], {}).get("name", ""),
            to_name=entities.get(r["to_key"], {}).get("name", ""),
        )
        for r in knowledge.get("relations", [])[:100]
    ]
    return dict(
        nodes=nodes,
        leaves=leaves,
        reading_streams=tree.get("reading_streams", []),
        reading_policy=tree.get("reading_policy"),
        status=tree.get("structure_status", "unavailable"),
        graph_index=tree.get("graph_index", {"status": "not_indexed"}),
        visual_analysis=dict(
            status=tree.get("visual_graph", {}).get("status", "not_analyzed"),
            object_count=len(tree.get("visual_graph", {}).get("objects", [])),
            relation_count=len(tree.get("visual_graph", {}).get("relations", [])),
        ),
        knowledge=dict(
            status=knowledge.get("status", "not_analyzed"),
            relations=relations,
            source_relations=knowledge.get("source_relations", [])[:100],
            entity_count=len(entities),
            relation_count=len(knowledge.get("relations", [])),
        ),
        analysis={k: v for k, v in tree.get("analysis", {}).items() if k != "visual_pages"},
    )


def page_payload(run, page):
    tree = run.structure or {}
    nodes = {n["id"]: n for n in tree.get("nodes", [])}
    blocks = []
    page_blocks = layout_repository.page_blocks(page)
    region_blocks = {
        (b.structure_metadata or {}).get("surya_region_id"): f"block-{b.pk}"
        for b in page_blocks
        if (b.structure_metadata or {}).get("surya_region_id")
    }
    for block in page_blocks:
        leaves = [
            leaf
            for leaf in tree.get("leaves", [])
            if leaf.get("source_chunk_id") == f"block:{block.pk}"
        ]
        metadata = block.structure_metadata or {}
        blocks.append(
            dict(
                id=f"block-{block.pk}",
                bbox=block.bbox,
                text=block.text or "",
                kind=block.layout_type,
                visual_ocr_status=metadata.get("visual_ocr_status", ""),
                visual_text_regions=metadata.get("visual_text_regions", []),
                parent_block_id=region_blocks.get(metadata.get("surya_parent_region_id")),
                child_block_ids=[
                    f"block-{b.pk}"
                    for b in page_blocks
                    if metadata.get("surya_region_id")
                    and (b.structure_metadata or {}).get("surya_parent_region_id")
                    == metadata["surya_region_id"]
                ],
                ocr_status=metadata.get("ocr_status", ""),
                classified=bool(leaves)
                and all(
                    nodes.get(l["node_id"], {}).get("structure_source")
                    not in {None, "", "unclassified_source"}
                    for l in leaves
                ),
                units=[
                    dict(
                        id=l["chunk_id"],
                        headings=l.get("heading_path", []),
                        origin=nodes.get(l["node_id"], {}).get("structure_source", "unavailable"),
                        granite=nodes.get(l["node_id"], {}).get("model_evidence"),
                    )
                    for l in leaves
                ],
            )
        )
    visual = tree.get("visual_graph", {})
    return dict(
        blocks=blocks,
        observations=[],
        has_page_image=bool(page.image_path),
        structure_provider=tree.get("analysis", {}).get("provider", "source"),
        visual=dict(
            status=visual.get("status", "not_analyzed"),
            objects=[],
            relations=[],
            text_links=[],
        ),
        status=tree.get("structure_status", "unavailable"),
    )
