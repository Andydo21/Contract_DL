"""Đọc, ghi PostgreSQL cho luồng ký và hàng chờ ghi lên Fabric (ledger_service, ledger_worker)."""

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from contract.contracts.models import AuditLog, ContractLedgerOperation, ContractSigningCredential

MAX_ATTEMPTS = 12


# ========================================================================================
# DÙNG CHUNG: nhật ký, quyền, khóa của người ký
# ========================================================================================


# Được gọi bởi: ledger_service.audit
def create_audit_log_for_audit(user, action, payload):
    """Thêm một dòng nhật ký."""
    return AuditLog.objects.create(user=user, action=action, payload=payload)


# Được gọi bởi: ledger_service.allowed
def role_has_permission(role, permission_code):
    """Vai trò có quyền này không."""
    return role.permissions.filter(permission_code=permission_code).exists()


# Được gọi bởi: ledger_service.credential_for
def get_contract_signing_credential_for_credential_for(key_id, user):
    """Khóa đang dùng (ACTIVE) của chính người này, trong công ty hiện tại."""
    return ContractSigningCredential.objects.get(
        pk=key_id, owner=user, company_id=user.company_id, status="ACTIVE"
    )


# ========================================================================================
# BƯỚC 1: chuẩn bị nội dung cần ký
# ========================================================================================


# Được gọi bởi: ledger_service.snapshot
def order_by_files_for_snapshot(version):
    """Các file của phiên bản theo thứ tự cố định, để mã băm luôn giống nhau."""
    return version.files.order_by("id")


# Được gọi bởi: ledger_service.prepare
def get_record_for_prepare(version):
    """Khóa dòng phiên bản, để hai yêu cầu chuẩn bị cùng lúc không tạo trùng."""
    return type(version).objects.select_for_update().get(pk=version.pk)


# Được gọi bởi: ledger_service.prepare
def first_contract_ledger_operation_for_prepare(idem):
    """Yêu cầu đã tạo trước đó cho đúng nội dung này, nếu có."""
    return ContractLedgerOperation.objects.filter(idempotency_key=idem).first()


# Được gọi bởi: ledger_service.prepare
def save_existing_for_prepare(existing):
    """Lưu hạn ký mới cho yêu cầu cũ đã hết hạn."""
    return existing.save(update_fields=["manifest", "expires_at", "updated_at"])


# Được gọi bởi: ledger_service.prepare
def create_contract_ledger_operation_for_prepare(
    manifest, key, user, version, *, op_id, kind, step_id, idem, now, expires_at
):
    """Tạo yêu cầu ký hoặc ghi mã băm mới."""
    return ContractLedgerOperation.objects.create(
        id=op_id,
        company_id=user.company_id,
        version=version,
        actor=user,
        credential=key,
        kind=kind,
        step_id=step_id,
        idempotency_key=idem,
        manifest=manifest,
        expires_at=expires_at,
        next_attempt_at=now,
        workflow_synced=not bool(step_id),
    )


# ========================================================================================
# BƯỚC 2: nhận chữ ký
# ========================================================================================


# Được gọi bởi: ledger_service.accept
def get_contract_ledger_operation_for_accept(op_id, user):
    """Lấy và khóa yêu cầu của chính người này để nhận chữ ký."""
    return (
        ContractLedgerOperation.objects.select_for_update(of=("self",))
        .select_related("version__contract", "credential")
        .get(pk=op_id, actor=user, company_id=user.company_id)
    )


# Được gọi bởi: ledger_service.accept, ledger_service.claim
def save_op_for_accept(op):
    """Lưu yêu cầu sau khi nhận chữ ký, hoặc sau khi worker nhận việc."""
    return op.save()


# ========================================================================================
# BƯỚC 3: worker ghi lên Fabric
# ========================================================================================


# Được gọi bởi: ledger_service.claim
def next_claimable_operation(now):
    """Yêu cầu đến lượt xử lý: đã ký, chưa xong, đến giờ thử, chưa quá 12 lần, không ai đang giữ."""
    return (
        ContractLedgerOperation.objects.select_for_update(skip_locked=True)
        .filter(
            state__in=["PENDING", "SUBMITTED", "FAILED"],
            accepted_at__isnull=False,
            next_attempt_at__lte=now,
            attempts__lt=MAX_ATTEMPTS,
        )
        .filter(Q(lease_until__isnull=True) | Q(lease_until__lt=now))
        .order_by("next_attempt_at")
        .first()
    )


