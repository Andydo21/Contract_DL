"""Tests for journal-ported extraction, GLiNER2 v7 reference links, and compact QA pods."""

from types import SimpleNamespace
from unittest.mock import Mock, patch
from django.test import SimpleTestCase

from ai.ai_extract.services.gliner_entity_service import (
    LAYOUT_REFERENCE_ORIGIN,
    LAYOUT_REFERENCE_SCHEMA,
    cjk_aware_splitter,
    enrich_layout_references,
    footnote_mark_spans,
    infer_reference_entities,
    link_reference_entities,
)
from ai.ai_extract.services.contract_pipeline_service import (
    _simplify_json_schema,
    confirm_described_references,
)
from ai.ai_extract.services.surya_inference_service import surya_page
from ai.ai_extract.services.table_lines_service import box_iou
from ai.ai_extract.services import document_graph_service as graph
from ai.legal_ai.services.knowledge_answer_service import (
    _compact_merged_cells,
    render_source_pods,
    unsupported_values,
    unresolved_table_image,
)


def _span(block, start, text, kind, number, direction=None):
    return dict(
        block_id=block,
        start=start,
        end=start + len(text),
        text=text,
        kind=kind,
        number=number,
        confidence=0.9,
        direction=direction,
    )


def _embed(texts):
    vocab = sorted(
        {
            w
            for t in texts
            for w in t.lower().replace(":", " ").replace(".", " ").replace(",", " ").split()
        }
    )
    out = []
    for t in texts:
        words = t.lower().replace(":", " ").replace(".", " ").replace(",", " ").split()
        v = [words.count(w) for w in vocab]
        n = sum(x * x for x in v) ** 0.5 or 1
        out.append([x / n for x in v])
    return out


