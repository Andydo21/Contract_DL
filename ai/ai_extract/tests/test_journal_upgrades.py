"""Tests for journal-ported extraction, GLiNER2 v7 reference links, and compact QA pods."""

from types import SimpleNamespace
from unittest.mock import Mock, patch
from django.test import SimpleTestCase

from ai.ai_extract.services.gliner_entity_service import (
    LAYOUT_REFERENCE_ORIGIN,
    LAYOUT_REFERENCE_SCHEMA,
    REFERENCE_TARGETS,
    cjk_aware_splitter,
    enrich_layout_references,
    footnote_mark_spans,
    infer_reference_entities,
    link_reference_entities,
)
from ai.ai_extract.services.contract_pipeline_service import (
    simplify_json_schema,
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

    def test_contract_clause_references_link_by_label_as_in_multimodel(self):
        from ai.ai_extract.services.passage_reference_service import attach_document_references

        leaves = [
            dict(chunk_id="n", text="Notices go to the address in Section 19. Per Paragraph 3(c) above.",
                 layout_type="text", reading_document_position=1),
            dict(chunk_id="s3", text="3. Representations About the Funds.", layout_type="text", reading_document_position=2),
            dict(chunk_id="s19", text="19. Acceptance of Agreement.", layout_type="text", reading_document_position=3),
        ]

        def fake_runtime(blocks):
            return dict(
                schema=LAYOUT_REFERENCE_SCHEMA,
                spans=[
                    _span("n", 30, "Section 19", "section", "19"),
                    _span("n", 45, "Paragraph 3(c)", "section", "3(C)"),
                    _span("s3", 0, "3.", "section", "3"),
                    _span("s19", 0, "19.", "section", "19"),
                ],
            )

        old_clause_link = dict(from_id="n", to_id="s3", kind="references", origin="gliner2_described_relation")
        tree = dict(leaves=leaves)
        tree["knowledge_graph"] = enrich_layout_references(
            tree, dict(status="complete", source_relations=[old_clause_link]),
            request_model=fake_runtime, clauses=True,
        )
        document = attach_document_references(tree, legal=False)
        links = {(r["from_id"], r["to_id"]) for r in tree["knowledge_graph"]["source_relations"]}
        # Section 19 reaches its label; 3(c) names no labelled item, so nothing is linked to Section 3.
        self.assertEqual(links, {("n", "s19")})
        self.assertEqual(document["status"], "not_applicable")

    def test_contract_reference_reads_the_dieu_not_the_khoan_and_skips_a_law_and_an_annex(self):
        from ai.ai_extract.services.gliner_entity_service import (
            CONTRACT_LAYOUT_REFERENCE_SCHEMA,
            CONTRACT_REFERENCE_KINDS,
            CONTRACT_REFERENCE_LABEL,
            CONTRACT_REFERENCE_LAW_NAME,
        )

        own, mục, ten = "khoản 7 Điều 1 của Hợp Đồng này", "mục 4.1", "điều khoản 10.8"
        law, annex = "Điều 142 của Luật Nhà ở", "Phụ lục 3"
        text = f"Theo {own}, {mục}, {ten}, {law} và {annex}."
        # owner is ignored: it reads "law" for the contract's own "mục 4.1" and "điều khoản 10.8".
        rows = {own: dict(khoan="7", dieu="1", owner="contract"), mục: dict(muc="4.1", owner="law"),
                ten: dict(khoan="10.8", owner="law"), law: dict(dieu="142", owner="law")}
        model = Mock()
        mentions = {"entities": {CONTRACT_REFERENCE_LABEL: [
            dict(start=text.index(s), end=text.index(s) + len(s), text=s, confidence=0.6)
            for s in (own, mục, ten, law, annex)]}}
        model.extract_entities.side_effect = lambda t, labels, **_: (
            {"entities": {CONTRACT_REFERENCE_LAW_NAME: [dict(text="Luật Nhà ở")] if t == law else []}}
            if labels == [CONTRACT_REFERENCE_LAW_NAME] else mentions
        )
        model.classify_text.side_effect = lambda t, *_, **__: {"kind": dict(
            label=CONTRACT_REFERENCE_KINDS[2 if t == annex else 0], confidence=0.9),
            # The model leans to "citation" on Vietnamese clause references, but below the drop threshold.
            "target": dict(label=REFERENCE_TARGETS[1], confidence=0.72)}
        model._parse_field_spec.return_value = ("dieu", "str", None, "")
        model.extract.side_effect = lambda t, schema, threshold: {"reference": [rows[t]]}

        result = infer_reference_entities([dict(id="b", text=text)], predictor=model, contract=True)

        self.assertEqual(result["schema"], CONTRACT_LAYOUT_REFERENCE_SCHEMA)
        self.assertEqual(
            [(s["text"], s["identifiers"]) for s in result["spans"]],
            [(own, [["clause", "1"]]), (mục, [["clause", "4"]]), (ten, [["clause", "10"]])],
        )
        self.assertEqual([s.get("part") for s in result["spans"]], [None, "4.1", "10.8"])

    def test_a_confident_citation_of_another_paper_is_not_a_reference(self):
        from ai.ai_extract.services.gliner_entity_service import CONTRACT_REFERENCE_KINDS, CONTRACT_REFERENCE_LABEL

        text = "Building on [7], Figure 1 shows the controller."
        spans = [dict(start=text.index(s), end=text.index(s) + len(s), text=s, confidence=0.6) for s in ("[7]", "Figure 1")]
        model = Mock()
        model.extract_entities.side_effect = lambda t, labels, **_: (
            {"entities": {}} if len(labels) == 1 else {"entities": {CONTRACT_REFERENCE_LABEL: spans}})
        model._parse_field_spec.return_value = ("dieu", "str", None, "")
        model.extract.side_effect = lambda t, schema, threshold: {"reference": [dict(dieu="7" if t == "[7]" else "1")]}
        verdict = {"[7]": (REFERENCE_TARGETS[1], 0.94), "Figure 1": (REFERENCE_TARGETS[1], 0.74)}
        model.classify_text.side_effect = lambda t, *_, **__: {
            "kind": dict(label=CONTRACT_REFERENCE_KINDS[0], confidence=0.9),
            "target": dict(zip(("label", "confidence"), verdict.get(t.split("\n")[0][len("Reference: "):], ("", 0))))}
        result = infer_reference_entities([dict(id="b", text=text)], predictor=model, contract=True)
        # 0.74 is under the threshold: a doubtful verdict keeps the reference.
        self.assertEqual([s["text"] for s in result["spans"]], ["Figure 1"])

    def test_a_dotted_reference_lands_on_its_own_passage_not_the_article_heading(self):
        leaves = [
            dict(chunk_id=i, text=t, layout_type="text", reading_document_position=n)
            for n, (i, t) in enumerate(
                [
                    ("d", "Theo mục 4.1 và mục 4.3 của Hợp đồng này."),
                    ("h4", "ĐIỀU IV"),
                    ("p410", "4.10. Phần khác"),
                    ("p412", "4.1.2. Chi tiết"),
                    ("p41", "4.1. Các Bên đồng ý bán và mua"),
                ]
            )
        ]
        tree = dict(leaves=leaves, contract_clauses=dict(clauses=[
            dict(title="ĐIỀU IV", number="IV", source_ids=["h4", "p410", "p412", "p41"])]))
        spans = [dict(_span("d", 5, "mục 4.1", "clause", "4"), part="4.1"),
                 dict(_span("d", 18, "mục 4.3", "clause", "4"), part="4.3")]
        result = enrich_layout_references(
            tree, dict(status="complete", source_relations=[]),
            request_model=lambda blocks: dict(schema=LAYOUT_REFERENCE_SCHEMA, spans=spans), clauses=True,
        )
        # 4.1 has its passage; 4.3 has none, so it stays on the article heading.
        self.assertEqual({r["to_id"] for r in result["source_relations"]}, {"p41", "h4"})
        self.assertFalse(any("cited_part" in r for r in result["source_relations"]))

    def test_contract_clause_heading_is_the_target_of_a_numbered_reference(self):
        # The model reads "Điều 8" in the text but not the heading "Điều 8. Bàn giao"; the clause number labels it.
        leaves = [
            dict(chunk_id="d", text="Bàn giao theo khoản 2 Điều 8 của Hợp Đồng này.", layout_type="text",
                 reading_document_position=1),
            dict(chunk_id="h8", text="Điều 8. Bàn giao Căn Hộ", layout_type="section_header", reading_document_position=2),
        ]
        tree = dict(leaves=leaves, contract_clauses=dict(clauses=[
            dict(title="Điều 8. Bàn giao Căn Hộ", number="8", source_ids=["h8"])]))
        reference = _span("d", 21, "Điều 8", "clause", "8")

        result = enrich_layout_references(
            tree, dict(status="complete", source_relations=[]),
            request_model=lambda blocks: dict(schema=LAYOUT_REFERENCE_SCHEMA, spans=[reference]), clauses=True,
        )
        [link] = result["source_relations"]
        self.assertEqual((link["from_id"], link["to_id"], link["link_method"]), ("d", "h8", "identifier"))
        self.assertEqual(result["document_relations"]["clause_labels"], 1)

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
        simplified = simplify_json_schema(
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
