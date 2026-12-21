"""Lọc thích ứng G4 khi mở rộng ngữ cảnh hỏi đáp."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from ai.ai_extract.services.contract_pipeline_service import expand_retrieval_context

PIPELINE = "ai.ai_extract.services.contract_pipeline_service."
GRAPH = "ai.ai_extract.services.document_graph_service."


def leaf(chunk_id, *heading):
    return dict(
        chunk_id=chunk_id,
        text=f"Nội dung {chunk_id}",
        heading_path=list(heading),
        ancestor_ids=["whole"],
    )


@override_settings(A3_GRAPH_ENABLED=True)
class AdaptiveExpansionTests(SimpleTestCase):
    """seed ở Điều 4; same cùng Điều 4; cited do dẫn chiếu; other1..5 ở mục khác, chỉ nối qua CONTAINS."""

    def expand(self, scores, adaptive=True):
        others = [f"other{i}" for i in range(1, 6)]
        leaves = [
            leaf("seed", "HĐ", "Điều 4"),
            leaf("same", "HĐ", "Điều 4"),
            leaf("cited", "HĐ", "Điều 3"),
            *(leaf(i, "HĐ", "Điều 9") for i in others),
        ]
        rows = [
            dict(seed_id="seed", leaf_id=i, reason="contained_structure_relation")
            for i in ("same", "cited", *others)
        ] + [dict(seed_id="seed", leaf_id="cited", reason="document_reference")]
        # The contract is one section, so the section step would bring every passage back.
        nodes = [dict(id="whole", kind="section")]
        tree = dict(leaves=leaves, nodes=nodes, graph_index=dict(status="ready", fingerprint="x"))
        run = SimpleNamespace(pk=1)
        backend = Mock()
        if scores is None:
            backend.rerank.side_effect = RuntimeError("Offline")
        else:
            backend.rerank.side_effect = lambda query, items: [
                dict(c, neural_logit=scores[c["chunk_id"]]) for c in items
            ]
        with (
            patch(PIPELINE + "layout_repository.latest_run", return_value=run),
            patch(GRAPH + "graph_scope", return_value=dict(fingerprint="x")),
            patch(GRAPH + "repository.neighbors", return_value=rows),
            patch(GRAPH + "read_context_graph", return_value=dict(nodes=[], edges=[])),
        ):
            selected, _ = expand_retrieval_context(
                "Câu hỏi", tree, None, [dict(leaves[0], neural_logit=2.0)], {}, backend, adaptive
            )
        return {s["chunk_id"] for s in selected}

    def test_other_sections_need_relevance_but_scope_and_references_do_not(self):
        scores = dict(other1=1.0, other2=-1.5, other3=-9.0, other4=-9.0, other5=-9.0)
        self.assertEqual(self.expand(scores), {"seed", "same", "cited", "other1", "other2"})

    def test_a_seed_brings_at_most_three_passages_of_other_sections(self):
        scores = dict(other1=1.0, other2=2.0, other3=3.0, other4=4.0, other5=5.0)
        self.assertEqual(
            self.expand(scores), {"seed", "same", "cited", "other3", "other4", "other5"}
        )

    def test_everything_is_kept_without_the_filter_or_without_a_reranker(self):
        everything = {"seed", "same", "cited", *(f"other{i}" for i in range(1, 6))}
        self.assertEqual(self.expand({}, adaptive=False), everything)
        self.assertEqual(self.expand(None), everything)
