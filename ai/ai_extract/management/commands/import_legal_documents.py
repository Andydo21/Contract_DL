"""Load public law through the normal upload and extraction path; a finished document is skipped."""

from datetime import datetime
import io
import json
import time
from xml.sax.saxutils import escape
from django.core.files import File
from django.core.management.base import BaseCommand
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate
from ai.ai_extract.services.layout_service import LayoutExtractionService
from contract.core.repositories import command_repository
from contract.contracts.services.contract_service import ContractService
from ai.legal_ai.repositories import contract_repository, knowledge_repository

LAW_COMPANY = dict(tax_code="SYSTEM-LEGAL", company_name="Kho pháp luật")
FONT = "LegalText"


# Được gọi bởi: register
def render_pdf(text, font_path):
    """Đổi văn bản thuần thành PDF, vì luồng trích xuất đọc PDF.

    The extraction path reads PDF files; the dataset holds plain text."""
    pdfmetrics.registerFont(TTFont(FONT, font_path))
    style = ParagraphStyle("legal", fontName=FONT, fontSize=11, leading=15, spaceAfter=6)
    buffer = io.BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4).build(
        [Paragraph(escape(line), style) for line in text.split("\n") if line.strip()]
    )
    buffer.seek(0)
    return buffer


# Được gọi bởi: register
def _date(value):
    """Đổi chuỗi ngày/tháng/năm thành ngày; sai định dạng thì trả None."""
    try:
        return datetime.strptime(value or "", "%d/%m/%Y").date()
    except ValueError:
        return None


# Được gọi bởi: Command.handle
def register(row, company, font_path):
    """Tạo hoặc cập nhật một văn bản luật trong kho từ một dòng dữ liệu."""
    code = f"LAW-{row['id']}"
    contract = command_repository.contract_by_code(code)
    if contract is None:
        contract = ContractService().create_and_analyze_contract(
            code=code,
            title=row["title"][:255],
            contract_type="LEGAL_DOCUMENT",
            start_date=None,
            end_date=None,
            contract_value=None,
            file_obj=File(render_pdf(row["text"], font_path), name=code + ".pdf"),
            company=company,
        )
    knowledge_repository.mark_legal(
        contract,
        public=True,
        source_id=row["id"],
        number=row["number"],
        title=row["title"],
        doc_type=row["type"],
        status=row["status"],
        authority=row.get("authority") or "",
        issued_on=_date(row.get("issued")),
        effective_on=_date(row.get("effective")),
        amended_by=row.get("amended_by") or [],
        text_source=row.get("text_source", ""),
    )
    return contract


class Command(BaseCommand):
    """Lệnh nạp văn bản pháp luật từ tệp JSON Lines rồi trích xuất từng văn bản."""

    help = "Register legal documents from a JSON Lines file and run the normal extraction on each."

    # Được gọi bởi: lệnh python manage.py import_legal_documents
    def add_arguments(self, parser):
        """Khai báo tham số: tệp dữ liệu, phông chữ và các số hiệu cần lấy."""
        parser.add_argument("path")
        parser.add_argument(
            "--font", required=True, help="A TrueType font with Vietnamese letters."
        )
        parser.add_argument(
            "--numbers", help="Comma separated document numbers; translations are left out."
        )

    # Được gọi bởi: lệnh python manage.py import_legal_documents
    def handle(self, *args, **options):
        """Nạp từng văn bản luật từ tệp, trích xuất và in kết quả."""
        wanted = (
            {number.strip() for number in options["numbers"].split(",")}
            if options["numbers"]
            else None
        )
        with open(options["path"], encoding="utf-8") as source:
            rows = [
                row
                for row in map(json.loads, source)
                if wanted is None or (row["number"] in wanted and row["type"] != "Bản dịch văn bản")
            ]
        company = command_repository.company_by_tax_code(LAW_COMPANY["tax_code"], LAW_COMPANY)
        for index, row in enumerate(rows, 1):
            contract = register(row, company, options["font"])
            version = contract.latest_version
            if contract_repository.completed_extraction_run(version):
                self.stdout.write(f"{index}/{len(rows)} {row['number']}: already extracted")
                continue
            started = time.time()
            run = LayoutExtractionService().extract_version(version)
            tree = run.structure or {}
            self.stdout.write(
                f"{index}/{len(rows)} {row['number']}: {run.status} {round(time.time() - started)}s pages={run.total_pages} "
                f"clauses={len(tree.get('contract_clauses', {}).get('clauses', []))} graph={tree.get('graph_index', {}).get('status')} dense={run.dense_index_status}"
            )
