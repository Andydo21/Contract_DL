"""Database access for search receipts and audit records."""

from datetime import timedelta
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.db.models import Q
from ai.ai_extract.models import LegalDocument
from contract.contracts.models import KnowledgeSearchLog


# ========================================================================================
# LƯỢT HỎI: tạo, lưu, lấy lượt chờ
# ========================================================================================


# Được gọi bởi: search_job_service.reserve_search
def lock_user(user):
    """Khoá dòng của người dùng để các yêu cầu cùng lúc tính chung một giới hạn."""
    return get_user_model().objects.select_for_update().get(pk=user.pk)


STALE_SEARCH_AFTER = timedelta(minutes=30)


# Được gọi bởi: search_job_service.reserve_search
def search_quota(user):
    """Đếm số câu hỏi trong một phút qua và số câu đang chạy của người dùng."""
    recent = KnowledgeSearchLog.objects.filter(
        user=user, created_at__gte=timezone.now() - timedelta(minutes=1)
    )
    # A search whose process was killed (a container restart) stays RUNNING forever; three of them blocked
    # every later question of that user. No search runs this long: one Qwen call is capped at 10 minutes.
    pending = KnowledgeSearchLog.objects.filter(
        user=user,
        generated=True,
        status__in=["QUEUED", "RUNNING", "FINALIZING"],
        created_at__gte=timezone.now() - STALE_SEARCH_AFTER,
    ).count()
    return recent.count(), recent.filter(generated=True).count(), pending


# Được gọi bởi: pilot_mainflow.retrieve, search_job_service.reserve_search
def create_search(user, query, version, generated, scope):
    """Tạo một dòng nhật ký cho câu hỏi."""
    return KnowledgeSearchLog.objects.create(
        user=user, version=version, query=query, generated=generated, scope=scope
    )


# Được gọi bởi: contract_search_service.search_contract, knowledge_search_service.search_knowledge,
#   search_job_service._process_job, search_job_service.enqueue_comparison,
#   search_job_service.enqueue_search, search_job_service.finish_search,
#   search_job_service.process_next_job, search_job_service.update_progress
def save_search(log, *fields):
    """Lưu các trường đã đổi của một câu hỏi."""
    log.save(update_fields=list(fields))


# Được gọi bởi: search_job_service.read_job
def get_visible_search(user, search_id, completed_own=False):
    """Lấy một câu hỏi nếu người dùng được xem."""
    from .contract_repository import visible_contracts

    company_scope = Q(user=user, scope="company", version__isnull=True) & (
        Q(result__coverage__company_id=user.company_id)
        | Q(result__request__company_id=user.company_id)
    )
    company_scope |= Q(user=user, scope="expert", result__request__company_id=user.company_id)
    if not user.company_id:
        company_scope = Q(pk__in=[])
    knowledge_scope = Q(
        user=user,
        scope="knowledge",
        version__isnull=True,
        result__access__company_id=user.company_id,
        result__access__is_superuser=user.is_superuser,
    )
    records = KnowledgeSearchLog.objects.filter(
        Q(version__contract__in=visible_contracts(user)) | company_scope | knowledge_scope
    )
    if completed_own:
        records = records.filter(user=user, status="COMPLETED")
    return records.get(pk=search_id)


# Được gọi bởi: search_job_service.process_next_job
def next_queued_search():
    """Lấy câu hỏi đang chờ lâu nhất và khoá lại để không bị xử lý hai lần."""
    from django.db import connection

    jobs = KnowledgeSearchLog.objects.filter(status="QUEUED").order_by("created_at")
    jobs = (
        jobs.select_for_update(skip_locked=True)
        if connection.features.has_select_for_update_skip_locked
        else jobs.select_for_update()
    )
    return jobs.first()


# Được gọi bởi: search_job_service.recover_stale_jobs
def fail_stale_searches():
    """Đánh dấu lỗi các câu hỏi chạy quá hai giờ."""
    return KnowledgeSearchLog.objects.filter(
        status__in=["RUNNING", "FINALIZING"],
        generated=True,
        created_at__lt=timezone.now() - timedelta(hours=2),
    ).update(status="FAILED")


# ========================================================================================
# ĐỌC thông tin văn bản luật
# ========================================================================================


# Được gọi bởi: legal_fields
def legal_note(document):
    """Viết ghi chú về hiệu lực của một văn bản luật."""
    if document.status == LegalDocument.UPLOADED:
        return "Tài liệu do người dùng tải lên; hiệu lực chưa được xác minh."
    notes = []
    if document.doc_type == LegalDocument.TRANSLATION:
        notes.append("Đây là bản dịch tham khảo, không thay thế văn bản gốc tiếng Việt.")
    if document.status != LegalDocument.FULLY_IN_FORCE:
        notes.append(
            f"Tình trạng: {document.status}. Các điều của văn bản này có thể không còn áp dụng nguyên văn."
        )
    if document.amended_by:
        notes.append("Đã được sửa đổi hoặc bổ sung bởi: " + ", ".join(document.amended_by) + ".")
    return " ".join(notes)


