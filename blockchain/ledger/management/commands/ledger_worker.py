"""Worker chạy nền của container contract_ledger_worker: ghi hàng chờ lên Fabric."""

import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from blockchain.ledger.repositories import ledger_data_repository
from blockchain.ledger.services import ledger_book_service
from blockchain.ledger.services import ledger_service as ledger


class Command(BaseCommand):
    """Lệnh python manage.py ledger_worker."""

    help = "Process and reconcile the durable Fabric outbox; --once runs one batch."

    # Được gọi bởi: lệnh python manage.py ledger_worker
    def add_arguments(self, parser):
        """Khai báo tùy chọn --once: chạy một vòng rồi dừng."""
        parser.add_argument("--once", action="store_true")

    # Được gọi bởi: lệnh python manage.py ledger_worker
    def handle(self, *args, **options):
        """Lặp: ghi một yêu cầu lên Fabric, chép vào sổ, thu hồi khóa, cập nhật bước duyệt.

        Việc nào lỗi thì vòng sau làm lại; hết việc thì nghỉ 3 giây."""
        while True:
            close_old_connections()
            op = ledger.claim()
            if op:
                ledger.process(op)
            ledger_book_service.book_pending()
            ledger.revoke_pending()
            for pending in ledger_data_repository.pending_workflow_operations():
                try:
                    ledger.sync_workflow(pending)
                except Exception as exc:
                    ledger_data_repository.workflow_sync_failed(pending, str(exc))
            if options["once"]:
                break
            if not op:
                time.sleep(3)
