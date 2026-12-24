"""Đọc dữ liệu cho API và trang ký, chỉ trong phạm vi hợp đồng người dùng được xem."""

from ai.legal_ai.repositories.contract_repository import visible_contracts
from contract.contracts.models import (
    ContractLedgerOperation,
    ContractSigningCredential,
    ContractVersion,
)

# ========================================================================================
# PHIÊN BẢN HỢP ĐỒNG
# ========================================================================================


# Được gọi bởi: ledger_operations_service.operations, ledger_operations_service.verify,
#   ledger_operations_service.workflow_steps
def version_for(user, version_id):
    """Phiên bản hợp đồng mà người này được xem."""
    return ContractVersion.objects.select_related("contract").get(
        pk=version_id, contract__in=visible_contracts(user)
    )


# Được gọi bởi: ledger_operations_service.integrity, ledger_operations_service.workspace
def workspace_version(user, version_id):
    """Phiên bản để ký hoặc kiểm chứng, kèm nhãn đã ký hay đã ghi mã băm. Văn bản luật không ký."""
    versions = ContractVersion.objects.filter(
        contract__in=visible_contracts(user), contract__legal_document__isnull=True
    )
    if user.company_id:
        versions = versions.filter(contract__company_id=user.company_id)
    version = versions.select_related("contract__company").get(pk=version_id)
    confirmed = (
        ContractLedgerOperation.objects.filter(version=version, state="CONFIRMED")
        .order_by("-confirmed_at")
        # Chữ ký từ chối không làm phiên bản thành "đã ký".
        .exclude(manifest__contains='"decision":"REJECTED"')
    )
    # Có cả chữ ký và mã băm thì hiện chữ ký.
    info = confirmed.filter(kind="SIGN").first() or confirmed.first()
    if info is None:
        version.ledger_state, version.ledger_badge = "none", "Chưa ghi ledger"
    elif info.kind == "SIGN":
        version.ledger_state = "signed"
        version.ledger_badge = f"✓ Đã ký · Block #{info.block_number}"
    else:
        version.ledger_state = "anchored"
        version.ledger_badge = f"✓ Đã ghi hash · Block #{info.block_number}"
    return version


# ========================================================================================
# YÊU CẦU KÝ VÀ GHI LEDGER
# ========================================================================================


# Được gọi bởi: operation_list, operation_for
def operations_for(user):
    """Mọi yêu cầu ledger người này được xem."""
    rows = ContractLedgerOperation.objects.filter(version__contract__in=visible_contracts(user))
    if not user.is_superuser:
        rows = rows.filter(company_id=user.company_id)
    return rows.select_related("credential__approved_by", "actor", "version__contract")


# Được gọi bởi: ledger_operations_service.operations, ledger_operations_service.verify
def operation_list(user, version=None, accepted_only=False):
    """Tối đa 50 yêu cầu; có thể lọc theo phiên bản và chỉ lấy yêu cầu đã gửi."""
    rows = operations_for(user)
    if version is not None:
        rows = rows.filter(version=version)
    if accepted_only:
        rows = rows.filter(accepted_at__isnull=False)
    return list(rows[:50])


# Được gọi bởi: ledger_operations_service.operation_action
def operation_for(user, operation_id):
    """Một yêu cầu theo mã."""
    return operations_for(user).get(pk=operation_id)


# Được gọi bởi: ledger_operations_service.integrity
def first_evidence(version):
    """Mã băm ghi sớm nhất trên Fabric: bản ghi sau có thể được tạo khi file đã bị sửa."""
    return (
        ContractLedgerOperation.objects.filter(version=version, state="CONFIRMED")
        .order_by("confirmed_at")
        .first()
    )


# Được gọi bởi: ledger_operations_service.integrity
def evidence_pending(version):
    """Còn yêu cầu đang chờ ghi lên Fabric không."""
    return (
        ContractLedgerOperation.objects.filter(version=version, accepted_at__isnull=False)
        .exclude(state__in=["CONFIRMED", "REJECTED"])
        .exists()
    )


# Được gọi bởi: workflow_service.WorkflowService.push_to_workflow
def submission_signed(user, version):
    """Người này đã tự ký phiên bản (không phải ký bước duyệt) bằng khóa còn hiệu lực, và Fabric đã xác nhận chưa."""
    return (
        ContractLedgerOperation.objects.filter(
            version=version,
            actor=user,
            kind="SIGN",
            step_id=0,
            accepted_at__isnull=False,
            state="CONFIRMED",
            credential__status="ACTIVE",
        ).exists()
    )


# ========================================================================================
# KHÓA KÝ
# ========================================================================================


# Được gọi bởi: ledger_operations_service.credentials
def credentials_for(user, manager):
    """Khóa ký để hiển thị: quản lý thấy khóa của cả công ty, người khác chỉ thấy khóa của mình."""
    keys = ContractSigningCredential.objects.select_related("owner", "approved_by").order_by("-pk")
    if user.is_superuser:
        return list(keys)
    if manager and user.company_id:
        return list(keys.filter(company_id=user.company_id))
    return list(keys.filter(owner=user))
