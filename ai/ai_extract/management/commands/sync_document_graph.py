"""Explicitly backfill a completed AI Extract run without changing contract versions."""

from django.core.management.base import BaseCommand, CommandError
from ai.ai_extract.repositories import layout_repository
from ai.ai_extract.services.document_graph_service import sync_graph


class Command(BaseCommand):
    """Lệnh đưa một lần trích xuất đã xong lên đồ thị Neo4j."""

    help = "Sync a completed AI Extract run into Neo4j; optionally extract source-backed knowledge."

    # Được gọi bởi: lệnh python manage.py sync_document_graph
    def add_arguments(self, parser):
        """Khai báo tham số: lần chạy cần đồng bộ và có phân tích lại quan hệ hay không."""
        parser.add_argument("--run-id", type=int, required=True)
        parser.add_argument(
            "--analyze-relations",
            action="store_true",
            help="Extract entities, local relations and whole-document GLiNER reference proposals.",
        )

    # Được gọi bởi: lệnh python manage.py sync_document_graph
    def handle(self, *args, **options):
        """Đưa lại đồ thị của một lần trích xuất vào Neo4j rồi dọn đồ thị cũ."""
        run = layout_repository.completed_run(options["run_id"])
        if not run or not run.structure or not run.structure.get("source_fingerprint"):
            raise CommandError("A completed model structure with a source fingerprint is required.")
        from ai.ai_extract.services.document_structure_service import source_fingerprint

        if (
            source_fingerprint(layout_repository.structure_records(run))
            != run.structure["source_fingerprint"]
        ):
            raise CommandError(
                "Sources changed; rebuild the structure before graph synchronization."
            )
        from ai.ai_extract.services.document_structure_service import attach_reading_streams

        run.structure = attach_reading_streams(run.structure)
        if options["analyze_relations"]:
            from ai.ai_extract.services.layout_service import enrich_entity_graph

            with layout_repository.workflow_slot() as available:
                if not available:
                    raise CommandError("Another document workflow is active.")
                enrich_entity_graph(run)
        else:
            run.structure["graph_index"] = sync_graph(run)
            layout_repository.save_run(run, ["structure"])
        result = run.structure["graph_index"]
        self.stdout.write(str(dict(graph=result)))
        if result["status"] != "ready":
            raise CommandError(
                "Graph sync did not complete; inspect configuration and service availability."
            )
        from ai.ai_extract.services.document_graph_service import cleanup_old_run_graphs

        cleanup_old_run_graphs(run)
