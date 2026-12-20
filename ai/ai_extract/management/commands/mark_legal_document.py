"""Mark stored documents as legal, or take the mark away; extract them again so articles are recognised."""

from django.core.management.base import BaseCommand, CommandError
from contract.core.repositories import command_repository
from ai.legal_ai.repositories import knowledge_repository


class Command(BaseCommand):
    """Lệnh đánh dấu tài liệu là văn bản pháp luật theo mã hợp đồng."""

    help = "Mark contracts by code as legal documents."

    # Được gọi bởi: lệnh python manage.py mark_legal_document
    def add_arguments(self, parser):
        """Khai báo tham số: các mã hợp đồng và cờ bỏ đánh dấu."""
        parser.add_argument("codes", nargs="+")
        parser.add_argument("--unmark", action="store_true")

    # Được gọi bởi: lệnh python manage.py mark_legal_document
    def handle(self, *args, **options):
        """Đánh dấu hoặc bỏ đánh dấu tài liệu là văn bản pháp luật."""
        contracts = command_repository.contracts_by_codes(options["codes"])
        missing = set(options["codes"]) - {contract.contract_code for contract in contracts}
        if missing:
            raise CommandError(f"Unknown contract codes: {', '.join(sorted(missing))}")
        for contract in contracts:
            if options["unmark"]:
                knowledge_repository.unmark_legal(contract)
            else:
                knowledge_repository.mark_legal(contract)
            self.stdout.write(
                f"{contract.contract_code}: {'unmarked' if options['unmark'] else 'marked'}"
            )
