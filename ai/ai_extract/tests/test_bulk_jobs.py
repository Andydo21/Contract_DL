"""Bulk jobs of the A3 dashboard: documents go in order, each linking only to those already done."""

import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import ObjectDoesNotExist
from django.test import SimpleTestCase

from ai.ai_extract.services import bulk_service


def contract(pk):
    return SimpleNamespace(
        pk=pk, company_id=1, title=f"Văn bản {pk}", latest_version=SimpleNamespace(pk=pk * 10)
    )


class BulkJobTests(SimpleTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        patcher = patch.object(bulk_service, "job_dir", return_value=Path(self.folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.folder.cleanup)

    def job(self, ids, mode="rerun"):
        job = dict(
            id="a" * 32,
            mode=mode,
            user_id=1,
            status="queued",
            done=0,
            error=None,
            pid=None,
            items=[
                dict(contract_id=i, title=f"Văn bản {i}", status="waiting", run_id=None, error=None)
                for i in ids
            ],
        )
        bulk_service.write_job(job)
        return job

    def test_a_job_is_hidden_from_other_users(self):
        bulk_service.write_job(self.job([1]))
        for user, visible in [((1, False), True), ((2, False), False), ((3, True), True)]:
            user = SimpleNamespace(pk=user[0], is_superuser=user[1])
            with self.subTest(user=user):
                if visible:
                    self.assertEqual(bulk_service.visible_job(user, "a" * 32)["user_id"], 1)
                else:
                    self.assertRaises(
                        ObjectDoesNotExist, bulk_service.visible_job, user, "a" * 32
                    )

    def run_job(
        self,
        ids,
        failing=(),
        mode="rerun",
        completed=True,
        deleted=(),
        deleted_during=(),
        cancelled=(),
    ):
        calls, relinked, self.purged = [], [], []
        gone = set(deleted)

        def enrich(run, deferred_contract_ids=()):
            if run.pk in failing:
                raise RuntimeError("Neo4j publication unavailable")
            calls.append((run.pk, set(deferred_contract_ids)))
            gone.update({run.pk} & set(deleted_during))

        job = self.job(ids, mode)
        for item in job["items"]:
            if item["contract_id"] in cancelled:
                item["status"] = bulk_service.SKIPPED
        bulk_service.write_job(job)
        with (
            patch(
                "ai.ai_extract.repositories.layout_repository.contracts_by_ids",
                return_value={i: contract(i) for i in ids},
            ),
            patch(
                "ai.ai_extract.repositories.layout_repository.contract_exists",
                side_effect=lambda pk: pk not in gone,
            ),
            patch(
                "ai.ai_extract.services.layout_service.delete_indexes",
                side_effect=lambda company, pk, keys=(): self.purged.append(pk),
            ),
            patch(
                "ai.ai_extract.repositories.layout_repository.latest_run",
                side_effect=lambda version, completed=False: (
                    SimpleNamespace(pk=version.pk // 10) if completed and completed_runs else None
                ),
            ),
            patch(
                "ai.ai_extract.repositories.layout_repository.run_with_contract",
                side_effect=lambda pk: SimpleNamespace(pk=pk),
            ),
            patch(
                "ai.ai_extract.services.layout_service.enrich_entity_graph", side_effect=enrich
            ),
            patch("ai.ai_extract.services.layout_service.rebuild_vector_indexes", return_value=[]),
            patch(
                "ai.ai_extract.services.layout_service.link_other_documents",
                side_effect=lambda run, progress: relinked.append(run.pk),
            ),
            patch("ai.ai_extract.services.inference_runtime_service.PipelineProgress"),
            patch("ai.ai_extract.services.layout_service.LayoutExtractionService") as service,
        ):
            completed_runs = completed
            service.return_value.extract_version.side_effect = lambda version, **kw: (
                SimpleNamespace(pk=version.pk // 10, status="COMPLETED")
            )
            job = bulk_service.run_job("a" * 32)
        return job, calls, relinked, service

    def test_each_document_defers_its_links_to_the_ones_after_it(self):
        job, calls, relinked, _ = self.run_job([1, 2, 3])
        self.assertEqual(calls, [(1, {2, 3}), (2, {3}), (3, set())])
        self.assertEqual((job["status"], job["done"], relinked), ("complete", 3, []))
        self.assertEqual(
            [i["status"] for i in bulk_service.read_job("a" * 32)["items"]], ["complete"] * 3
        )

    def test_a_contract_deleted_before_its_turn_is_skipped_and_the_others_go_on(self):
        job, calls, _, _ = self.run_job([1, 2, 3], deleted={2})
        self.assertEqual([c[0] for c in calls], [1, 3])
        self.assertEqual(
            [i["status"] for i in job["items"]], ["complete", bulk_service.SKIPPED, "complete"]
        )
        self.assertEqual(job["status"], "complete")

    def test_an_extracted_contract_goes_on_to_its_risk_analysis_unless_law_or_analysed(self):
        repository = "ai.ai_extract.repositories.layout_repository."
        for law, analysed, queued in ((False, False, True), (True, False, False), (False, True, False)):
            with (
                self.subTest(law=law, analysed=analysed),
                patch(repository + "is_legal_contract", return_value=law),
                patch(repository + "has_risk_analysis", return_value=analysed),
                patch(repository + "user_by_id", side_effect=lambda pk: f"user {pk}"),
                patch.object(bulk_service, "start", side_effect=RuntimeError("queue down")) as start,
            ):
                job = self.run_job([4], mode="extract")[0]
                self.assertEqual(job["status"], "complete")  # a failure to queue it is not one of the extraction
                self.assertEqual(
                    [c.args for c in start.call_args_list], [("user 1", [4], "risk")] if queued else []
                )

    def test_the_page_follows_the_newest_risk_job_and_a_dead_one_counts_as_failed(self):
        self.assertIsNone(bulk_service.risk_job(1))
        job = self.job([1], "risk")
        self.assertEqual(bulk_service.risk_job(1)["status"], "waiting")
        self.assertIsNone(bulk_service.risk_job(2))
        job.update(status="failed", error="stopped")
        bulk_service.write_job(job)
        self.assertEqual(
            bulk_service.risk_job(1), dict(status="failed", progress=None, error="stopped")
        )

    def test_a_cancelled_item_is_skipped(self):
        job, calls, _, _ = self.run_job([1, 2], cancelled={1})
        self.assertEqual([c[0] for c in calls], [2])
        self.assertEqual(job["items"][0]["status"], bulk_service.SKIPPED)

    def test_a_contract_deleted_while_processed_has_its_index_cleaned(self):
        job, calls, _, _ = self.run_job([1, 2], deleted_during={1})
        self.assertEqual(self.purged, [1])
        self.assertEqual([i["status"] for i in job["items"]], [bulk_service.SKIPPED, "complete"])

    def test_cancel_drops_waiting_items_and_reports_a_running_one(self):
        job = self.job([1, 2, 3])
        job["items"][0]["status"] = "running"
        bulk_service.write_job(job)
        self.assertTrue(bulk_service.cancel_contract(1))
        self.assertFalse(bulk_service.cancel_contract(2))
        items = bulk_service.read_job("a" * 32)["items"]
        self.assertEqual([i["status"] for i in items], ["running", bulk_service.SKIPPED, "waiting"])

    def test_a_failed_document_is_linked_by_those_that_waited_for_it(self):
        job, calls, relinked, _ = self.run_job([1, 2, 3], failing={2})
        self.assertEqual(calls, [(1, {2, 3}), (3, set())])
        self.assertEqual(relinked, [1])
        self.assertEqual(job["status"], "partial")
        self.assertIn("Neo4j", job["items"][1]["error"])

    def test_uploaded_documents_are_extracted_in_order(self):
        job, calls, _, service = self.run_job([4, 5], mode="extract", completed=False)
        self.assertEqual(calls, [])
        self.assertEqual(
            [c.args[0].pk for c in service.return_value.extract_version.call_args_list], [40, 50]
        )
        self.assertEqual([i["run_id"] for i in job["items"]], [4, 5])

    def test_multi_document_extract_runs_stage_by_stage_across_batch(self):
        events = []
        job = self.job([4, 5], mode="extract")
        runs = {
            40: SimpleNamespace(
                pk=4, status="RUNNING", total_pages=1, structure={}, error_message=""
            ),
            50: SimpleNamespace(
                pk=5, status="RUNNING", total_pages=1, structure={}, error_message=""
            ),
        }

        def fake_ocr(version, *, ocr_only=False, **kw):
            self.assertTrue(ocr_only)
            events.append(("ocr", version.pk // 10))
            return runs[version.pk]

        def fake_finish(batch_runs, *, on_phase=None):
            for phase in ("clauses", "analysis", "dense", "graph"):
                for r in batch_runs:
                    if on_phase:
                        on_phase(r, phase)
                    events.append((phase, r.pk))
            for r in batch_runs:
                r.status = "COMPLETED"
            return {}

        with (
            patch(
                "ai.ai_extract.repositories.layout_repository.contracts_by_ids",
                return_value={4: contract(4), 5: contract(5)},
            ),
            patch(
                "ai.ai_extract.repositories.layout_repository.contract_exists", return_value=True
            ),
            patch("ai.ai_extract.services.layout_service.LayoutExtractionService") as service,
            patch(
                "ai.ai_extract.services.layout_service.finish_extraction_batch",
                side_effect=fake_finish,
            ),
        ):
            service.return_value.extract_version.side_effect = fake_ocr
            result = bulk_service.run_job("a" * 32)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["done"], 2)
        self.assertEqual(
            events,
            [
                ("ocr", 4),
                ("ocr", 5),
                ("clauses", 4),
                ("clauses", 5),
                ("analysis", 4),
                ("analysis", 5),
                ("dense", 4),
                ("dense", 5),
                ("graph", 4),
                ("graph", 5),
            ],
        )

    def test_start_checks_its_input_and_runs_one_job_at_a_time(self):
        user = SimpleNamespace(pk=1, is_superuser=True, role=None)
        with self.assertRaises(ValueError):
            bulk_service.start(user, [], "rerun")
        with self.assertRaises(ValueError):
            bulk_service.start(user, [1], "delete")
        running = self.job([1])
        running.update(status="running", pid=None, created_at=1)
        bulk_service.write_job(running)
        found = SimpleNamespace(pk=2, title="Hợp đồng 2", latest_version=SimpleNamespace(pk=20))
        with (
            patch("ai.ai_extract.repositories.layout_repository.contract_for", return_value=found),
            patch.object(bulk_service, "launch") as launch,
        ):
            queued = bulk_service.start(user, [2], "extract")
        # A second job waits for the one running instead of starting beside it.
        self.assertEqual(queued["status"], "waiting")
        launch.assert_not_called()
        self.assertTrue(bulk_service.waiting_contract(2))
        self.assertFalse(bulk_service.waiting_contract(3))
        # When the running job ends, the waiting one starts.
        running.update(status="complete")
        bulk_service.write_job(running)
        with patch.object(bulk_service, "launch", side_effect=lambda job: job) as launch:
            bulk_service.active_job()
        self.assertEqual(launch.call_args.args[0]["id"], queued["id"])

    def test_bulk_extract_rejects_multiple_non_legal_contracts(self):
        user = SimpleNamespace(pk=1, is_superuser=True)
        with patch(
            "ai.ai_extract.repositories.layout_repository.is_legal_contract",
            side_effect=lambda cid: cid == 1,
        ):
            with self.assertRaises(ValueError):
                bulk_service.start(user, [1, 2], "extract")
            with self.assertRaises(ValueError):
                bulk_service.start(user, [1, 2], "rerun")

    def test_cancel_job_marks_waiting_items_skipped_and_fails_job(self):
        job = self.job([1, 2])
        job["user_id"] = 1
        bulk_service.write_job(job)
        cancelled = bulk_service.cancel_job(SimpleNamespace(pk=1, is_superuser=False), job["id"])
        self.assertEqual(cancelled["status"], "failed")
        self.assertTrue(all(i["status"] == bulk_service.SKIPPED for i in cancelled["items"]))

    def test_job_ids_cannot_reach_other_files(self):
        with self.assertRaises(ValueError):
            bulk_service.job_path("../../settings")


class LegalDocumentAdminTests(SimpleTestCase):
    def test_the_admin_action_starts_a_rerun_of_the_selected_laws_in_order(self):
        from django.contrib import admin
        from ai.ai_extract.admin import LegalDocumentAdmin
        from ai.ai_extract.models import LegalDocument

        model_admin = LegalDocumentAdmin(LegalDocument, admin.site)
        queryset = SimpleNamespace(
            order_by=lambda *a: SimpleNamespace(values_list=lambda *a, **k: [7, 3])
        )
        messages = []
        with (
            patch.object(
                bulk_service, "start", return_value=dict(id="b" * 32, items=[{}, {}])
            ) as start,
            patch.object(
                model_admin,
                "message_user",
                side_effect=lambda request, text, level: messages.append(text),
            ),
        ):
            model_admin.bulk_rerun(SimpleNamespace(user="admin"), queryset)
        start.assert_called_once_with("admin", [7, 3], "rerun")
        self.assertIn("2 văn bản", messages[0])

    def test_admin_bulk_extract_only_applies_to_legal_documents(self):
        from django.contrib import admin
        from ai.ai_extract.admin import LegalDocumentAdmin
        from ai.ai_extract.models import LegalDocument
        from contract.contracts.admin import ContractAdmin
        from contract.contracts.models import Contract

        queryset = SimpleNamespace(
            order_by=lambda *a: SimpleNamespace(values_list=lambda *a, **k: [7, 3])
        )
        model_admin = LegalDocumentAdmin(LegalDocument, admin.site)
        messages = []
        with (
            patch.object(
                bulk_service, "start", return_value=dict(id="c" * 32, items=[{}, {}])
            ) as start,
            patch.object(
                model_admin,
                "message_user",
                side_effect=lambda request, text, level: messages.append(text),
            ),
        ):
            model_admin.bulk_extract(SimpleNamespace(user="admin"), queryset)
        start.assert_called_once_with("admin", [7, 3], "extract")
        self.assertIn("trích xuất lại 2 văn bản", messages[0])
        self.assertFalse(hasattr(ContractAdmin(Contract, admin.site), "reextract"))


class CancelExtractionTests(SimpleTestCase):
    setUp, job = BulkJobTests.setUp, BulkJobTests.job

    def test_cancel_drops_a_waiting_item_and_stops_a_running_job_on_its_host(self):
        user = SimpleNamespace(pk=1)
        with patch("contract.core.services.access_service.is_manager", return_value=True), patch(
            "ai.ai_extract.repositories.layout_repository.contract_for"
        ):
            waiting = self.job([5], mode="extract")
            waiting["status"] = "waiting"
            bulk_service.write_job(waiting)
            self.assertTrue(bulk_service.cancel_extraction(user, 5))
            self.assertEqual(bulk_service.read_job(waiting["id"])["status"], "failed")
            self.assertEqual(bulk_service.read_job(waiting["id"])["items"][0]["status"], bulk_service.SKIPPED)

            running = self.job([7], mode="extract")
            running.update(status="running", pid=4321, host=bulk_service.socket.gethostname())
            running["items"][0]["status"] = "running"
            bulk_service.write_job(running)
            self.assertTrue(bulk_service.cancel_extraction(user, 7))
            self.assertFalse(bulk_service.cancel_extraction(user, 99))

        with patch.object(bulk_service, "alive", return_value=True), patch.object(
            bulk_service.os, "killpg", create=True
        ) as kill, patch(
            "ai.ai_extract.repositories.layout_repository.fail_running_runs"
        ) as fail, patch.object(bulk_service, "runs_jobs", return_value=False):
            self.assertIsNone(bulk_service.active_job())
        kill.assert_called_once()
        fail.assert_called_once_with([7], "Đã hủy bởi người dùng")
        self.assertEqual(bulk_service.read_job(running["id"])["status"], "failed")
        self.assertFalse((Path(self.folder.name) / f"{running['id']}.cancel").exists())


class BatchCrossLinkTests(SimpleTestCase):
    def test_each_pair_of_a_staged_batch_is_linked_once_by_the_later_document(self):
        from ai.ai_extract.services import layout_service

        def ready(run, session, sync_graph):
            run.status = "COMPLETED"
            run.structure["graph_index"] = dict(status="ready")

        runs = [
            SimpleNamespace(pk=i, status="RUNNING", structure={}, version=SimpleNamespace(contract_id=i))
            for i in (1, 2, 3)
        ]
        linked = []
        service = "ai.ai_extract.services.layout_service."
        with (
            patch(service + "PageExtractionSession"),
            patch(service + "extract_clauses_stage"),
            patch(service + "analyze_document"),
            patch(service + "_index_dense_stage"),
            patch(service + "_finalize_graph_stage", side_effect=ready),
            patch(
                service + "link_other_documents",
                side_effect=lambda run, progress, deferred_contract_ids=(): linked.append(
                    (run.pk, deferred_contract_ids)
                ),
            ),
        ):
            layout_service.finish_extraction_batch(runs)
        self.assertEqual(linked, [(1, {2, 3}), (2, {3}), (3, set())])
