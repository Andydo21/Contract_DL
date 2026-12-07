"""Verify page concurrency and failure isolation without calling real models."""

from contextlib import nullcontext
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock, patch

from django.test import SimpleTestCase, TestCase, override_settings

from ai.ai_extract.services.contract_pipeline_service import IndexResult
from ai.ai_extract.services.layout_service import PageExtractionSession


# Loaded here: patch.dict('sys.modules') below drops any module first imported inside it, and later patches would miss.
from ai.ai_extract.services import gliner_entity_service  # noqa: E402,F401


class WorkflowLeaseTests(SimpleTestCase):
    def lease(self, available=True):
        database = Mock(vendor="postgresql")
        lease = Mock(settings_dict={})
        cursor = Mock()
        cursor.fetchone.return_value = (available,)
        lease.cursor.return_value = MagicMock(
            __enter__=Mock(return_value=cursor), __exit__=Mock(return_value=False)
        )
        database.copy.return_value = lease
        return database, lease, cursor

    def test_keepalive_runs_during_model_work_and_connection_always_closes(self):
        from ai.ai_extract.repositories import layout_repository as repository

        database, lease, cursor = self.lease()
        heartbeat = Event()
        cursor.execute.side_effect = lambda sql, *args: (
            heartbeat.set() if sql == "SELECT 1" else None
        )
        with (
            patch("django.db.connections", {"default": database}),
            patch.object(repository, "WORKFLOW_HEARTBEAT_SECONDS", 0.01),
        ):
            with repository.workflow_slot() as available:
                self.assertTrue(available)
                self.assertTrue(heartbeat.wait(2))
                lease.close.assert_not_called()
        lease.close.assert_called_once()

    def test_broken_cleanup_cannot_mask_success_or_original_work_error(self):
        from django.db import OperationalError
        from ai.ai_extract.repositories import layout_repository as repository

        for failure in (False, True):
            database, lease, cursor = self.lease()
            lease.rollback.side_effect = OperationalError("SSL EOF")
            with (
                patch("django.db.connections", {"default": database}),
                self.assertLogs(repository.__name__, level="WARNING"),
            ):
                if failure:
                    with self.assertRaisesRegex(ValueError, "work failed"):
                        with repository.workflow_slot():
                            raise ValueError("work failed")
                else:
                    with repository.workflow_slot() as available:
                        self.assertTrue(available)
            lease.close.assert_called_once()

    def test_lost_lease_refuses_further_writes_instead_of_reconnecting_lease(self):
        from django.db import OperationalError
        from ai.ai_extract.repositories import layout_repository as repository

        database, lease, cursor = self.lease()
        closed = Event()
        lease.close.side_effect = closed.set

        def query(sql, *args):
            if sql == "SELECT 1":
                raise OperationalError("connection lost")

        cursor.execute.side_effect = query
        with (
            patch("django.db.connections", {"default": database}),
            patch.object(repository, "WORKFLOW_HEARTBEAT_SECONDS", 0.01),
        ):
            with repository.workflow_slot():
                self.assertTrue(closed.wait(2))
                with self.assertRaisesRegex(RuntimeError, "refusing further writes"):
                    repository.ensure_write_connection()
        database.copy.assert_called_once()

    def test_busy_lock_returns_false_without_a_heartbeat(self):
        from ai.ai_extract.repositories import layout_repository as repository

        database, lease, cursor = self.lease(False)
        with patch("django.db.connections", {"default": database}):
            with repository.workflow_slot() as available:
                self.assertFalse(available)
        self.assertFalse(any(call.args[0] == "SELECT 1" for call in cursor.execute.call_args_list))
        lease.close.assert_called_once()


