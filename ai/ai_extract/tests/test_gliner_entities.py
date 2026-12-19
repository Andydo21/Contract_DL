from types import SimpleNamespace
from unittest.mock import Mock, patch
from django.test import override_settings, SimpleTestCase
from ai.ai_extract.services.gliner_entity_service import (
    infer_entities,
    extract_graph_entities,
    validate_mentions,
    text_windows,
    mention_key,
    ENTITY_DETECTION_LABELS,
)

KEPT = ENTITY_DETECTION_LABELS[0]  # a label whose spans are kept
from ai.ai_extract.services.document_graph_service import projection


class GLiNEREntityTests(SimpleTestCase):
    def test_a_name_read_short_takes_the_longer_reading_of_the_same_document(self):
        from ai.ai_extract.services.gliner_entity_service import complete_cut_names

        texts = dict(a="Ông PHAN VĂN Y", b="ÔNG PHAN VĂN Y", c="PHAN VĂN Yên", d="PHAN VĂN Y")
        person = lambda source, start, name: dict(source_id=source, start=start, end=start + len(name), name=name, entity_type="person")
        items = [person("a", 4, "PHAN VĂN Y"), person("b", 4, "PHAN VĂN"), person("c", 0, "PHAN VĂN"),
                 person("d", 0, "PHAN VĂN"), dict(person("d", 9, "Y"), entity_type="org")]
        result = complete_cut_names(items, texts)
        self.assertEqual(result[1]["name"], "PHAN VĂN Y")  # cut reading completed
        self.assertEqual(result[1]["end"], 14)
        self.assertEqual(result[2]["name"], "PHAN VĂN")  # "Yên" is another word, not the rest of the name
        self.assertEqual(result[3]["name"], "PHAN VĂN")  # the rest is already another mention

    def test_a_contract_is_read_clause_by_clause_in_even_parts(self):
        from ai.ai_extract.services.gliner_entity_service import ContractSpans, even_parts

        self.assertEqual([len(p) for p in even_parts(list(range(42)), 32)], [21, 21])
        self.assertEqual([len(p) for p in even_parts(list(range(5)), 32)], [5])
        model = ContractSpans.__new__(ContractSpans)
        model.device, model.model, read = "cpu", None, []
        model.inference = lambda texts, *a, **k: read.append(list(texts)) or [[] for _ in texts]
        units = [dict(id=f"a{i}", text=f"a {i}", group="A") for i in range(3)] + [
            dict(id="p", text="1", group="p"), dict(id="a3", text="a 3", group="A"), dict(id="b0", text="b", group="B")]
        infer_entities(units, model, contract=True)
        self.assertEqual(read, [["a 0", "a 1", "a 2", "a 3"], ["1"], ["b"]])  # the page number does not split A

    def test_a_request_carries_whole_clauses(self):
        sent = []
        leaves = [dict(chunk_id=f"x{i}", text=f"x {i}", node_id="X") for i in range(40)] + [
            dict(chunk_id="f", text="2", node_id="F")] + [dict(chunk_id=f"y{i}", text=f"y {i}", node_id="Y") for i in range(30)]
        tree = dict(leaves=leaves, nodes=[dict(id="X", kind="article"), dict(id="F", kind="page_footer"), dict(id="Y", kind="article")])
        extract_graph_entities(tree, lambda units: sent.append([u["id"] for u in units]) or dict(entities=[], relations=[]), contract=True)
        self.assertEqual([len(b) for b in sent], [41, 30])  # 40 + 30 would pass 64: Y goes whole to the next request
        self.assertEqual(sent[0][-1], "f")

    def test_a_cut_name_is_completed_from_another_batch_of_the_contract(self):
        texts = dict(a="Ông PHAN VĂN Y", b="ÔNG PHAN VĂN Y")
        found = dict(a=(4, 14), b=(4, 12))

        def request(units):
            rows = [dict(source_id=u["id"], start=found[u["id"]][0], end=found[u["id"]][1], confidence=0.9,
                         name=u["text"][slice(*found[u["id"]])], entity_type="ENTITY") for u in units]
            return dict(entities=rows, relations=[])

        with patch("ai.ai_extract.services.gliner_entity_service.ENTITY_SOURCE_BATCH_SIZE", 1):
            result = extract_graph_entities(
                dict(leaves=[dict(chunk_id=k, text=v) for k, v in texts.items()]), request, contract=True)
        self.assertEqual(sorted(e["name"] for e in result["entities"]), ["PHAN VĂN Y", "PHAN VĂN Y"])
        self.assertTrue(all(e["key"] == mention_key(e) for e in result["entities"]))

    def test_flat_source_decoder_resolves_window_overlap_but_preserves_other_occurrences(self):
        from ai.ai_extract.services.gliner_entity_service import flat_source_entities

        def e(source, start, end, name, score):
            return dict(
                source_id=source,
                start=start,
                end=end,
                name=name,
                confidence=score,
                entity_type="ENTITY",
            )

        items = [
            e("a", 0, 14, "Unity Industry", 0.9),
            e("a", 6, 14, "Industry", 0.6),
            e("a", 15, 20, "Unity", 0.8),
            e("b", 0, 14, "Unity Industry", 0.7),
            e("a", 20, 23, "ABC", 0.8),
        ]
        result = flat_source_entities(items)
        self.assertEqual(
            [(e["source_id"], e["start"], e["end"]) for e in result],
            [("a", 0, 14), ("a", 15, 20), ("a", 20, 23), ("b", 0, 14)],
        )

    def test_flat_ner_admission_rejects_duplicate_and_nested_runtime_spans(self):
        text = "Unity Industry"
        full = dict(source_id="u", start=0, end=14, name=text, entity_type="ENTITY", confidence=0.9)
        nested = dict(
            source_id="u", start=6, end=14, name="Industry", entity_type="ENTITY", confidence=0.8
        )
        for proposals in ([full, dict(full)], [full, nested]):
            with self.subTest(proposals=proposals):
                result = extract_graph_entities(
                    dict(leaves=[dict(chunk_id="u", text=text)]),
                    lambda units: dict(entities=proposals, relations=[]),
                )
                self.assertEqual(result["status"], "unavailable")
                self.assertEqual(result["entities"], [])
                self.assertIn("overlapping", result["errors"][0]["reason"])

    def grouped_pairs(self):
        from ai.ai_extract.services.gliner_entity_service import reference_context_pairs

        tree = dict(
            leaves=[
                dict(
                    chunk_id="table",
                    text="Torque values: 10 Nm.",
                    layout_type="table",
                    reading_document_position=0,
                    page_number=1,
                    heading_path=["Installation"],
                ),
                dict(
                    chunk_id="menu",
                    text="Site Map",
                    layout_type="paragraph",
                    reading_document_position=1,
                ),
                dict(
                    chunk_id="source",
                    text="Use the values above.",
                    layout_type="paragraph",
                    reading_document_position=2,
                    heading_path=["Installation"],
                ),
            ]
        )
        search = dict(
            selected_pairs=[
                dict(from_id="source", from_offset=0, to_id="table", to_offset=0),
                dict(from_id="source", from_offset=0, to_id="menu", to_offset=0),
            ]
        )
        return reference_context_pairs(tree, search)[0]

    def group_predictor(self, mode="table"):
        import re

        model = Mock()

        def classify(text, tasks, **kwargs):
            labels = tasks["reference_target"]["labels"]
            winner = (
                "no_reference"
                if mode == "none"
                else "candidate_0"
                if mode == "first"
                else re.search(r'(candidate_\d+) \{"id": "table"', text).group(1)
            )
            return dict(
                reference_target=[
                    dict(label=k, confidence=0.99 if k == winner else 0.001) for k in labels
                ]
            )

        def extract(text, *args, **kwargs):
            left = "Use the values above."
            right = "Torque values" if mode != "wrong_span" else "Site Map"
            a = text.index(left)
            b = text.index(right)
            return dict(
                relation_extraction={
                    "references_table": [
                        dict(
                            head=dict(text=left, start=a, end=a + len(left), confidence=0.98),
                            tail=dict(text=right, start=b, end=b + len(right), confidence=0.97),
                        )
                    ]
                }
            )

        model.classify_text.side_effect = classify
        model.extract.side_effect = extract
        return model

    def described_predictor(self, left, right, score=0.9, target_first=False):
        from ai.ai_extract.services.gliner_entity_service import REFERENCE_DESCRIPTIONS

        source_start = len(right) + 2 if target_first else 0
        target_start = 0 if target_first else len(left) + 2
        row = dict(
            head=dict(
                start=source_start, end=source_start + len(left), text=left, confidence=score
            ),
            tail=dict(
                start=target_start, end=target_start + len(right), text=right, confidence=0.85
            ),
        )
        model = Mock()
        alias = "references_table: " + REFERENCE_DESCRIPTIONS["references_table"]
        model.extract.return_value = {"relation_extraction": {alias: [row], "references_table": []}}
        return model, row

    def test_display_and_skipped_sources_never_reach_ner_but_child_ocr_does(self):
        request = Mock(return_value=dict(entities=[], relations=[]))
        leaves = [
            dict(
                chunk_id="ui",
                text="[Technical image page 1]",
                structure_metadata=dict(display_only=True, text_source="visual_display_label"),
            ),
            dict(
                chunk_id="old-ui",
                text="[Technical image page 1]",
                structure_metadata=dict(ocr_status="skipped"),
            ),
            dict(
                chunk_id="real-child",
                text="RC8 Controller",
                structure_metadata=dict(ocr_status="completed", surya_parent_region_id="figure"),
            ),
        ]
        result = extract_graph_entities(dict(leaves=leaves), request)
        self.assertEqual(request.call_args.args[0], [dict(id="real-child", text="RC8 Controller")])
        self.assertEqual(set(result["source_coverage"]["excluded_ocr_ids"]), {"ui", "old-ui"})

    def test_ner_schema_does_not_request_contract_or_numeric_attribute_labels(self):
        predictor = Mock(device="cuda:0")
        predictor.inference.return_value = [[]]
        infer_entities([dict(id="source", text="RC8 Controller specifications")], predictor)
        from ai.ai_extract.services.gliner_entity_service import ENTITY_LABELS

        self.assertEqual(set(ENTITY_LABELS.values()), {"ENTITY"})
        self.assertNotIn("contract number", predictor.inference.call_args.kwargs["labels"])
        self.assertNotIn(
            "tax identification number", predictor.inference.call_args.kwargs["labels"]
        )

    def structure_classifier(self, **scores):
        predictor = Mock()
        predictor.classify_text.return_value = {
            "source_relation": [dict(label=k, confidence=v) for k, v in scores.items()]
        }
        opposite = dict(
            scores, supported=scores.get("disputed", 0), disputed=scores.get("supported", 0)
        )
        reverse = {"source_relation": [dict(label=k, confidence=v) for k, v in opposite.items()]}
        predictor.classify_text.side_effect = [predictor.classify_text.return_value] * 2 + [
            reverse
        ] * 2
        return predictor

    def test_ner_keeps_section_titles_when_only_retrieval_flag_is_set(self):
        request = Mock(return_value=dict(entities=[], relations=[]))
        tree = dict(
            leaves=[
                dict(
                    chunk_id="header",
                    text="Robot Vision",
                    retrieval_excluded=True,
                    structure_metadata={"ocr_status": "completed"},
                ),
                dict(
                    chunk_id="bad",
                    text="Unreliable OCR",
                    structure_metadata={"ocr_status": "rejected"},
                ),
            ]
        )
        result = extract_graph_entities(tree, request)
        self.assertEqual(request.call_args.args[0], [dict(id="header", text="Robot Vision")])
        self.assertEqual(result["source_coverage"]["completed_ids"], ["header"])
        self.assertEqual(result["source_coverage"]["without_entity_ids"], ["header"])
        self.assertEqual(result["source_coverage"]["excluded_ocr_ids"], ["bad"])

    def test_surya_headers_footers_remain_ner_sources_and_only_exclude_mentions(self):
        from ai.ai_extract.services.gliner_entity_service import source_text_eligible

        request = Mock(return_value=dict(entities=[], relations=[]))
        leaves = [
            dict(chunk_id="header", text="DENSO", layout_type="PageHeader"),
            dict(chunk_id="footer", text="Contact", layout_type="page_footer"),
            dict(chunk_id="section", text="Robot Viewer", layout_type="SectionHeader"),
            dict(chunk_id="body", text="The header is part of this product.", layout_type="Text"),
        ]
        result = extract_graph_entities(dict(leaves=leaves), request)
        self.assertEqual(
            [u["id"] for u in request.call_args.args[0]], ["header", "footer", "section", "body"]
        )
        self.assertEqual(result["source_coverage"]["excluded_layout_ids"], [])
        self.assertEqual(result["source_coverage"]["mention_excluded_ids"], ["footer", "header"])
        self.assertEqual(result["source_coverage"]["excluded_ocr_ids"], [])
        self.assertTrue(source_text_eligible(leaves[-1]))

    def test_only_mentions_from_page_headers_and_footers_are_withheld(self):
        leaves = [
            dict(chunk_id=kind, text="ABC", layout_type=kind, node_id="root", ancestor_ids=["root"])
            for kind in ("page_header", "page_footer", "title", "paragraph")
        ]
        tree = dict(
            nodes=[dict(id="root", kind="document", parent_id=None)],
            leaves=leaves,
            source_fingerprint="test",
        )
        entities = [
            dict(
                key=kind,
                source_id=kind,
                source_ids=[kind],
                start=0,
                end=3,
                name="ABC",
                entity_type="ENTITY",
                confidence=0.9,
            )
            for kind in ("page_header", "page_footer", "title", "paragraph")
        ]
        tree["knowledge_graph"] = dict(entities=entities, relations=[])
        run = SimpleNamespace(
            pk=1,
            version_id=2,
            version=SimpleNamespace(contract=SimpleNamespace(pk=3, company_id=4)),
        )
        _, nodes, edges = projection(run, tree)
        self.assertEqual(sum(n.get("category") == "entity" for n in nodes), 4)
        self.assertEqual(
            {e["source_leaf_id"] for e in edges if e["type"] == "MENTIONS"}, {"title", "paragraph"}
        )

    def test_batch_keeps_surya_regions_as_independent_texts(self):
        predictor = Mock(device="cuda:0")
        mention = dict(start=0, end=3, text="ABC", label=KEPT, score=0.9)
        predictor.inference.return_value = [[mention], [mention]]
        result = infer_entities(
            [dict(id="region-a", text="ABC supplier"), dict(id="region-b", text="ABC customer")],
            predictor,
        )
        self.assertEqual(
            predictor.inference.call_args.kwargs["texts"], ["ABC supplier", "ABC customer"]
        )
        self.assertEqual({e["source_id"] for e in result["entities"]}, {"region-a", "region-b"})
        self.assertEqual(len(result["entities"]), 2)

    # Cross-document linking saves the run once more after enrichment; this test covers enrichment alone.
    @override_settings(A3_CROSS_DOCUMENT_LINKS_ENABLED=False)
    def test_enrichment_preserves_sources_and_indexes(self):
        from ai.ai_extract.services.layout_service import rebuild_document_graph

        tree = dict(
            source_fingerprint="x",
            nodes=[{"id": "root"}],
            leaves=[{"chunk_id": "u1", "text": "ABC"}],
            knowledge_graph={"relations": [{"predicate": "references"}], "source_relations": []},
        )
        run = SimpleNamespace(
            id=29, status="COMPLETED", total_pages=1, structure=tree, dense_points_count=129
        )
        extracted = dict(
            provider="gliner", status="complete", entities=[{"key": "mention"}], errors=[]
        )

        def prepare(run, progress, previous=None):
            run.structure["knowledge_graph"] = dict(tree["knowledge_graph"], **extracted)

        with (
            patch("ai.ai_extract.services.layout_service.analyze_document", side_effect=prepare),
            patch(
                "ai.ai_extract.services.document_graph_service.sync_graph",
                return_value={"status": "ready"},
            ) as sync,
            patch("ai.ai_extract.services.layout_service.layout_repository.save_run") as save,
        ):
            rebuild_document_graph(run)
        for key, value in tree["leaves"][0].items():
            self.assertEqual(run.structure["leaves"][0][key], value)
        self.assertEqual(run.structure["nodes"], tree["nodes"])
        self.assertEqual(
            run.structure["knowledge_graph"]["relations"], tree["knowledge_graph"]["relations"]
        )
        self.assertEqual(run.dense_points_count, 129)
        self.assertEqual(run.status, "COMPLETED")
        sync.assert_called_once_with(run)
        save.assert_called_once_with(run, ["structure"])

    def test_partial_enrichment_does_not_replace_saved_graph(self):
        from ai.ai_extract.services.layout_service import rebuild_document_graph

        tree = dict(source_fingerprint="x")
        run = SimpleNamespace(id=29, status="COMPLETED", total_pages=1, structure=tree)
        with (
            patch(
                "ai.ai_extract.services.layout_service.analyze_document",
                side_effect=RuntimeError("Model unavailable"),
            ),
            patch("ai.ai_extract.services.document_graph_service.sync_graph") as sync,
            patch("ai.ai_extract.services.layout_service.layout_repository.save_run") as save,
        ):
            with self.assertRaises(RuntimeError):
                rebuild_document_graph(run)
        self.assertIs(run.structure, tree)
        sync.assert_not_called()
        save.assert_not_called()

    def test_source_offset_is_preserved_without_generating_relations(self):
        text = "Công ty ABC không phải thanh toán 100 triệu đồng."
        start = text.index("ABC")
        predictor = Mock(device="cuda:0")
        predictor.inference.return_value = [
            [dict(start=start, end=start + 3, text="ABC", label=KEPT, score=0.9)]
        ]
        result = infer_entities([dict(id="u1", text=text)], predictor)
        self.assertEqual(result["entities"][0]["name"], "ABC")
        self.assertEqual(result["entities"][0]["start"], start)
        self.assertEqual(result["relations"], [])

    def test_production_ner_adapter_rejects_semantic_relations(self):
        from ai.ai_extract.services.gliner_entity_service import (
            request_entities,
            ENTITY_SCHEMA,
            MODEL_ID,
        )

        response = dict(
            model=MODEL_ID,
            provider="gliner",
            entity_schema=ENTITY_SCHEMA,
            extraction_mode="entities_only",
            entities=[],
            relations=[],
        )
        with patch(
            "ai.ai_extract.services.gliner_entity_service._request_runtime", return_value=response
        ):
            self.assertEqual(request_entities([])["relations"], [])
            response["relations"] = [dict(predicate="supports")]
            with self.assertRaises(ValueError):
                request_entities([])

    def test_default_ner_does_not_request_or_accept_relation_decoding(self):
        predictor = Mock(device="cuda:0")
        predictor.inference.return_value = [[]]
        result = infer_entities([dict(id="u", text="RC8 supports encoder HUB.")], predictor)
        self.assertEqual(predictor.inference.call_args.kwargs["relations"], [])
        self.assertFalse(predictor.inference.call_args.kwargs["return_relations"])
        self.assertTrue(predictor.inference.call_args.kwargs["flat_ner"])
        self.assertFalse(predictor.inference.call_args.kwargs["multi_label"])
        self.assertEqual(result["extraction_mode"], "entities_only")
        self.assertEqual(result["relations"], [])

    def test_contract_reads_joined_blocks_with_gliner25(self):
        from ai.ai_extract.services.gliner_entity_service import ContractSpans

        text = "Ông PHAN VĂN Y ký với Công ty Jupiter LLC"
        span = lambda a, b, s: dict(start=a, end=b, text=text[a:b], confidence=s)
        v25 = Mock(device="cuda:0")
        # 2.5 reads both blocks joined; its spans go back to their own block, and one across the join is dropped.
        joined = text + "\nBên B"
        at = text.index("Jupiter")
        v25.extract_entities_long.return_value = dict(entities={
            "họ tên người": [span(4, 14, 0.8)],
            "tên công ty": [span(at, at + 11, 0.7), dict(start=len(text) + 1, end=len(joined), text="Bên B", confidence=0.9),
                            dict(start=at, end=len(joined), text=joined[at:], confidence=0.9)],
        })
        result = infer_entities([dict(id="u", text=text), dict(id="v", text="Bên B")], ContractSpans(v25), contract=True)
        self.assertEqual(v25.extract_entities_long.call_args.args[0], joined + "\n")
        # Only names of people and organizations are asked for; dates, amounts and numbers are not.
        self.assertEqual(
            set(v25.extract_entities_long.call_args.args[1]),
            {"tên công ty", "tên ngân hàng", "tên cơ quan hoặc tổ chức", "tên văn bản pháp luật", "họ tên người"},
        )
        self.assertEqual(
            [(e["source_id"], e["name"], e["label"]) for e in result["entities"]],
            [("u", "PHAN VĂN Y", "họ tên người"), ("u", "Jupiter LLC", "tên công ty"), ("v", "Bên B", "tên công ty")],
        )

    def test_hallucinated_label_span_and_low_confidence_are_rejected(self):
        rows = [
            dict(start=0, end=3, text="XYZ", label=KEPT, score=0.9),
            dict(start=0, end=3, text="ABC", label="pays_to", score=0.9),
            dict(start=0, end=3, text="ABC", label=KEPT, score=0.4),
        ]
        self.assertEqual(validate_mentions("ABC", rows), [])

    def test_same_spelling_at_different_positions_does_not_merge(self):
        leaf = dict(chunk_id="u1", text="ABC và ABC", node_id="root", ancestor_ids=["root"])
        items = [
            dict(
                source_id="u1", start=a, end=a + 3, name="ABC", entity_type="ENTITY", confidence=0.9
            )
            for a in (0, 7)
        ]
        tree = dict(
            nodes=[dict(id="root", kind="document", parent_id=None)],
            leaves=[leaf],
            source_fingerprint="x",
        )
        tree["knowledge_graph"] = extract_graph_entities(
            tree, lambda batch: dict(entities=items, relations=[])
        )
        self.assertEqual(len({e["key"] for e in tree["knowledge_graph"]["entities"]}), 2)
        run = SimpleNamespace(
            pk=1,
            version_id=2,
            version=SimpleNamespace(contract=SimpleNamespace(pk=3, company_id=4)),
        )
        _, nodes, edges = projection(run, tree)
        mentions = [n for n in nodes if n.get("category") == "entity"]
        self.assertTrue(all("entity_type" not in n for n in mentions))
        self.assertEqual(sum(e["type"] == "MENTIONS" for e in edges), 2)
        self.assertTrue(
            all(
                e["source_leaf_id"] == "u1"
                for e in edges
                if e.get("origin") == "gliner_source_span"
            )
        )
        self.assertFalse(any(e["type"] == "RELATED" for e in edges))

    def test_ner_cannot_smuggle_generated_semantic_relations(self):
        tree = dict(leaves=[dict(chunk_id="u1", text="ABC pays DEF.")])
        result = extract_graph_entities(
            tree, lambda batch: dict(entities=[], relations=[dict(predicate="pays_to")])
        )
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["entities"], [])

    def test_ner_only_rejects_even_allowlisted_and_source_grounded_relations(self):
        source = "ABC supports XYZ."
        items = [
            dict(
                source_id="u1", start=a, end=a + 3, name=name, entity_type="ENTITY", confidence=0.9
            )
            for a, name in ((0, "ABC"), (13, "XYZ"))
        ]
        link = dict(
            source_id="u1",
            from_key=mention_key(items[0]),
            to_key=mention_key(items[1]),
            predicate="supports",
            quote=source,
            confidence=0.9,
        )
        result = extract_graph_entities(
            dict(leaves=[dict(chunk_id="u1", text=source)]),
            lambda batch: dict(entities=items, relations=[link]),
        )
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["relations"], [])
        self.assertIn("NER-only", result["errors"][0]["reason"])

    def test_relex_cannot_link_entities_from_different_surya_regions(self):
        items = [
            dict(source_id=source, start=0, end=3, name=name, entity_type="ENTITY", confidence=0.9)
            for source, name in (("a", "ABC"), ("b", "XYZ"))
        ]
        link = dict(
            source_id="a",
            from_key=mention_key(items[0]),
            to_key=mention_key(items[1]),
            predicate="supports",
            quote="ABC",
            confidence=0.9,
        )
        result = extract_graph_entities(
            dict(leaves=[dict(chunk_id="a", text="ABC"), dict(chunk_id="b", text="XYZ")]),
            lambda batch: dict(entities=items, relations=[link]),
        )
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["relations"], [])

    def test_boolean_score_and_self_relations_are_rejected(self):
        source = "ABC supports XYZ."
        items = [
            dict(
                source_id="u1", start=a, end=a + 3, name=name, entity_type="ENTITY", confidence=0.9
            )
            for a, name in ((0, "ABC"), (13, "XYZ"))
        ]
        link = dict(
            source_id="u1",
            from_key=mention_key(items[0]),
            to_key=mention_key(items[1]),
            predicate="supports",
            quote=source,
            confidence=0.9,
        )
        for bad in (dict(link, confidence=True), dict(link, to_key=link["from_key"])):
            with self.subTest(relation=bad):
                result = extract_graph_entities(
                    dict(leaves=[dict(chunk_id="u1", text=source)]),
                    lambda batch: dict(entities=items, relations=[bad]),
                )
                self.assertEqual(result["status"], "unavailable")
                self.assertEqual(result["relations"], [])
        self.assertEqual(
            validate_mentions(
                "ABC", [dict(start=0, end=3, text="ABC", label=KEPT, score=True)]
            ),
            [],
        )

    def test_long_source_is_fully_windowed_without_changing_text(self):
        text = " ".join("word" + str(i) for i in range(500))
        windows = list(text_windows(text))
        self.assertGreater(len(windows), 1)
        self.assertEqual(windows[0][0], 0)
        self.assertEqual(windows[-1][0] + len(windows[-1][1]), len(text))
        self.assertTrue(all(text[offset : offset + len(part)] == part for offset, part in windows))
        self.assertTrue(
            all(
                windows[i + 1][0] < windows[i][0] + len(windows[i][1])
                for i in range(len(windows) - 1)
            )
        )

    def test_unavailable_runtime_does_not_retry_every_source_batch(self):
        tree = dict(leaves=[dict(chunk_id=str(i), text="ABC") for i in range(40)])
        request = Mock(side_effect=RuntimeError("Model not installed"))
        result = extract_graph_entities(tree, request)
        request.assert_called_once()
        self.assertEqual(result["status"], "unavailable")

    def test_duplicate_sources_are_rejected_before_any_entity_model_call(self):
        request = Mock()
        with self.assertRaisesRegex(ValueError, "Duplicate entity source IDs"):
            extract_graph_entities(
                dict(leaves=[dict(chunk_id="same", text=text) for text in ("A", "B")]), request
            )
        request.assert_not_called()

    def test_larger_transport_batches_preserve_independent_sources_and_coverage(self):
        tree = dict(leaves=[dict(chunk_id=str(i), text="Source " + str(i)) for i in range(130)])
        request = Mock(side_effect=lambda units: dict(entities=[], relations=[]))
        result = extract_graph_entities(tree, request)
        self.assertEqual([len(call.args[0]) for call in request.call_args_list], [64, 64, 2])
        self.assertEqual(result["source_coverage"]["completed_ids"], [str(i) for i in range(130)])
        self.assertEqual(result["status"], "complete")
