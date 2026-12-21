from django.core.management.base import BaseCommand, CommandError
from ai.ai_extract.services import bulk_service


class Command(BaseCommand):
    """Lệnh chạy một job xử lý nhiều tài liệu, do trang quản trị bật lên."""

    help = "Process one bulk job of the AI Extract dashboard: rerun or extract its documents in order (started by the dashboard)."

    # Được gọi bởi: lệnh python manage.py bulk_documents
    def add_arguments(self, parser):
        """Khai báo tham số: mã job cần chạy."""
        parser.add_argument("--job", required=True)

    # Được gọi bởi: lệnh python manage.py bulk_documents
    def handle(self, **options):
        """Chạy một job và in số tài liệu hoàn tất."""
        try:
            job = bulk_service.run_job(options["job"])
            # [TRÍCH XUẤT HỢP ĐỒNG 10] chạy job với đúng AI người dùng đã chọn
        except ValueError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(
            f"Bulk job {job['id']}: {job['status']}, "
            f"{sum(i['status'] == 'complete' for i in job['items'])}/{len(job['items'])} complete"
        )