class WriteConnectionTests(SimpleTestCase):
    def test_cell_ocr_disagreement_is_kept_with_source_and_warning(self):
        from tempfile import TemporaryDirectory
        from PIL import Image
        from ai.ai_extract.services.layout_service import extract_page_tables
        from ai.ai_extract.services.table_lines_service import TABLE_CELL_POLICY
        from ai.ai_extract.services.inference_runtime_service import PipelineProgress

        with TemporaryDirectory() as directory:
            Image.new("RGB", (200, 100), "white").save(Path(directory) / "page.png")
            block = SimpleNamespace(
                text="32 mm",
                layout_type="table",
                bbox=[0, 0, 1000, 1000],
                structure_metadata=dict(text_source="surya_ocr", table_cells=[dict(text="32 mm")]),
            )
            page = SimpleNamespace(
                page_number=1, blocks=[block], text=block.text, image_path="page.png"
            )
            result = dict(
                table_structure_status="cell_aware",
                table_structure_policy=TABLE_CELL_POLICY,
                table_rows=[["33 mm"]],
                table_cells=[
                    dict(row=1, column=1, rowspan=1, colspan=1, text="33 mm", bbox=[0, 0, 200, 100])
                ],
                table_structure_review=dict(
                    rows=1,
                    columns=1,
                    image_size=[200, 100],
                    source_quotations=1,
                    source_quotations_covered=0,
                    missing_source_quotations=["32 mm"],
                    structure_warnings=["source_quotations_not_covered_by_cell_ocr"],
                ),
            )
            with (
                override_settings(MEDIA_ROOT=directory, RAG_INFERENCE_URL="http://inference"),
                patch(
                    "requests.post",
                    return_value=Mock(status_code=200, json=Mock(return_value=result)),
                ),
            ):
                counts = extract_page_tables(page, PipelineProgress(1))
            self.assertEqual(counts["completed"], 1)
            self.assertEqual(block.text, "33 mm")
            self.assertEqual(block.structure_metadata["table_original_text"], "32 mm")
            self.assertEqual(block.structure_metadata["text_source"], "surya_table_cell_ocr")
            self.assertEqual(block.structure_metadata["table_rows"], [["33 mm"]])
            self.assertEqual(
                block.structure_metadata["table_structure_review"]["missing_source_quotations"],
                ["32 mm"],
            )

    def test_successful_cell_reconstruction_preserves_source_for_ner_and_embedding(self):
        from tempfile import TemporaryDirectory
        from PIL import Image
        from ai.ai_extract.services.layout_service import extract_page_tables
        from ai.ai_extract.services.table_lines_service import TABLE_CELL_POLICY
        from ai.ai_extract.services.inference_runtime_service import PipelineProgress

        with TemporaryDirectory() as directory:
            Image.new("RGB", (200, 100), "white").save(Path(directory) / "page.png")
            original = "Original OCR\nwith source line breaks"
            block = SimpleNamespace(
                text=original,
                layout_type="table",
                bbox=[0, 0, 1000, 1000],
                structure_metadata=dict(text_source="surya_ocr", table_cells=[dict(text=original)]),
            )
            page = SimpleNamespace(
                page_number=1, blocks=[block], text=original, image_path="page.png"
            )
            result = dict(
                table_structure_status="cell_aware",
                table_structure_policy=TABLE_CELL_POLICY,
                table_rows=[[original]],
                table_cells=[
                    dict(
                        row=1, column=1, rowspan=1, colspan=1, text=original, bbox=[0, 0, 200, 100]
                    )
                ],
                table_structure_review=dict(
                    rows=1,
                    columns=1,
                    image_size=[200, 100],
                    source_quotations=1,
                    source_quotations_covered=1,
                ),
            )
            with (
                override_settings(MEDIA_ROOT=directory, RAG_INFERENCE_URL="http://inference"),
                patch(
                    "requests.post",
                    return_value=Mock(status_code=200, json=Mock(return_value=result)),
                ),
            ):
                counts = extract_page_tables(page, PipelineProgress(1))
            self.assertEqual(counts, dict(completed=1, unresolved=0))
            self.assertEqual((block.text, page.text), (original, original))
            self.assertTrue(block.structure_metadata["table_source_text_retained"])

    def test_non_table_markup_is_not_promoted_and_source_text_is_preserved(self):
        from ai.ai_extract.services.layout_service import extract_page_tables
        from ai.ai_extract.services.inference_runtime_service import PipelineProgress

        for kind in ("list_group", "page_header", "page_footer", "paragraph"):
            block = SimpleNamespace(
                text="Original source",
                layout_type=kind,
                structure_metadata=dict(
                    text_source="surya_ocr", table_rows=[["Candidate"]], table_cells=[]
                ),
            )
            page = SimpleNamespace(page_number=1, blocks=[block], text=block.text)
            with self.subTest(kind=kind), patch("requests.post") as post:
                counts = extract_page_tables(page, PipelineProgress(1))
            post.assert_not_called()
            self.assertEqual(counts, dict(completed=0, unresolved=0))
            self.assertEqual(block.text, "Original source")
            self.assertNotIn("table_rows", block.structure_metadata)
            self.assertEqual(
                block.structure_metadata["table_markup_status"], "ignored_non_table_layout"
            )

    def test_physical_table_rejects_duplicate_cells_holes_and_outside_boxes(self):
        from copy import deepcopy
        from ai.ai_extract.services.layout_service import validate_table_cells

        valid = dict(
            table_structure_status="cell_aware",
            table_rows=[["A", "B"]],
            table_structure_review=dict(rows=1, columns=2),
            table_cells=[
                dict(row=1, column=1, rowspan=1, colspan=1, text="A", bbox=[0, 0, 100, 100]),
                dict(row=1, column=2, rowspan=1, colspan=1, text="B", bbox=[100, 0, 200, 100]),
            ],
        )
        validate_table_cells(valid, (200, 100))
        duplicate = deepcopy(valid)
        duplicate["table_cells"].append(duplicate["table_cells"][0])
        missing = deepcopy(valid)
        missing["table_cells"].pop()
        outside = deepcopy(valid)
        outside["table_cells"][1]["bbox"][2] = 201
        for malformed in (duplicate, missing, outside):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                validate_table_cells(malformed, (200, 100))

    def test_failed_physical_reconstruction_retains_source_without_candidate_grid(self):
        from ai.ai_extract.services.layout_service import extract_page_tables
        from ai.ai_extract.services.inference_runtime_service import PipelineProgress

        block = SimpleNamespace(
            text="Original OCR",
            layout_type="table",
            bbox=[0, 0, 1000, 1000],
            structure_metadata=dict(
                text_source="surya_ocr",
                structure_image_path="../outside.png",
                table_rows=[["Candidate"]],
                table_cells=[dict(text="Candidate")],
            ),
        )
        page = SimpleNamespace(page_number=1, blocks=[block], text=block.text)
        with override_settings(MEDIA_ROOT=Path("/private/media")):
            counts = extract_page_tables(page, PipelineProgress(1))
        self.assertEqual(counts, dict(completed=0, unresolved=1))
        self.assertEqual(block.text, "")
        self.assertEqual(block.structure_metadata["table_original_text"], "Original OCR")
        self.assertEqual(block.structure_metadata["table_structure_status"], "unresolved")
        self.assertNotIn("table_cells", block.structure_metadata)

    def test_extraction_entry_defaults_to_non_forced_ocr(self):
        from ai.ai_extract.services.contract_pipeline_service import LayoutExtractionService

        service = LayoutExtractionService()
        version = object()
        with (
            patch(
                "ai.ai_extract.repositories.layout_repository.workflow_slot",
                return_value=nullcontext(True),
            ),
            patch.object(service, "_extract_version") as extract,
        ):
            service.extract_version(version)
        extract.assert_called_once_with(version, force_ocr=False, ocr_only=False)

    def test_references_run_after_identity_and_before_graph_publication(self):
        from ai.ai_extract.services.layout_service import analyze_document
        from ai.ai_extract.services.inference_runtime_service import PipelineProgress

        tree = dict(source_fingerprint="source", leaves=[])
        run = SimpleNamespace(id=1, total_pages=2, structure=tree, version=None)
        events = []

        def reading(run):
            events.append("reading")
            tree["reading_analysis"] = dict(status="complete", source_ids=[])

        table = dict(
            from_id="a",
            to_id="t",
            kind="references",
            reference_type="references_table",
            origin="gliner2_layout_reference",
        )
        clause = dict(
            from_id="a", to_id="c", kind="references", origin="gliner2_described_relation"
        )

        def layout(tree, knowledge, **options):
            events.append("layout_references")
            return dict(
                knowledge,
                source_relations=[table],
                document_relations=dict(status="complete", accepted_reference_relations=1),
            )

        def linked(tree, *args):
            events.append("references")
            return [clause], dict(status="complete", accepted_reference_relations=1)

        with (
            patch(
                "ai.ai_extract.services.document_structure_service.prepare_reading",
                side_effect=reading,
            ),
            patch(
                "ai.ai_extract.services.gliner_entity_service.extract_graph_entities",
                return_value=dict(
                    status="complete", entities=[], relations=[], source_coverage=dict(completed_ids=[])
                ),
            ) as entities,
            patch(
                "ai.ai_extract.services.passage_reference_service.link_references",
                side_effect=linked,
            ) as references,
            patch(
                "ai.ai_extract.services.gliner_entity_service.enrich_layout_references",
                side_effect=layout,
            ),
            patch(
                "ai.ai_extract.services.gliner_identity_classifier.resolve_identities",
                return_value=dict(
                    status="complete", mentions=0, linked=0, unresolved=0, canonical_entities=0
                ),
            ) as identity,
            patch(
                "ai.ai_extract.repositories.extraction_repository.is_legal_document",
                return_value=True,
            ),
            patch("ai.ai_extract.services.layout_service.layout_repository.save_run"),
            patch("ai.ai_extract.services.document_graph_service.sync_graph") as sync,
        ):
            analyze_document(run, PipelineProgress(1))
        self.assertEqual(events, ["reading", "layout_references", "references"])
        # Entities and identities run before the law's references.
        entities.assert_called_once()
        identity.assert_called_once()
        self.assertIn("document_references", tree["pregraph_analysis"]["stages"])
        self.assertIn("layout_references", tree["pregraph_analysis"]["stages"])
        # Table references and clause references are kept side by side; neither linker removes the other's links.
        self.assertEqual(tree["knowledge_graph"]["source_relations"], [table, clause])
        self.assertEqual(
            tree["knowledge_graph"]["layout_references"]["accepted_reference_relations"], 1
        )
        self.assertEqual(
            tree["knowledge_graph"]["document_relations"]["accepted_reference_relations"], 1
        )
        references.assert_called_once()
        sync.assert_not_called()

    def test_unavailable_reference_provider_does_not_block_entity_pipeline(self):
        from ai.ai_extract.services.layout_service import analyze_document
        from ai.ai_extract.services.inference_runtime_service import PipelineProgress

        tree = dict(
            source_fingerprint="source",
            leaves=[],
            pregraph_analysis=dict(status="complete"),
            identity_resolution=dict(status="complete"),
        )
        run = SimpleNamespace(id=1, total_pages=1, structure=tree, version=None)

        def reading(run):
            tree["reading_analysis"] = dict(status="complete", source_ids=[])

        knowledge = dict(
            status="complete", entities=[], relations=[], source_coverage=dict(completed_ids=[])
        )
        with (
            patch(
                "ai.ai_extract.services.document_structure_service.prepare_reading",
                side_effect=reading,
            ),
            patch(
                "ai.ai_extract.services.gliner_entity_service.extract_graph_entities",
                return_value=knowledge,
            ),
            patch(
                "ai.ai_extract.services.passage_reference_service.link_references",
                side_effect=RuntimeError("provider down"),
            ) as references,
            patch(
                "ai.ai_extract.services.gliner_identity_classifier.resolve_identities",
                return_value=dict(
                    status="complete", mentions=0, linked=0, unresolved=0, canonical_entities=0
                ),
            ) as identity,
            patch(
                "ai.ai_extract.repositories.extraction_repository.is_legal_document",
                return_value=True,
            ),
            patch("ai.ai_extract.services.layout_service.layout_repository.save_run"),
        ):
            analyze_document(run, PipelineProgress(1))
        references.assert_called_once()
        self.assertEqual(tree["knowledge_graph"]["document_relations"]["status"], "unavailable")
        self.assertEqual(tree["pregraph_analysis"]["status"], "complete")

    def test_legal_document_keeps_entity_and_identity_stages(self):
        from ai.ai_extract.services.layout_service import analyze_document
        from ai.ai_extract.services.inference_runtime_service import PipelineProgress

        tree = dict(source_fingerprint="source", leaves=[])
        run = SimpleNamespace(id=1, total_pages=1, structure=tree, version=None)

        def reading(run):
            tree["reading_analysis"] = dict(status="complete", source_ids=[])

        knowledge = dict(
            status="complete", entities=[], relations=[], source_coverage=dict(completed_ids=[])
        )
        with (
            patch(
                "ai.ai_extract.services.document_structure_service.prepare_reading",
                side_effect=reading,
            ),
            patch(
                "ai.ai_extract.services.gliner_entity_service.extract_graph_entities",
                return_value=knowledge,
            ) as entities,
            patch(
                "ai.ai_extract.services.passage_reference_service.link_references",
                return_value=([], dict(status="complete", accepted_reference_relations=0)),
            ),
            patch(
                "ai.ai_extract.services.gliner_identity_classifier.resolve_identities",
                return_value=dict(
                    status="complete", mentions=0, linked=0, unresolved=0, canonical_entities=0
                ),
            ) as identity,
            patch(
                "ai.ai_extract.repositories.extraction_repository.is_legal_document",
                return_value=True,
            ),
            patch("ai.ai_extract.services.layout_service.layout_repository.save_run"),
        ):
            analyze_document(run, PipelineProgress(1))
        # Laws keep named state bodies and legal terms so they can be linked across documents.
        entities.assert_called_once()
        identity.assert_called_once()
        self.assertIn("whole_document_entities", tree["pregraph_analysis"]["stages"])

    def test_stale_connection_reopens_before_a_write_without_replaying_it(self):
        from ai.ai_extract.repositories.layout_repository import ensure_write_connection

        database = Mock(vendor="postgresql", in_atomic_block=False, connection=object())
        database.is_usable.return_value = False
        with patch("django.db.connections", {"default": database}):
            ensure_write_connection()
        database.close.assert_called_once()
        database.ensure_connection.assert_called_once()
        database.cursor.assert_not_called()

    def test_active_transaction_is_never_reconnected(self):
        from ai.ai_extract.repositories.layout_repository import ensure_write_connection

        database = Mock(vendor="postgresql", in_atomic_block=True, connection=object())
        with patch("django.db.connections", {"default": database}):
            ensure_write_connection()
        database.is_usable.assert_not_called()
        database.close.assert_not_called()


