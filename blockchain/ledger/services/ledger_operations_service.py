"""Việc của từng API ledger: đăng ký khóa, ký, thử lại và kiểm chứng (ledger_views gọi vào đây)."""

import hashlib
import json

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import transaction
from django.utils import timezone

from blockchain.ledger.repositories import (
    ledger_api_repository,
    ledger_data_repository,
    ledger_operations_repository,
    ledger_workflow_repository,
)
from blockchain.ledger.repositories.ledger_api_repository import version_for
from blockchain.ledger.services import ledger_book_service
from blockchain.ledger.services import ledger_service as ledger
from contract.core.services.access_service import is_admin
from contract.core.services.results import ServiceResult

# ========================================================================================
# TRANG KÝ
# ========================================================================================


# Được gọi bởi: ledger_views.workspace
def workspace(user, query):
    """Dữ liệu cho trang ký: phiên bản và bước duyệt đang chọn, người dùng được làm gì.

    push: ký xong thì trình duyệt luôn; reject: ký để từ chối bước duyệt (chỉ quản lý)."""
    version_id, step_id = query.get("version_id", ""), query.get("step_id", "")
    selected = None
    if version_id.isdigit():
        selected = ledger_api_repository.workspace_version(user, version_id)
    is_manager = ledger.manager(user)
    return ServiceResult(
        {
            "selected": selected,
            "step_id": int(step_id) if step_id.isdigit() else 0,
            "push": query.get("push") == "1" and is_manager,
            "reject": query.get("reject") == "1" and is_manager,
            "can_sign": ledger.allowed(user, "ledger.sign"),
        },
        template="ledger/ledger.html",
    )


# ========================================================================================
# KHÓA KÝ: đăng ký, duyệt, thu hồi
# ========================================================================================


# Được gọi bởi: credentials
def approved_by_rule(user, key, data):
    """Khóa mới có được dùng ngay mà không cần quản lý duyệt không.

    Được, nếu là khóa đầu tiên và người dùng nhập lại đúng mật khẩu, hoặc khóa đang dùng đã ký xác
    nhận cho khóa mới. Còn lại (mất khóa cũ, khóa cũ bị thu hồi) thì chờ quản lý duyệt."""
    others = ledger_operations_repository.other_credentials(key)
    if not others:
        password = data.get("password")
        if password and not user.check_password(password):
            raise ValueError("Sai mật khẩu đăng nhập.")
        return bool(password)
    signature = data.get("old_signature")
    if not signature:
        return False
    confirmation = "contract-key-rotation-v1:" + key.fingerprint
    if not any(
        old.status == "ACTIVE"
        and old.company_id == user.company_id
        and ledger.verify_signature(old.public_key_pem, signature, confirmation)
        for old in others
    ):
        raise ValueError("Chữ ký xác nhận không thuộc khóa đang dùng của bạn.")
    return True


# Được gọi bởi: credentials, credential_action
def replace_old_keys(user, key):
    """Mỗi người chỉ dùng một khóa: khóa mới được duyệt thì thu hồi các khóa cũ.

    Dòng dữ liệu của khóa cũ vẫn giữ để kiểm chứng các chữ ký đã có. Trả về các khóa đang dùng vừa
    bị thay."""
    old_keys = [
        old
        for old in ledger_operations_repository.other_credentials(key)
        if old.status != "REVOKED"
    ]
    in_use = [old for old in old_keys if old.status == "ACTIVE"]
    # Fabric sẽ từ chối chữ ký đang chờ nếu khóa của nó bị thu hồi trước.
    if ledger_operations_repository.has_unwritten_signatures(in_use):
        raise ValueError(
            "Khóa cũ còn chữ ký đang chờ ghi lên ledger. "
            "Hãy thử lại khi ghi xong, hoặc thu hồi khóa cũ trước."
        )
    for old in old_keys:
        old.status, old.revoked_at = "REVOKED", timezone.now()
        ledger_operations_repository.save_record_for_credential_action(old)
        ledger.audit(user, "SIGNING_KEY_REPLACED", str(old.pk))
    return in_use


