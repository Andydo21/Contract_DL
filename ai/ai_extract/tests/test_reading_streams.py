from types import SimpleNamespace
from django.test import SimpleTestCase
from ai.ai_extract.services.document_structure_service import build_document_structure
from ai.ai_extract.services.document_graph_service import projection
from ai.ai_extract.services.gliner_entity_service import (
    ENTITY_DETECTION_LABELS,
)

KEPT = ENTITY_DETECTION_LABELS[0]  # a label whose spans are kept


def region(identity, text, rank, kind="paragraph", page=1, parent=None, level=None):
    metadata = dict(
        chunk_policy="surya_layout_region",
        layout_source="surya",
        surya_region_id=identity,
        reading_order=rank,
        reading_order_source="surya_full_page_model",
        reading_order_scope=parent or "page",
    )
    if parent:
        metadata["surya_parent_region_id"] = parent
    if level:
        metadata.update(heading_level=level, heading_source="surya_html")
    return dict(
        chunk_id=identity,
        text=text,
        layout_type=kind,
        page_number=page,
        image_path=f"page{page}.png",
        bbox=[0, 0, 500, 500],
        structure_metadata=metadata,
    )


def project(tree):
    run = SimpleNamespace(
        pk=1, version_id=2, version=SimpleNamespace(contract=SimpleNamespace(pk=3, company_id=4))
    )
    return projection(run, dict(tree, source_fingerprint="test"))


def run_for(tree):
    return SimpleNamespace(
        pk=1,
        version_id=2,
        structure=tree,
        version=SimpleNamespace(contract=SimpleNamespace(pk=3, company_id=4)),
    )


