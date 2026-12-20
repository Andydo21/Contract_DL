"""Summarize contract text waiting in the database, and finish runs that failed while the model was down."""

import logging
import os
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from ai.ai_extract.services import summary_service

logger = logging.getLogger("ai_extract")


class Command(BaseCommand):
    """Lệnh tóm tắt các hợp đồng đang chờ và chạy lại các lần lỗi vì mô hình không hoạt động."""

    help = "Summarize waiting text and retry runs that failed while the Kaggle model was offline. --watch keeps checking."

    # Được gọi bởi: lệnh python manage.py retry_summaries
    def add_arguments(self, parser):
        """Khai báo tham số: chạy liên tục, chu kỳ, thời gian chờ chữ ổn định và số lượt song song."""
        parser.add_argument(
            "--watch", action="store_true", help="Keep running and check every --interval seconds."
        )
        parser.add_argument("--interval", type=int, default=30)
        parser.add_argument(
            "--settle",
            type=int,
            default=int(os.environ.get("AI_SUMMARY_SETTLE_SECONDS", "60")),
            help="Seconds a text must stay unchanged before it is summarized; it arrives page by page.",
        )
        parser.add_argument(
            "--parallel", type=int, default=int(os.environ.get("AI_SUMMARY_AUTO_PARALLEL", "2"))
        )

    # Được gọi bởi: lệnh python manage.py retry_summaries
    def handle(self, *args, **options):
        """Tóm tắt các phiên bản còn thiếu hoặc bị lỗi; có --watch thì lặp mãi."""
        settle = summary_service.SettleTracker(options["settle"]) if options["watch"] else None
        while True:
            close_old_connections()
            try:
                done = summary_service.retry_failed_runs(
                    settle=settle, parallel=options["parallel"]
                )
            except Exception:
                if not options["watch"]:
                    raise
                # A database or network hiccup must not stop the worker; the next round tries again.
                logger.exception("[summarize] worker round failed")
                done = 0
            if done:
                self.stdout.write(f"Completed {done} summaries.")
            if not options["watch"]:
                return
            time.sleep(options["interval"])