# Được gọi bởi: clause_risk_service.reference_reader, knowledge_search_service.search_knowledge
def legal_fields(versions):
    """Thông tin pháp lý của từng văn bản, tra theo mã phiên bản.

    What each legal source must state about its document, by version id."""
    rows = LegalDocument.objects.filter(contract__versions__in=versions).values_list(
        "contract__versions__pk", "pk"
    )
    documents = LegalDocument.objects.in_bulk({pk for _, pk in rows})
    return {
        version: dict(
            evidence_kind="legal_provision",
            legal_number=documents[pk].number,
            legal_type=documents[pk].doc_type,
            legal_status=documents[pk].status,
            legal_note=legal_note(documents[pk]),
        )
        for version, pk in rows
    }


# Được gọi bởi: search_job_service.enqueue_comparison,
#   workflow_service.WorkflowService.push_to_workflow,
#   contract_operations_service._anchor_after_upload, contract_operations_service._law_of_admin,
#   contract_service.ContractService.get_contract_details, legal_mark_service.contract_legal
def legal_document_for(contract):
    """Lấy thông tin văn bản luật của một tài liệu; là hợp đồng thì trả về None."""
    return LegalDocument.objects.filter(contract=contract).first()


# Được gọi bởi: administration_service.admin_delete_legal,
#   administration_service.admin_switch_legal, administration_service.admin_update_legal
def legal_document_by_id(document_id):
    """Lấy một văn bản luật theo mã."""
    return LegalDocument.objects.select_related("contract").filter(pk=document_id).first()


# Được gọi bởi: administration_service.admin_legal_documents
def legal_documents_for_admin(user):
    """Các văn bản luật mà quản trị viên được quản lý.

    The legal texts an administrator sees: all of them for the system administrator, otherwise the public ones and
    the company's own."""
    rows = LegalDocument.objects.select_related("contract").order_by("pk")
    if user.is_superuser:
        return list(rows)
    return list(
        rows.filter(Q(public=True) | Q(contract__company_id=user.company_id))
        if user.company_id
        else rows.filter(public=True)
    )


# Được gọi bởi: admin.LegalDocumentAdmin.applied, administration_service._legal_row
def legal_applied(document):
    """Kiểm tra tìm kiếm và phân tích rủi ro có đang dùng văn bản luật này không.

    Whether search and risk analysis read this text now (the same rule as contract_repository.legal_contracts)."""
    from datetime import date

    if document.status in (*LegalDocument.IN_FORCE, LegalDocument.UPLOADED):
        return True
    return (
        document.status == LegalDocument.NOT_YET_IN_FORCE
        and bool(document.effective_on)
        and document.effective_on <= date.today()
    )


# ========================================================================================
# SỬA thông tin văn bản luật: đánh dấu, bật, tắt
# ========================================================================================


# Được gọi bởi: import_legal_documents.register, mark_legal_document.Command.handle,
#   administration_service.admin_create_legal, contract_operations_service.create_contract,
#   legal_mark_service.contract_legal
def mark_legal(contract, **fields):
    """Đánh dấu một tài liệu là văn bản pháp luật.

    The row is the mark. Without published details the document counts as an unverified upload."""
    document, _ = LegalDocument.objects.update_or_create(
        contract=contract,
        defaults=dict(
            dict(
                source_id=f"contract:{contract.pk}",
                number=contract.contract_code,
                title=contract.title,
                doc_type=LegalDocument.UPLOADED_TYPE,
                status=LegalDocument.UPLOADED,
            ),
            **fields,
        ),
    )
    return document


# Được gọi bởi: switch_legal, administration_service.admin_update_legal,
#   legal_mark_service.contract_legal
def update_legal(document, **fields):
    """Sửa thông tin của một văn bản luật.

    The details a user set on a marked document; the other fields (source, kind) stay as they were."""
    for name, value in fields.items():
        setattr(document, name, value)
    document.save(update_fields=list(fields))
    return document


# Được gọi bởi: admin.LegalDocumentAdmin.set_status, administration_service.admin_switch_legal
def switch_legal(document, on):
    """Tắt hoặc bật lại một văn bản luật; trả về có thay đổi hay không.

    Turn a legal text off (kept in store, never read as law) or on again (back to the status it had before).
    Answers whether anything changed: a text already off, or one that was not turned off, is left as it is."""
    off_now = document.status == LegalDocument.REPEALED
    if on != off_now:
        return False
    if on:
        update_legal(
            document,
            status=document.status_before_off or LegalDocument.FULLY_IN_FORCE,
            status_before_off="",
        )
    else:
        update_legal(document, status=LegalDocument.REPEALED, status_before_off=document.status)
    return True


# Được gọi bởi: mark_legal_document.Command.handle, legal_mark_service.contract_legal
def unmark_legal(contract):
    """Bỏ đánh dấu văn bản luật, tài liệu trở lại là hợp đồng."""
    LegalDocument.objects.filter(contract=contract).delete()
