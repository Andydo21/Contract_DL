from django.core.management.base import BaseCommand, CommandError
from ai.ai_extract.services import layout_service


class Command(BaseCommand):
    """Lệnh tạo lại vector cho lần trích xuất mới nhất của từng phiên bản."""

    help = "Reindex dense text vectors for the latest completed extraction per version; preserve source files."

    # Được gọi bởi: lệnh python manage.py reindex_contract_versions
    def add_arguments(self, parser):
        """Khai báo tham số: mã phiên bản và cờ chỉ dựng lại vector."""
        parser.add_argument("--version-id", type=int)
        parser.add_argument(
            "--dense-only",
            action="store_true",
            help="Retry only text vectors; preserve OCR and graph.",
        )

    # Được gọi bởi: lệnh python manage.py reindex_contract_versions
    def handle(self, **options):
        """Dựng lại chỉ mục vector cho một hoặc mọi phiên bản."""
        if options["version_id"] is not None and options["version_id"] <= 0:
            raise CommandError("Version ID must be positive")
        try:
            for run in layout_service.rebuild_vector_indexes(
                options["version_id"], dense_only=options["dense_only"]
            ):
                self.stdout.write(
                    f"Version {run.version_id}: dense={run.dense_index_status} ({run.dense_points_count})"
                )
        except (ValueError, RuntimeError) as error:
            raise CommandError(str(error)) from error