# Được gọi bởi: ledger_views.credentials, account_registration_service.register_signing_key
def credentials(user, method, data):
    """GET: danh sách khóa ký. POST: đăng ký khóa công khai mới của người dùng."""
    if method == "GET":
        is_manager = ledger.manager(user)
        keys = ledger_api_repository.credentials_for(user, is_manager)
        return ServiceResult({"keys": [_credential_row(user, key, is_manager) for key in keys]})
    if not user.company_id or not ledger.allowed(user, "ledger.sign"):
        raise PermissionDenied("Cần quyền ký và công ty để đăng ký public key.")
    _, normalized, fingerprint = ledger.public_key(data["public_key_pem"])
    with transaction.atomic():
        ledger_operations_repository.lock_owner(user)
        key, created = (
            ledger_operations_repository.get_or_create_contract_signing_credential_for_credentials(
                fingerprint, normalized, user
            )
        )
        if key.owner_id != user.pk or key.company_id != user.company_id:
            raise PermissionDenied("Public key đã thuộc tài khoản khác.")
        if created:
            ledger.audit(user, "SIGNING_KEY_REGISTERED", str(key.pk))
        approved = key.status == "PENDING" and approved_by_rule(user, key, data)
        if approved:
            key.status = "ACTIVE"
            key.approved_by = ledger_operations_repository.system_approver()
            key.approved_at = timezone.now()
            ledger_operations_repository.save_record_for_credential_action(key)
            ledger.audit(user, "SIGNING_KEY_AUTO_APPROVED", str(key.pk))
            replaced = replace_old_keys(user, key)
    if approved:
        # Thu hồi chứng thư cũ trước, rồi mới cấp cho khóa mới.
        for changed in [*replaced, key]:
            ledger_book_service.record_credential(changed)
    return ServiceResult(
        {"id": key.pk, "status": key.status, "fingerprint": key.fingerprint},
        status=201 if created else 200,
    )


# Được gọi bởi: credentials
def _credential_row(user, key, is_manager):
    """Một khóa trong danh sách khóa trả về cho giao diện."""
    approver = key.approved_by if key.approved_by_id else None
    return {
        "id": key.pk,
        "owner": key.owner.username,
        "owner_id": key.owner_id,
        "fingerprint": key.fingerprint,
        "status": key.status,
        "public_key_pem": key.public_key_pem,
        "approved_by": key.approved_by_id,
        "approved_by_name": (approver.first_name or approver.username) if approver else None,
        "revoked_on_ledger": bool(key.revocation_tx_id),
        "can_revoke": key.status != "REVOKED" and (key.owner_id == user.pk or is_admin(user)),
        "can_approve": is_manager and key.owner_id != user.pk and key.status == "PENDING",
    }


# Được gọi bởi: ledger_views.credential_action, administration_service.admin_retry_user
def credential_action(key_id, user, data):
    """Quản lý duyệt khóa đang chờ, hoặc chủ khóa hay quản trị viên thu hồi khóa."""
    with transaction.atomic():
        key = ledger_operations_repository.get_contract_signing_credential_for_credential_action(
            key_id
        )
        if not user.is_superuser and key.company_id != user.company_id:
            raise ObjectDoesNotExist()
        action, was_in_use, replaced = data["action"], key.status == "ACTIVE", []
        if action == "approve":
            if not ledger.manager(user) or key.owner_id == user.pk:
                raise PermissionDenied("Người quản lý khác phải duyệt khóa.")
            if key.status != "PENDING":
                raise ValueError("Chỉ duyệt khóa đang chờ.")
            ledger_operations_repository.lock_owner(key.owner)
            key.status, key.approved_by, key.approved_at = "ACTIVE", user, timezone.now()
            replaced = replace_old_keys(user, key)
        elif action == "revoke":
            if key.owner_id != user.pk and not is_admin(user):
                raise PermissionDenied("Chỉ chủ khóa hoặc quản trị viên được thu hồi khóa.")
            key.status, key.revoked_at = "REVOKED", timezone.now()
        else:
            raise ValueError("Action không hợp lệ.")
        ledger_operations_repository.save_record_for_credential_action(key)
        ledger.audit(user, "SIGNING_KEY_" + action.upper(), str(key.pk))
    # Gọi sau transaction để blockchain_service có chậm cũng không giữ khóa dòng dữ liệu.
    # Khóa chưa từng được dùng thì không có chứng thư để thu hồi.
    if action == "approve" or was_in_use:
        for changed in [*replaced, key]:
            ledger_book_service.record_credential(changed)
    # Việc thu hồi còn được worker ghi lên Fabric (ledger_service.revoke_pending).
    return ServiceResult({"id": key.pk, "status": key.status})


# ========================================================================================
# KÝ VÀ GHI LÊN LEDGER
# ========================================================================================


