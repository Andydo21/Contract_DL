"""Gửi dữ liệu từ web sang sổ của blockchain_service.

Web tự ghi lên Fabric (ledger_service). Những gì Fabric đã xác nhận được chép sang các bảng của
blockchain_service: mã băm, giao dịch, nhật ký, chứng thư, chữ ký. Chứng thư của người dùng cũng do
service đó cấp khi đăng ký tài khoản.
"""

import json
import logging

import requests
from django.conf import settings
from django.utils import timezone

from blockchain.ledger.repositories import ledger_data_repository

logger = logging.getLogger(__name__)


# Được gọi bởi: post, book_pending, record_verification, record_credential,
#   account_registration_service.register_account, identity_service.register_user,
#   administration_service.admin_retry_user
class LedgerBookError(RuntimeError):
    """Không gửi được sang blockchain_service, hoặc service trả lỗi."""


# Được gọi bởi: book_pending, record_verification, register_user, record_credential
def post(path, payload, timeout=20):
    """Gửi một yêu cầu sang blockchain_service kèm token nội bộ; lỗi thì báo LedgerBookError."""
    token = getattr(settings, "LEDGER_BOOK_TOKEN", "")
    if not token:
        raise LedgerBookError("LEDGER_BOOK_TOKEN is not set")
    try:
        response = requests.post(
            settings.BLOCKCHAIN_SERVICE_URL.rstrip("/") + path,
            data=json.dumps(payload, default=str),
            headers={"Content-Type": "application/json", "X-Ledger-Book-Token": token},
            timeout=timeout,
        )
    except requests.RequestException as error:
        raise LedgerBookError(f"Blockchain service unreachable: {type(error).__name__}") from error
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code != 200 or body.get("status") != "success":
        raise LedgerBookError(
            body.get("error") or f"Blockchain service HTTP {response.status_code}"
        )
    return body


# ========================================================================================
# GHI VÀO SỔ
# ========================================================================================


# Được gọi bởi: book_pending
def operation_payload(op):
    """Thông tin của một yêu cầu đã ghi lên Fabric, để gửi sang sổ."""
    manifest = json.loads(op.manifest)
    return {
        "operation_id": str(op.pk),
        "kind": op.kind,
        "version_id": op.version_id,
        "contract_id": manifest["contract_id"],
        "company_id": op.company_id,
        "actor_id": op.actor_id,
        "step_id": op.step_id,
        "document_hash": manifest["document_hash"],
        "tx_id": op.tx_id,
        "block_number": op.block_number,
        "block_hash": op.block_hash,
        "confirmed_at": op.confirmed_at.isoformat() if op.confirmed_at else None,
        "signature": op.signature_base64 if op.kind == "SIGN" else "",
        "public_key_pem": op.credential.public_key_pem if op.credential_id else "",
    }


# Được gọi bởi: ledger_worker.Command.handle
def book_pending(limit=20):
    """Chép các yêu cầu Fabric đã xác nhận vào sổ; gửi lỗi thì dừng, vòng sau làm tiếp."""
    filed = 0
    for op in ledger_data_repository.unbooked_operations(limit):
        try:
            post("/book/operations/", operation_payload(op))
        except LedgerBookError as error:
            logger.warning("Ledger book: operation %s not filed yet: %s", op.pk, error)
            break
        ledger_data_repository.mark_booked(op, timezone.now())
        filed += 1
    return filed


# Được gọi bởi: ledger_operations_service.verify
def record_verification(user, version, results, uploaded_hash):
    """Ghi lại một lần kiểm chứng; sổ không nhận cũng không ảnh hưởng kết quả kiểm chứng."""
    checks = [
        {
            "kind": r["kind"],
            "ledger": r.get("ledger_verified"),
            "file": r.get("file_integrity"),
            "upload": r.get("uploaded_file_matches"),
        }
        for r in results
    ]
    ok = bool(checks) and all(
        c["ledger"] and c["file"] is not False and c["upload"] is not False for c in checks
    )
    payload = {
        "version_id": version.pk,
        "user_id": user.pk,
        "company_id": user.company_id,
        "result": ok,
        "uploaded_hash": uploaded_hash,
        "checks": checks,
        "reason": "" if ok else "Fabric, file or upload check did not match",
    }
    try:
        post("/book/verifications/", payload)
    except LedgerBookError as error:
        logger.warning("Ledger book: verification of version %s not filed: %s", version.pk, error)


# ========================================================================================
# CHỨNG THƯ CỦA NGƯỜI DÙNG
# ========================================================================================


# Được gọi bởi: account_registration_service.register_account, identity_service.register_user,
#   administration_service.admin_retry_user
def register_user(user, company, role):
    """Xin cấp chứng thư cho tài khoản mới; service không cấp được thì báo lỗi."""
    return post(
        "/book/users/",
        {
            "user_id": user.pk,
            "username": user.username,
            "company_id": company.pk,
            "role": role.role_name,
        },
    )


# Được gọi bởi: ledger_operations_service.credential_action, ledger_operations_service.credentials
def record_credential(key):
    """Báo khóa vừa được duyệt hoặc thu hồi, để chứng thư đổi theo; gửi lỗi thì chỉ ghi log."""
    payload = {"user_id": key.owner_id, "status": key.status, "public_key_pem": key.public_key_pem}
    try:
        post("/book/credentials/", payload)
    except LedgerBookError as error:
        logger.warning("Ledger book: credential %s not filed: %s", key.pk, error)