@override_settings(MEDIA_ROOT=Path("/test-media"))
class PagePipelineTests(SimpleTestCase):
    def test_duplicate_page_is_rejected_before_persistence(self):
        with PageExtractionSession(self.run_object()) as session:
            session.completed_pages.add(1)
            with patch("ai.ai_extract.repositories.layout_repository.persist_pages") as persist:
                with self.assertRaisesRegex(ValueError, "Duplicate extraction page"):
                    session.process_page(SimpleNamespace(page_number=1))
                persist.assert_not_called()
            with patch(
                "ai.ai_extract.repositories.layout_repository.persist_rendered_page"
            ) as persist:
                with self.assertRaisesRegex(ValueError, "Duplicate extraction page"):
                    session.start_page_image(1, Path("/test-media/1.png"), 10, 10)
                persist.assert_not_called()

    @override_settings(
        A3_KNOWLEDGE_ENABLED=True, A3_ENTITY_PROVIDER="gliner", A3_RELATED_PASSAGES_ENABLED=True
    )
    def test_dense_embedding_precedes_related_reranking_and_graph_publication(self):
        events = []
        run = self.run_object()
        run.structure = dict(leaves=[], structure_status="native_structure")

        def prepare(run, progress, **options):
            self.assertTrue(options["defer_related_passages"])
            events.append("entities")
            run.structure["knowledge_graph"] = dict(status="complete", schema="ner", entities=[])

        def related(run, progress):
            events.append("related")
            run.structure["related_passages"] = dict(status="complete", links=[])

        indexer = Mock()
        indexer.index_dense.side_effect = lambda *a, **k: (
            events.append("dense") or IndexResult("COMPLETED", 0)
        )
        with (
            patch("ai.ai_extract.services.layout_service.analyze_document", side_effect=prepare),
            patch(
                "ai.ai_extract.services.layout_service.build_related_passages", side_effect=related
            ),
            patch("ai.ai_extract.repositories.layout_repository.save_run"),
            patch(
                "ai.ai_extract.services.contract_pipeline_service.PlanACollectionIndexer",
                return_value=indexer,
            ),
            patch(
                "ai.ai_extract.services.document_graph_service.sync_graph",
                side_effect=lambda run: events.append("graph") or dict(status="ready"),
            ),
        ):
            with PageExtractionSession(run) as session:
                session.finish()
        self.assertEqual(events, ["entities", "dense", "related", "graph"])
        indexer.index_entities.assert_not_called()

    def setUp(self):
        for target in (
            "ai.legal_ai.services.knowledge_search_service.refresh_snapshot",
            "ai.ai_extract.repositories.layout_repository.ensure_write_connection",
        ):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

        # Whole-document model analysis has its own tests; these cover page flow.
        def prepare(run, progress, **options):
            run.structure["knowledge_graph"] = dict(status="complete", entities=[], relations=[])

        def related(run, progress):
            run.structure["related_passages"] = dict(status="disabled", links=[])

        for target, effect in (("analyze_document", prepare), ("build_related_passages", related)):
            patcher = patch(f"ai.ai_extract.services.layout_service.{target}", side_effect=effect)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_object(self):
        return SimpleNamespace(
            pk=7,
            id=7,
            version_id=3,
            version=SimpleNamespace(
                contract=SimpleNamespace(title="Source", id=2, company_id=1, contract_code="C")
            ),
            structure={},
            total_pages=0,
            total_blocks=0,
        )

    def test_structure_retains_previous_pages_without_rereading_old_blocks(self):
        observed = []

        def structure(records, title):
            observed.append([dict(record) for record in records])
            return dict(leaves=[], structure_status="native_structure")

        with (
            patch(
                "ai.ai_extract.services.layout_service.transaction.atomic", side_effect=nullcontext
            ),
            patch(
                "ai.ai_extract.repositories.layout_repository.persist_pages",
                side_effect=[
                    ([dict(chunk_id="block:1", text="Heading", page_number=1)], 1),
                    ([dict(chunk_id="block:2", text="Continued content", page_number=2)], 1),
                ],
            ) as persist,
            patch("ai.ai_extract.repositories.layout_repository.save_run"),
            patch(
                "ai.ai_extract.services.document_structure_service.analyze_document_structure",
                side_effect=structure,
            ),
            patch(
                "ai.ai_extract.services.document_graph_service.infer_relations",
                return_value={"status": "disabled"},
            ),
            patch(
                "ai.ai_extract.services.document_graph_service.sync_graph",
                return_value={"status": "ready"},
            ),
        ):
            with PageExtractionSession(self.run_object()) as session:
                session._index_visual = lambda number: IndexResult("SKIPPED")
                for number in (1, 2):
                    session.process_page(SimpleNamespace(page_number=number, blocks=[object()]))
        self.assertEqual(
            [[r["chunk_id"] for r in rows] for rows in observed],
            [["block:1"], ["block:1", "block:2"]],
        )
        self.assertTrue(
            all(
                call.kwargs == dict(incremental=True, cumulative=False)
                for call in persist.call_args_list
            )
        )

    def test_dense_waits_for_complete_document(self):
        indexer = Mock()
        indexer.index_dense.return_value = IndexResult("COMPLETED", 4)
        with (
            patch(
                "ai.ai_extract.services.layout_service.transaction.atomic", side_effect=nullcontext
            ),
            patch("ai.ai_extract.repositories.layout_repository.persist_rendered_page"),
            patch(
                "ai.ai_extract.repositories.layout_repository.persist_pages", return_value=([], 0)
            ),
            patch("ai.ai_extract.repositories.layout_repository.save_run"),
            patch(
                "ai.ai_extract.services.document_structure_service.analyze_document_structure",
                return_value=dict(leaves=[], structure_status="native_structure"),
            ),
            patch(
                "ai.ai_extract.services.document_graph_service.infer_relations",
                return_value={"status": "disabled"},
            ),
            patch(
                "ai.ai_extract.services.document_graph_service.sync_graph",
                return_value={"status": "ready"},
            ),
            patch(
                "ai.ai_extract.services.contract_pipeline_service.PlanACollectionIndexer",
                return_value=indexer,
            ),
        ):
            run = self.run_object()
            with PageExtractionSession(run) as session:
                for number in (1, 2):
                    session.start_page_image(
                        number, Path("/test-media") / f"{number}.png", 100, 200
                    )
                    with self.assertRaisesRegex(RuntimeError, "previous page"):
                        session.start_page_image(
                            number + 1, Path("/test-media/other.png"), 100, 200
                        )
                    session.process_page(SimpleNamespace(page_number=number, blocks=[]))
                    self.assertEqual(session.page_states[-1]["dense"], "DEFERRED")
                    indexer.index_dense.assert_not_called()
                session.finish()
        indexer.index_dense.assert_called_once_with(run, replace_existing=False)
        self.assertEqual(run.total_pages, 2)
        self.assertEqual(run.dense_points_count, 4)

    def test_dense_failure_is_recorded(self):
        indexer = Mock()
        indexer.index_dense.return_value = IndexResult("FAILED", error="embedding unavailable")
        with (
            patch(
                "ai.ai_extract.services.layout_service.transaction.atomic", side_effect=nullcontext
            ),
            patch(
                "ai.ai_extract.repositories.layout_repository.persist_pages", return_value=([], 0)
            ),
            patch("ai.ai_extract.repositories.layout_repository.save_run"),
            patch(
                "ai.ai_extract.services.document_structure_service.analyze_document_structure",
                return_value=dict(leaves=[], structure_status="native_structure"),
            ),
            patch(
                "ai.ai_extract.services.document_graph_service.infer_relations",
                return_value={"status": "disabled"},
            ),
            patch(
                "ai.ai_extract.services.document_graph_service.sync_graph",
                return_value={"status": "ready"},
            ),
            patch(
                "ai.ai_extract.services.contract_pipeline_service.PlanACollectionIndexer",
                return_value=indexer,
            ),
        ):
            run = self.run_object()
            with PageExtractionSession(run) as session:
                session.process_page(SimpleNamespace(page_number=1, blocks=[]))
                session.finish()
        self.assertEqual(run.dense_index_status, "FAILED")

    def test_health_does_not_wait_for_ocr_lock(self):
        from concurrent.futures import ThreadPoolExecutor
        from PIL import Image
        import base64, io
        from ai.ai_extract.views.inference_views import register_contract_rag

        routes = {}
        app = SimpleNamespace(
            get=lambda path: lambda fn: routes.setdefault(path, fn),
            post=lambda path: lambda fn: routes.setdefault(path, fn),
        )
        entered, release = Event(), Event()

        def ocr(*args):
            entered.set()
            if not release.wait(3):
                raise AssertionError("Health blocked behind OCR")
            return {"layout": []}

        buffer = io.BytesIO()
        Image.new("RGB", (2, 2)).save(buffer, "PNG")
        with (
            patch(
                "ai.ai_extract.services.surya_inference_service.create_surya_predictor",
                return_value=object(),
            ),
            patch("ai.ai_extract.services.surya_inference_service.surya_page", side_effect=ocr),
            patch.dict("sys.modules", fastapi=SimpleNamespace(HTTPException=RuntimeError)),
        ):
            register_contract_rag(app)
            with ThreadPoolExecutor(max_workers=2) as pool:
                task = pool.submit(
                    routes["/rag/extract_page"],
                    {"image_base64": base64.b64encode(buffer.getvalue()).decode()},
                )
                try:
                    self.assertTrue(entered.wait(2))
                    health = pool.submit(routes["/rag/health"]).result(timeout=1)
                    self.assertEqual(health["model_family"], "contract-a3")
                finally:
                    release.set()
                task.result(timeout=2)

    def test_failed_ocr_is_recorded_and_all_failed_document_is_not_completed(self):
        run = self.run_object()
        with (
            patch("ai.ai_extract.repositories.layout_repository.save_run"),
            patch(
                "ai.ai_extract.services.contract_pipeline_service.PlanACollectionIndexer"
            ) as indexer,
        ):
            with PageExtractionSession(run) as session:
                session.expected_pages = 1
                session.page_states = [dict(page_number=1)]
                session.fail_page(1, RuntimeError())
                self.assertEqual(session.page_states[0]["structure"], "FAILED")
                session.finish()
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(run.structure["processing"]["failed_pages"][0]["page_number"], 1)
        indexer.assert_not_called()

    def test_incomplete_document_retains_sources_but_never_publishes_final_graph(self):
        indexer = Mock()
        indexer.index_dense.return_value = IndexResult("COMPLETED", 2)
        with (
            patch("ai.ai_extract.repositories.layout_repository.save_run"),
            patch(
                "ai.ai_extract.services.document_graph_service.sync_graph",
                return_value={"status": "ready"},
            ) as publish,
            patch(
                "ai.ai_extract.services.contract_pipeline_service.PlanACollectionIndexer",
                return_value=indexer,
            ),
        ):
            run = self.run_object()
            with PageExtractionSession(run) as session:
                session.records = [
                    dict(page_number=1, text="good source"),
                    dict(page_number=3, text="other source"),
                ]
                session.failed_pages = [
                    dict(page_number=2, stage="surya", error_type="RuntimeError")
                ]
                run.structure = dict(leaves=session.records)
                run.total_pages = 2
                session.finish()
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(run.total_pages, 2)
        indexer.index_dense.assert_not_called()
        publish.assert_not_called()
        self.assertIn("Failed pages: 2", run.error_message)
        self.assertEqual(run.structure["processing"]["failed_pages"][0]["page_number"], 2)


