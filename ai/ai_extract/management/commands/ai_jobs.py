"""The AI service's job loop: start queued extraction / rerun / risk jobs one at a time (see bulk_service)."""

from django.core.management.base import BaseCommand

from ai.ai_extract.services import bulk_service


class Command(BaseCommand):
    """Lệnh chạy lần lượt các job AI đang chờ."""

    help = "Run queued AI jobs (extraction, graph rerun, risk analysis) one at a time."

    # Được gọi bởi: lệnh python manage.py ai_jobs
    def add_arguments(self, parser):
        """Khai báo tham số của lệnh: chu kỳ kiểm tra và chạy một lần."""
        parser.add_argument("--poll", type=float, default=3.0)
        parser.add_argument("--once", action="store_true")

    # Được gọi bởi: lệnh python manage.py ai_jobs
    def handle(self, *args, **options):
        """Chạy vòng lặp lấy job trong hàng đợi."""
        bulk_service.run_queue(poll_seconds=options["poll"], once=options["once"])
        # [TRÍCH XUẤT HỢP ĐỒNG 06] vòng lặp tìm job, 3 giây một lần