class JournalUpgradesTests(SimpleTestCase):
    def test_v7_numbered_and_numberless_reference_linking(self):
        blocks = [
            dict(
                id="p1",
                text="Figure 3 shows the filter model, see also Table 1.",
                layout="paragraph",
            ),
            dict(id="c3", text="FIG. 3. RLC simulated model.", layout="figure_caption"),
            dict(id="t1", text="Table 1: Characteristics of the filters.", layout="table"),
            dict(id="s1", text="Step 1: Bend the ground strap.", layout="paragraph"),
            dict(id="s2", text="Re-check the gap after the previous step.", layout="paragraph"),
        ]
        spans = [
            _span("p1", 0, "Figure 3", "figure", "3"),
            _span("p1", 42, "Table 1", "table", "1"),
            _span("c3", 0, "FIG. 3", "figure", "3"),
            _span("t1", 0, "Table 1", "table", "1"),
            _span("s1", 0, "Step 1", "step", "1"),
            _span("s2", 22, "the previous step", "step", None, "earlier"),
        ]
        links, labels = link_reference_entities(blocks, spans, _embed)
        self.assertEqual(labels, 3)
        by_pair = {(l["from_id"], l["to_id"]): l for l in links}
        self.assertEqual(by_pair[("p1", "c3")]["link_method"], "identifier")
        self.assertEqual(by_pair[("p1", "t1")]["link_method"], "identifier")
        self.assertEqual(by_pair[("s2", "s1")]["link_method"], "described_similarity")
        self.assertEqual(by_pair[("p1", "c3")]["origin"], LAYOUT_REFERENCE_ORIGIN)

    def test_enrich_layout_references_preserves_clause_references(self):
        leaves = [
            dict(
                chunk_id="p1",
                text="Figure 3 shows the model.",
                layout_type="paragraph",
                reading_document_position=1,
            ),
            dict(
                chunk_id="c3",
                text="FIG. 3. Model.",
                layout_type="figure_caption",
                reading_document_position=2,
            ),
        ]
        clause_link = dict(
            from_id="p1", to_id="c9", kind="references", origin="gliner2_described_relation"
        )
        stale_layout = dict(
            from_id="p1", to_id="old", kind="references", origin=LAYOUT_REFERENCE_ORIGIN
        )

        def fake_runtime(blocks):
            return dict(
                schema=LAYOUT_REFERENCE_SCHEMA,
                spans=[
                    _span("p1", 0, "Figure 3", "figure", "3"),
                    _span("c3", 0, "FIG. 3", "figure", "3"),
                ],
            )

        out = enrich_layout_references(
            dict(leaves=leaves),
            dict(status="complete", source_relations=[clause_link, stale_layout]),
            request_model=fake_runtime,
        )
        origins = {r["origin"] for r in out["source_relations"]}
        self.assertEqual(origins, {"gliner2_described_relation", LAYOUT_REFERENCE_ORIGIN})
        self.assertEqual(out["document_relations"]["accepted_reference_relations"], 1)

    def test_numberless_link_projects_as_references_uncertain_and_confirms(self):
        leaves = [
            dict(
                chunk_id="u1",
                node_id="u1",
                source_chunk_id="block:10",
                text="See the following table for details.",
                heading_path=["Sec"],
                ancestor_ids=["root", "sec", "u1"],
                page_number=1,
                bbox=[0, 0, 100, 100],
                related_chunk_ids=[],
            ),
            dict(
                chunk_id="u2",
                node_id="u2",
                source_chunk_id="block:20",
                text="Table 1: Details.",
                heading_path=["Sec"],
                ancestor_ids=["root", "sec", "u2"],
                page_number=1,
                bbox=[0, 110, 100, 200],
                related_chunk_ids=[],
            ),
        ]
        link = dict(
            from_id="u1",
            to_id="u2",
            kind="references",
            from_quote="the following table",
            to_quote="Table 1",
            from_char_start=4,
            from_char_end=23,
            to_char_start=0,
            to_char_end=7,
            link_method="described_similarity",
            origin=LAYOUT_REFERENCE_ORIGIN,
        )
        tree = dict(
            source_fingerprint="fp",
            structure_status="model_complete",
            nodes=[
                dict(id="root", parent_id=None, kind="document", title="Doc"),
                dict(id="sec", parent_id="root", kind="section", title="Sec"),
                dict(id="u1", parent_id="sec", kind="paragraph", title=""),
                dict(id="u2", parent_id="sec", kind="table", title=""),
            ],
            leaves=leaves,
            relations=[],
            knowledge_graph=dict(
                entities=[],
                relations=[],
                source_relations=[link],
                layout_references=dict(reference_proposals=[link]),
            ),
        )
        run = SimpleNamespace(
            pk=7,
            version_id=3,
            structure=tree,
            version=SimpleNamespace(contract=SimpleNamespace(pk=2, company_id=1)),
        )
        _, _, edges = graph.projection(run, tree)
        uncertain = [e for e in edges if e["type"] == "REFERENCES_UNCERTAIN"]
        self.assertEqual(len(uncertain), 1)
        self.assertEqual(uncertain[0]["review_status"], "candidate")
        confirmed, state = confirm_described_references(
            tree,
            [("u1", "u2")],
            request_model=lambda task, payload: dict(
                decisions=[dict(id="0", denotes="table", refers=True)]
            ),
        )
        self.assertEqual((confirmed, state), ({("u1", "u2")}, "ready"))

    def test_footnote_marks_cjk_splitter_box_iou_and_schema_simplification(self):
        marks = footnote_mark_spans([dict(id="t", text="Cycle time (*2) 0.45s", layout="table")])
        self.assertEqual([(m["kind"], m["number"]) for m in marks], [("footnote", "2")])
        split = cjk_aware_splitter(lambda t, lower=True: [(t, 0, len(t))])
        tokens = [tok for tok, _, _ in split("表2に示す")]
        self.assertIn("表", tokens)
        self.assertIn("2", tokens)
        self.assertAlmostEqual(box_iou([0, 0, 10, 10], [0, 0, 10, 10]), 1.0)
        self.assertEqual(box_iou([0, 0, 10, 10], [20, 20, 30, 30]), 0.0)
        simplified = _simplify_json_schema(
            dict(type="string", minLength=1, pattern="^x$", items=dict(maxItems=5, type="integer"))
        )
        self.assertEqual(simplified, dict(type="string", items=dict(type="integer")))

    def test_compact_pods_dedup_unsupported_values_and_image_cells(self):
        self.assertEqual(
            _compact_merged_cells([dict(row=2, column=1, rowspan=3, colspan=2)]), ["r2c1:3x2"]
        )
        pods = dict(
            pods=[
                dict(
                    scope=dict(
                        document_id=1, version_id=1, original_name="Doc", heading_path=["Spec"]
                    ),
                    sources=[
                        dict(id="E1", text="Repeated passage.", evidence_kind="document"),
                        dict(id="E2", text="Repeated   passage.", evidence_kind="document"),
                        dict(
                            id="E3",
                            text="Table",
                            table_rows=[["A", "1"]],
                            table_header_rows=[1],
                            merged_cells=[dict(row=1, column=1, rowspan=2, colspan=1)],
                        ),
                    ],
                )
            ],
            source_links=[],
            documents={},
        )
        rendered = render_source_pods(pods)
        self.assertIn("### [E1]", rendered)
        self.assertNotIn("### [E2]", rendered)
        self.assertIn("r1c1:2x1", rendered)
        self.assertNotIn('"evidence_kind":"document"', rendered)
        flagged = unsupported_values(
            [dict(text="Speed is 999 rpm", evidence_ids=["E1"])],
            [dict(evidence_id="E1", text="Speed is 100 rpm")],
        )
        self.assertEqual(flagged[0]["values"], ["999"])
        self.assertTrue(
            unresolved_table_image(
                dict(
                    layout_type="table",
                    image_path="x.png",
                    structure_metadata=dict(table_image_cells=1),
                )
            )
        )

    def test_surya_page_falls_back_to_full_page_when_layout_fails(self):
        import os
        from PIL import Image
        from ai.ai_extract.services.surya_inference_service import SuryaStreamManager

        manager = SuryaStreamManager(Mock())
        block = SimpleNamespace(
            bbox=[10, 10, 90, 40],
            label="Title",
            confidence=0.95,
            reading_order=0,
            skipped=False,
            error=False,
            html="<h1>Slide</h1>",
        )
        predictor = Mock(
            side_effect=lambda imgs, **kw: [SimpleNamespace(blocks=[block], error=False)]
        )
        predictor.manager = manager
        fake_layout_cls = Mock(
            return_value=Mock(return_value=[SimpleNamespace(bboxes=[], error=True)])
        )
        with (
            patch.dict(os.environ, {"SURYA_OCR_MODE": "blocks"}),
            patch.dict(
                "sys.modules", {"surya.layout": SimpleNamespace(LayoutPredictor=fake_layout_cls)}
            ),
        ):
            page = surya_page(Image.new("RGB", (100, 100), "black"), predictor)
        self.assertEqual(page["metrics"]["ocr_mode"], "full_page_layout_fallback")
        self.assertEqual(len(page["ocr_lines"]), 1)
        self.assertEqual(page["ocr_lines"][0]["text"], "Slide")