class RenderedPagePersistenceTests(TestCase):
    def test_ocr_fills_rendered_page_without_duplicate_or_changing_old_run(self):
        from contract.contracts.models import Company, Contract, ContractVersion
        from ai.ai_extract.models import (
            LayoutExtractionRun,
            LayoutExtractionPage,
            LayoutExtractionBlock,
        )
        from ai.ai_extract.repositories.layout_repository import (
            persist_rendered_page,
            persist_pages,
        )

        company = Company.objects.create(company_name="Test", tax_code="PAGE")
        contract = Contract.objects.create(company=company, contract_code="PAGE", title="Test")
        version = ContractVersion.objects.create(contract=contract)
        old_run = LayoutExtractionRun.objects.create(version=version)
        old_page = LayoutExtractionPage.objects.create(
            run=old_run, page_number=1, extracted_text="Old source"
        )
        run = LayoutExtractionRun.objects.create(version=version)
        rendered = persist_rendered_page(run, 1, "page.png", 100, 200)
        block = SimpleNamespace(
            order=1, text="OCR source", layout_type="paragraph", bbox=[0, 0, 100, 100], confidence=1
        )
        page = SimpleNamespace(
            page_number=1,
            width=100,
            height=200,
            image_path="page.png",
            text="OCR source",
            blocks=[block],
        )
        records, count = persist_pages(run, SimpleNamespace(pages=[page]), incremental=True)
        rendered.refresh_from_db()
        old_page.refresh_from_db()
        self.assertEqual(run.pages.count(), 1)
        self.assertEqual(rendered.extracted_text, "OCR source")
        self.assertEqual(count, 1)
        self.assertEqual(records[0]["text"], "OCR source")
        self.assertEqual(old_page.extracted_text, "Old source")

        # Returning only the new page must not SELECT any existing block rows.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        second = SimpleNamespace(
            page_number=2,
            width=100,
            height=200,
            image_path="two.png",
            text="Second page",
            blocks=[block],
        )
        with CaptureQueriesContext(connection) as queries:
            current, count = persist_pages(
                run, SimpleNamespace(pages=[second]), incremental=True, cumulative=False
            )
        self.assertEqual(count, 1)
        self.assertEqual([r["page_number"] for r in current], [2])
        self.assertNotEqual(current[0]["chunk_id"], records[0]["chunk_id"])
        self.assertFalse(
            any(
                "SELECT" in q["sql"].upper() and LayoutExtractionBlock._meta.db_table in q["sql"]
                for q in queries
            )
        )


