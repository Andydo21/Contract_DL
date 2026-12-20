"""Durable Qwen search jobs; PostgreSQL skip-locked claims support workers."""

import logging
import time
from django.core.management.base import BaseCommand
from ai.legal_ai.services import search_job_service
from ai.legal_ai.services.contract_search_service import search_contract


from django.db import connection, close_old_connections

logger = logging.getLogger(__name__)


# Được gọi bởi: Command.handle
def process_one():
    """Lấy và chạy một câu hỏi đang chờ."""
    if not connection.in_atomic_block:
        close_old_connections()
    return search_job_service.process_next_job(search_contract)


class Command(BaseCommand):
    """Lệnh chạy liên tục để trả lời các câu hỏi trong hàng đợi."""

    help = "Process queued contract knowledge searches."

    # Được gọi bởi: lệnh python manage.py knowledge_worker
    def add_arguments(self, parser):
        """Khai báo tham số: chỉ chạy một lần."""
        parser.add_argument("--once", action="store_true")

    # Được gọi bởi: lệnh python manage.py knowledge_worker
    def handle(self, *args, **options):
        """Đóng các câu hỏi bị kẹt, rồi lặp lại việc lấy câu hỏi để xử lý."""
        # A crashed worker must not leave jobs polling forever. Avoid automatic
        # retries that could repeat expensive inference; the user can resubmit.
        search_job_service.recover_stale_jobs()
        while True:
            try:
                worked = process_one()
            except Exception:
                logger.exception("Knowledge worker could not process a job")
                worked = False
            finally:
                connection.close()
            if options["once"]:
                return
            if not worked:
                time.sleep(1.0)