# Được gọi bởi: operations, operation_action
def serialize(op):
    """Một yêu cầu ledger dưới dạng JSON cho giao diện."""
    return {
        "id": str(op.pk),
        "kind": op.kind,
        "state": op.state,
        "version_id": op.version_id,
        "actor": op.actor.username,
        "manifest": op.manifest,
        "signature": op.signature_base64,
        "credential_id": op.credential_id,
        "attempts": op.attempts,
        "last_error": op.last_error,
        "tx_id": op.tx_id,
        "block_number": op.block_number,
        "block_hash": op.block_hash,
        "accepted": bool(op.accepted_at),
        "workflow_synced": op.workflow_synced,
        "created_at": op.created_at.isoformat(),
    }


# Được gọi bởi: ledger_views.workflow_steps
def workflow_steps(user, query):
    """Các bước duyệt của phiên bản mà người này có thể ký lúc này."""
    version = version_for(user, query["version_id"])
    is_manager = ledger.manager(user)
    steps = [
        {"id": step_id, "name": name, "status": status}
        for step_id, name, status, role_id in ledger_workflow_repository.signature_steps(version)
        if is_manager or not role_id or role_id == user.role_id
    ]
    return ServiceResult({"steps": steps})


# Được gọi bởi: ledger_views.operations
def operations(user, method, data, query):
    """GET: danh sách yêu cầu. POST: chuẩn bị yêu cầu ký (SIGN) hoặc chỉ ghi mã băm (ANCHOR).

    ANCHOR không cần chữ ký nên vào hàng chờ ngay; SIGN phải chờ gửi chữ ký (operation_action)."""
    if method == "GET":
        version = version_for(user, query["version_id"]) if query.get("version_id") else None
        rows = ledger_api_repository.operation_list(user, version)
        return ServiceResult({"operations": [serialize(op) for op in rows]})
    version = version_for(user, data["version_id"])
    kind = data.get("kind", "SIGN")
    if kind not in {"SIGN", "ANCHOR"}:
        raise ValueError("Kind không hợp lệ.")
    step_id = int(data.get("step_id") or 0)
    if step_id < 0:
        raise ValueError("Step ID không hợp lệ.")
    if kind == "ANCHOR" and step_id:
        raise ValueError("Bước workflow cần chữ ký, không chỉ anchor.")
    decision = data.get("decision", "APPROVED")
    if decision not in {"APPROVED", "REJECTED"} or (kind == "ANCHOR" and decision == "REJECTED"):
        raise ValueError("Quyết định không hợp lệ.")
    rejection = None
    if decision == "REJECTED":
        rejection = str(data.get("comment") or "").strip()[:1000]
    op = ledger.prepare(user, version, kind, data.get("credential_id"), step_id, rejection)
    if kind == "ANCHOR":
        op = ledger.accept(user, op.pk)
    return ServiceResult(serialize(op), status=200 if op.accepted_at else 201)


# Được gọi bởi: ledger_views.operation_action
def operation_action(operation_id, user, data):
    """Nhận chữ ký cho yêu cầu đã chuẩn bị, hoặc thử lại yêu cầu đã thất bại."""
    op = ledger_api_repository.operation_for(user, operation_id)
    if data.get("action") == "retry":
        return ServiceResult(serialize(_retry(user, op)))
    if op.actor_id != user.pk:
        raise PermissionDenied("Chỉ người chuẩn bị yêu cầu được ký.")
    return ServiceResult(serialize(ledger.accept(user, op.pk, data.get("signature", ""))))


# Được gọi bởi: operation_action
def _retry(user, op):
    """Đưa yêu cầu thất bại hoặc bị từ chối về lại hàng chờ, đếm lại số lần thử từ đầu."""
    if op.actor_id != user.pk and not ledger.manager(user):
        raise PermissionDenied("Không có quyền retry.")
    if op.state not in ("FAILED", "REJECTED") or not op.accepted_at:
        raise ValueError("Chỉ retry yêu cầu đã gửi và thất bại.")
    with transaction.atomic():
        op = ledger_data_repository.get_contract_ledger_operation_for_process(op)
        now = timezone.now()
        if op.state not in ("FAILED", "REJECTED") or (op.lease_until and op.lease_until > now):
            raise ValueError("Yêu cầu đang được xử lý.")
        op.state, op.attempts, op.next_attempt_at = "PENDING", 0, now
        ledger_data_repository.save_current_for_process(op)
        ledger.audit(user, "LEDGER_RETRY", str(op.id))
    return op


# ========================================================================================
# KIỂM CHỨNG
# ========================================================================================