# Được gọi bởi: ledger_operations_service._retry, ledger_service.process
def get_contract_ledger_operation_for_process(op):
    """Đọc lại và khóa yêu cầu trước khi sửa trạng thái."""
    return ContractLedgerOperation.objects.select_for_update().get(pk=op.pk)


# Được gọi bởi: ledger_operations_service._retry, ledger_service.process
def save_current_for_process(current):
    """Lưu yêu cầu sau khi đổi trạng thái."""
    return current.save()


# Được gọi bởi: ledger_service.process
def update_contract_ledger_operation_for_process(exc, op):
    """Lỗi tạm thời: hẹn thử lại, mỗi lần chờ lâu gấp đôi, tối đa một giờ."""
    wait = timedelta(seconds=min(3600, 5 * 2**op.attempts))
    return ContractLedgerOperation.objects.filter(pk=op.pk, lease_token=op.lease_token).update(
        state="FAILED",
        last_error=str(exc)[:1000],
        lease_until=None,
        next_attempt_at=timezone.now() + wait,
    )


# Được gọi bởi: ledger_service.process
def reject_contract_ledger_operation_for_process(exc, op):
    """Bị từ chối: worker không tự thử lại; người dùng bấm thử lại sau khi sửa nguyên nhân."""
    return ContractLedgerOperation.objects.filter(pk=op.pk, lease_token=op.lease_token).update(
        state="REJECTED", last_error=str(exc)[:1000], lease_until=None
    )


# ========================================================================================
# BƯỚC 4: việc còn lại sau khi Fabric xác nhận
# ========================================================================================


# Được gọi bởi: ledger_worker.Command.handle
def pending_workflow_operations():
    """Yêu cầu đã ghi lên Fabric mà bước duyệt chưa được cập nhật."""
    return list(
        ContractLedgerOperation.objects.filter(state="CONFIRMED", workflow_synced=False)[:20]
    )


# Được gọi bởi: ledger_service.sync_workflow
def update_contract_ledger_operation_for_sync_workflow(op):
    """Đánh dấu bước duyệt đã được cập nhật."""
    return ContractLedgerOperation.objects.filter(pk=op.pk).update(
        workflow_synced=True, last_error=""
    )


# Được gọi bởi: ledger_worker.Command.handle
def workflow_sync_failed(operation, message):
    """Ghi lại lỗi cập nhật bước duyệt; vòng sau worker làm lại."""
    ContractLedgerOperation.objects.filter(pk=operation.pk).update(
        last_error="Workflow sync pending: " + message[:500]
    )


# Được gọi bởi: ledger_book_service.book_pending
def unbooked_operations(limit=20):
    """Yêu cầu đã ghi lên Fabric mà sổ của blockchain_service chưa có, cũ nhất trước."""
    return list(
        ContractLedgerOperation.objects.filter(state="CONFIRMED", booked_at__isnull=True)
        .select_related("version", "credential")
        .order_by("confirmed_at")[:limit]
    )


# Được gọi bởi: ledger_book_service.book_pending
def mark_booked(op, when):
    """Đánh dấu yêu cầu đã vào sổ."""
    ContractLedgerOperation.objects.filter(pk=op.pk).update(booked_at=when)


# Được gọi bởi: ledger_service.revoke_pending
def unrevoked_credentials(limit=20):
    """Khóa đã thu hồi trên web mà chưa ghi thu hồi lên Fabric."""
    return list(
        ContractSigningCredential.objects.filter(status="REVOKED", revocation_tx_id="").order_by(
            "revoked_at"
        )[:limit]
    )


# Được gọi bởi: ledger_service.revoke_pending
def mark_revoked_on_ledger(key, tx_id):
    """Lưu mã giao dịch thu hồi khóa trên Fabric."""
    ContractSigningCredential.objects.filter(pk=key.pk).update(revocation_tx_id=tx_id)