class ReadingStreamsTests(SimpleTestCase):

    def test_surya_order_is_preserved_without_calling_gliner(self):
        from ai.ai_extract.services.document_structure_service import prepare_reading

        tree = build_document_structure(
            [region("a", "Second paragraph.", 0), region("b", "First paragraph.", 1)]
        )
        tree["source_fingerprint"] = "source"
        original = {l["chunk_id"]: l["structure_metadata"]["reading_order"] for l in tree["leaves"]}
        prepare_reading(run_for(tree))
        self.assertEqual(tree["reading_analysis"]["provider"], "surya_source")
        self.assertEqual(tree["reading_analysis"]["semantic_review"], "disabled")
        first, second = tree["leaves"]
        self.assertEqual(first["reading_stream_id"], second["reading_stream_id"])
        self.assertLess(first["reading_stream_position"], second["reading_stream_position"])
        self.assertTrue(tree["reading_analysis"]["source_order_preserved"])
        self.assertEqual(
            {l["chunk_id"]: l["structure_metadata"]["reading_order"] for l in tree["leaves"]},
            original,
        )

    def test_source_preparation_keeps_surya_next(self):
        from ai.ai_extract.services.document_structure_service import prepare_reading

        tree = build_document_structure(
            [region("a", "First paragraph.", 0), region("b", "Second paragraph.", 1)]
        )
        tree["source_fingerprint"] = "test"
        prepare_reading(run_for(tree))
        self.assertEqual(len(tree["reading_streams"]), 1)
        self.assertTrue(any(e["type"] == "NEXT" for e in project(tree)[2]))
        self.assertEqual(tree["reading_analysis"]["new_reading_edges"], 0)

    def test_model_analysis_preserves_image_text_parent_source(self):
        from ai.ai_extract.services.document_structure_service import prepare_reading

        tree = build_document_structure(
            [
                region("image", "A figure", 0, "figure"),
                region("inside", "A label", 0, parent="image"),
            ]
        )
        tree["source_fingerprint"] = "test"
        prepare_reading(run_for(tree))
        by_source = {l["source_chunk_id"]: l for l in tree["leaves"]}
        self.assertEqual(
            by_source["inside"]["parent_reading_stream_id"], by_source["image"]["reading_stream_id"]
        )

    def test_region_branch_and_supplement_do_not_pollute_main_next(self):
        rows = [
            region("h", "A heading", 0, "title", level=1),
            region("a", "Before figure.", 1),
            region("picture", "", 2, "figure"),
            region("inside", "Text in figure.", 0, parent="picture"),
            region("after", "After figure.", 3),
            region("footer", "A footer", 4, "page_footer"),
        ]
        tree = build_document_structure(rows)
        by_source = {l["source_chunk_id"]: l for l in tree["leaves"]}
        self.assertEqual(
            by_source["inside"]["parent_reading_stream_id"],
            by_source["picture"]["reading_stream_id"],
        )
        self.assertNotEqual(
            by_source["footer"]["reading_stream_id"], by_source["a"]["reading_stream_id"]
        )
        self.assertLess(
            by_source["picture"]["reading_document_position"],
            by_source["inside"]["reading_document_position"],
        )
        self.assertLess(
            by_source["inside"]["reading_document_position"],
            by_source["after"]["reading_document_position"],
        )
        _, nodes, edges = project(tree)
        blocks = {n["key"]: n for n in nodes if n.get("category") == "layout_block"}
        for edge in [e for e in edges if e["type"] == "NEXT"]:
            a, b = blocks[edge["from_key"]], blocks[edge["to_key"]]
            self.assertEqual(a["reading_stream_id"], b["reading_stream_id"])
            self.assertNotEqual(a["reading_stream_kind"], "page_footer")

    def test_heading_ownership_survives_page_boundary_without_paragraph_continuation(self):
        tree = build_document_structure(
            [
                region("title", "Payment", 0, "title", level=1),
                region("a", "A condition", 1),
                region("b", "Another clause", 0, page=2),
            ]
        )
        a, b = [l for l in tree["leaves"] if l["source_chunk_id"] in {"a", "b"}]
        self.assertEqual(a["node_id"], b["node_id"])
        self.assertNotEqual(a["reading_stream_id"], b["reading_stream_id"])
        _, _, edges = project(tree)
        self.assertFalse(any(e["type"] == "REFERENCES" for e in edges))
        self.assertTrue(all(e.get("origin") != "semantic_continuation" for e in edges))

    def test_unknown_ranks_and_cyclic_parent_scopes_never_authorize_next(self):
        for rows in [
            [region("a", "A", 0), region("b", "B", 0)],
            [region("a", "A", 0, parent="b"), region("b", "B", 0, parent="a")],
        ]:
            tree = build_document_structure(rows)
            self.assertTrue(all(s["status"] == "unresolved" for s in tree["reading_streams"]))
            self.assertEqual(len(tree["leaves"]), 2)
            self.assertFalse(any(e["type"] == "NEXT" for e in project(tree)[2]))

    def test_table_keeps_separate_owner_and_native_grid(self):
        row = region("table", "A table", 0, "table")
        row["structure_metadata"]["table_rows"] = [["Item", "Amount"], ["A", "10"]]
        tree = build_document_structure([row])
        leaf = tree["leaves"][0]
        self.assertEqual(
            next(n for n in tree["nodes"] if n["id"] == leaf["node_id"])["kind"], "table"
        )
        edges = project(tree)[2]
        self.assertEqual(sum(e["type"] == "HAS_ROW" for e in edges), 2)
        self.assertEqual(sum(e["type"] == "HAS_CELL" for e in edges), 4)
        nodes = project(tree)[1]
        tables = [n for n in nodes if n.get("kind") == "table" and n.get("category") == "structure"]
        self.assertEqual(len(tables), 1)
        self.assertFalse(any(n.get("category") == "table" for n in nodes))
        owner = tables[0]["key"]
        self.assertTrue(any(e["type"] == "HAS_ROW" and e["from_key"] == owner for e in edges))
        self.assertEqual(
            sum(e["type"] == "HAS_EVIDENCE" and e["from_key"] == owner for e in edges), 1
        )


class ContextRelationTests(SimpleTestCase):

    def reference_response(self, pairs, accept_first=False):
        from ai.ai_extract.services.gliner_entity_service import REFERENCE_SCHEMA

        def selection(p):
            group = p["context_group"]
            scores = {c["pair_id"]: 0.001 for c in group["candidates"]}
            scores.update(no_reference=0.001)
            scores[p["id"]] = 0.99
            return dict(
                group_id=group["id"], selected_pair_id=p["id"], votes=[scores, dict(scores)]
            )

        return dict(
            schema=REFERENCE_SCHEMA,
            decisions=[
                dict(
                    id=p["id"],
                    status="reference" if accept_first and p["id"] == "0" else "unresolved",
                    target_selection=selection(p),
                    relation_confidence=None,
                    references=[
                        dict(
                            type="references_table",
                            relation_confidence=None,
                            endpoint_confidences=dict(head=0.98, tail=0.97),
                            evidence=dict(
                                source_span=dict(start=0, end=len(p["left"]), text=p["left"]),
                                target_span=dict(start=0, end=len(p["right"]), text=p["right"]),
                            ),
                        )
                    ]
                    if accept_first and p["id"] == "0"
                    else [],
                )
                for p in pairs
            ],
        )