# Được gọi bởi: ledger_views.integrity
def integrity(user, query):
    """File đang lưu có còn đúng với mã băm đã ghi trên Fabric không (huy hiệu ở trang hợp đồng).

    Mã băm được đọc từ chính Fabric, vì ai sửa được file thì cũng có thể sửa được database."""
    version = ledger_api_repository.workspace_version(user, query["version_id"])
    op = ledger_api_repository.first_evidence(version)
    if op is None:
        pending = ledger_api_repository.evidence_pending(version)
        return ServiceResult({"state": "pending" if pending else "none"})
    try:
        current = ledger.snapshot(version)["document_hash"]
    except ValueError:  # file bị mất, hoặc không giải mã được vì nội dung đã bị sửa
        return ServiceResult({"state": "unreadable", "block_number": op.block_number})
    try:
        record = ledger.gateway("/enterprise/operations/" + str(op.pk))
        manifest = json.loads(json.loads(record["payload"])["manifest"])
    except Exception:
        return ServiceResult({"state": "unknown"})
    intact = manifest["version_id"] == version.pk and manifest["document_hash"] == current
    return ServiceResult(
        {"state": "intact" if intact else "changed", "block_number": record.get("block_number")}
    )


# Được gọi bởi: ledger_views.verify
def verify(user, data, form, uploads, content_type):
    """Kiểm chứng mọi yêu cầu đã gửi của một phiên bản: file, chữ ký và bản ghi trên Fabric.

    Có file tải lên thì so thêm file đó với mã băm đã ký."""
    is_upload = content_type.startswith("multipart/")
    version = version_for(user, form.get("version_id") if is_upload else data["version_id"])
    rows = ledger_api_repository.operation_list(user, version, accepted_only=True)
    uploaded = uploads.get("file")
    uploaded_hash = _file_hash(uploaded) if uploaded else None
    current_hash = source_error = None
    try:
        current_hash = ledger.snapshot(version)["document_hash"]
    except ValueError as exc:
        source_error = str(exc)
    file_id = form.get("file_id")
    results = [_verify_operation(op, current_hash, uploaded_hash, file_id) for op in rows]
    ledger.audit(user, "LEDGER_VERIFIED", str(version.pk))
    ledger_book_service.record_verification(user, version, results, uploaded_hash)
    return ServiceResult(
        {
            "version_id": version.pk,
            "uploaded_hash": uploaded_hash,
            "source_error": source_error,
            "results": results,
            "trust_model": "application_approved_RSA_key_not_qualified_CA_signature",
        }
    )


# Được gọi bởi: verify
def _file_hash(uploaded):
    """Mã băm SHA-256 của file tải lên, đọc từng phần để không tốn bộ nhớ."""
    digest = hashlib.sha256()
    for chunk in uploaded.chunks():
        digest.update(chunk)
    return digest.hexdigest()


# Được gọi bởi: verify
def _verify_operation(op, current_hash, uploaded_hash, file_id):
    """Kết quả kiểm chứng một yêu cầu; None ở một mục nghĩa là mục đó không được kiểm tra."""
    manifest = json.loads(op.manifest)
    key = op.credential if op.credential_id else None
    item = {
        "operation_id": str(op.pk),
        "kind": op.kind,
        "decision": manifest.get("decision"),
        "comment": manifest.get("comment"),
        "state": op.state,
        "actor": op.actor.username,
        "approved_by": key.approved_by.username if key and key.approved_by_id else None,
        "credential_fingerprint": key.fingerprint if key else None,
        "confirmed_at": op.confirmed_at.isoformat() if op.confirmed_at else None,
        "file_integrity": None,
        "uploaded_file_matches": None,
        "signature_valid": None,
        "credential_currently_active": key.status == "ACTIVE" if key else None,
        "ledger_verified": None,
        "tx_id": op.tx_id,
        "block_number": op.block_number,
    }
    if current_hash:
        item["file_integrity"] = current_hash == manifest["document_hash"]
    if uploaded_hash:
        item["uploaded_file_matches"] = any(
            file["sha256"] == uploaded_hash
            for file in manifest["files"]
            if not file_id or str(file["file_id"]) == file_id
        )
    if op.kind == "SIGN":
        item["signature_valid"] = ledger.verify_signature(
            key.public_key_pem, op.signature_base64, op.manifest
        )
    try:
        record = ledger.gateway("/enterprise/operations/" + str(op.pk))
        item["ledger_verified"] = ledger.valid_receipt(op, record) and (
            not op.tx_id or record.get("tx_id") == op.tx_id
        )
        item["tx_id"], item["block_number"] = record.get("tx_id"), record.get("block_number")
    except Exception:
        item["ledger_error"] = "Chưa đọc được bằng chứng ledger; không xác nhận blockchain."
    return item