class ProgressLogTests(SimpleTestCase):
    def test_slow_step_emits_heartbeat_and_stops_it_when_step_completes(self):
        from ai.ai_extract.services.inference_runtime_service import PipelineProgress

        waiting = Event()
        records = []
        progress = PipelineProgress("contract_run_7")

        def emit(stage, event, **fields):
            records.append((stage, event, fields))
            if event == "waiting":
                waiting.set()

        with patch.object(progress, "emit", side_effect=emit):
            with progress.stage("surya", heartbeat_seconds=0.01, page=2, total_pages=14):
                self.assertTrue(waiting.wait(1))
        self.assertEqual(records[0][1], "started")
        self.assertEqual(records[-1][1], "completed")
        self.assertEqual(records[-1][2]["page"], 2)
        self.assertGreaterEqual(records[-1][2]["elapsed_s"], 0.01)

    def test_failed_step_logs_error_type_and_does_not_swallow_exception(self):
        import json
        from ai.ai_extract.services.inference_runtime_service import PipelineProgress

        with self.assertLogs("ai_extract.pipeline", level="INFO") as logs:
            with self.assertRaises(RuntimeError):
                with PipelineProgress(7).stage("dense_index", page=2):
                    raise RuntimeError("Sensitive source content must not enter logs")
        record = json.loads(logs.records[-1].getMessage().removeprefix("AI Extract "))
        self.assertEqual(record["run"], 7)
        self.assertEqual(record["event"], "failed")
        self.assertEqual(record["error_type"], "RuntimeError")
        self.assertNotIn("Sensitive source", str(logs.output))
