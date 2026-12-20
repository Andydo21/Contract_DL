"""Ký phiên bản hợp đồng và ghi bằng chứng lên Fabric.

Luồng chính: prepare (tạo nội dung cần ký) -> người dùng ký trên trình duyệt -> accept (kiểm tra chữ
ký, đưa vào hàng chờ) -> worker gọi claim, process (ghi lên Fabric) -> sync_workflow (cập nhật bước
duyệt). Hàng chờ nằm trong PostgreSQL nên mất mạng hay tắt máy vẫn không mất yêu cầu.
"""

import base64
import hashlib
import json
import re
import uuid
from datetime import timedelta

import requests
from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import transaction
from django.utils import timezone

from blockchain.ledger.repositories import ledger_data_repository as data_repository
from blockchain.ledger.repositories import ledger_workflow_repository
from contract.core.services.document_encryption_service import decrypt_pdf

SIGNING_WINDOW = timedelta(minutes=10)  # nội dung cần ký chỉ có hiệu lực trong thời gian này
WORKER_LEASE = timedelta(minutes=3)  # quá thời gian này mà worker chưa xong thì lượt khác được nhận
SHA256_HEX = "[0-9a-f]{64}"


# Được gọi bởi: commit, process
class LedgerRejected(Exception):
    """Yêu cầu không thể ghi lên ledger như hiện tại; gửi lại cũng sẽ bị từ chối như vậy."""


# ========================================================================================
# DÙNG CHUNG: chuỗi JSON cố định, nhật ký, quyền
# ========================================================================================


# Được gọi bởi: audit, snapshot, prepare, accept
def canonical(value):
    """Đổi dữ liệu thành chuỗi JSON luôn giống nhau (khóa xếp theo bảng chữ cái, không khoảng trắng).

    Chữ ký và mã băm tính trên chuỗi này, nên khác một ký tự là không khớp."""
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


# Được gọi bởi: prepare, accept, process, ledger_operations_service._retry,
#   ledger_operations_service.credential_action, ledger_operations_service.credentials,
#   ledger_operations_service.replace_old_keys, ledger_operations_service.verify
def audit(user, action, resource):
    """Ghi một dòng nhật ký: ai làm gì với yêu cầu hoặc khóa nào."""
    data_repository.create_audit_log_for_audit(user, action, canonical({"resource": resource}))


# Được gọi bởi: allowed, workflow_step, ledger_operations_service._retry,
#   ledger_operations_service.credential_action, ledger_operations_service.credentials,
#   ledger_operations_service.workflow_steps, ledger_operations_service.workspace
def manager(user):
    """Người dùng có phải quản lý không."""
    from contract.core.services.access_service import is_manager

    return is_manager(user)


# Được gọi bởi: prepare, accept, commit, ledger_operations_service.credentials,
#   ledger_operations_service.workspace, account_registration_service.register_signing_key,
#   account_registration_service.registration_context
def allowed(user, permission):
    """Người dùng có được làm việc này trên ledger không: quản lý, người ký, hoặc vai trò có quyền đó."""
    if manager(user):
        return True
    return bool(
        user.role
        and (
            user.role.role_name.upper() == "SIGNER"
            or data_repository.role_has_permission(user.role, permission)
        )
    )


# Được gọi bởi: prepare, accept, commit
def permission_for(kind):
    """Quyền cần có cho loại yêu cầu: SIGN (ký) hoặc ANCHOR (chỉ ghi mã băm)."""
    return "ledger.sign" if kind == "SIGN" else "ledger.anchor"


# ========================================================================================
# KHÓA VÀ CHỮ KÝ
# ========================================================================================


# Được gọi bởi: verify_signature, ledger_operations_service.credentials
def public_key(pem):
    """Đọc khóa công khai, chỉ nhận RSA từ 3072 bit; trả về khóa, dạng PEM chuẩn và mã nhận diện khóa."""
    key = serialization.load_pem_public_key(pem.encode())
    if (
        not isinstance(key, rsa.RSAPublicKey)
        or key.key_size < 3072
        or key.public_numbers().e != 65537
    ):
        raise ValueError("Cần public key RSA ít nhất 3072 bit, exponent 65537.")
    key_format = serialization.PublicFormat.SubjectPublicKeyInfo
    normalized = key.public_bytes(serialization.Encoding.PEM, key_format).decode()
    der = key.public_bytes(serialization.Encoding.DER, key_format)
    return key, normalized, hashlib.sha256(der).hexdigest()


# Được gọi bởi: accept, ledger_operations_service._verify_operation,
#   ledger_operations_service.approved_by_rule
def verify_signature(pem, signature, manifest):
    """Chữ ký có đúng là do khóa này ký trên đúng nội dung này không."""
    try:
        key, _, _ = public_key(pem)
        signed = base64.b64decode(signature, validate=True)
        key.verify(signed, manifest.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


# Được gọi bởi: prepare, accept, commit
def credential_for(user, key_id):
    """Lấy khóa đang dùng của người ký; khóa phải do người khác duyệt, không được tự duyệt."""
    key = data_repository.get_contract_signing_credential_for_credential_for(key_id, user)
    if key.owner_id == key.approved_by_id or not key.approved_by_id:
        raise PermissionDenied("Public key phải được người quản lý khác duyệt.")
    return key


# ========================================================================================
# BƯỚC 1: chuẩn bị nội dung cần ký (manifest)
# ========================================================================================


# Được gọi bởi: prepare, accept, commit, ledger_operations_service.integrity,
#   ledger_operations_service.verify
def snapshot(version):
    """Băm SHA-256 các file của phiên bản: mã của từng file và một mã chung cho cả phiên bản."""
    from contract.core.services.stored_file_service import physical_path

    files = []
    for file in data_repository.order_by_files_for_snapshot(version):
        path = physical_path(file.file_path)
        if path is None:
            raise ValueError("Đường dẫn file nằm ngoài kho hợp đồng.")
        try:
            data = decrypt_pdf(path.read_bytes())
        except (OSError, InvalidTag, ValueError) as exc:
            raise ValueError("Không đọc/giải mã được file nguồn của phiên bản.") from exc
        files.append(
            {"file_id": file.pk, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        )
    if not files:
        raise ValueError("Phiên bản chưa có file để kiểm chứng.")
    if len(files) == 1:
        digest = files[0]["sha256"]
    else:
        digest = hashlib.sha256(canonical(files).encode()).hexdigest()
    return {"files": files, "document_hash": digest}


# Được gọi bởi: accept, commit
def rejecting(op):
    """Nội dung đã ký là từ chối bước duyệt (không ghi quyết định nghĩa là đồng ý)."""
    return json.loads(op.manifest).get("decision") == "REJECTED"


# Được gọi bởi: prepare, accept, commit
def workflow_step(user, version, step_id, reject=False):
    """Kiểm tra người này có được ký (hoặc từ chối) bước duyệt này lúc này không; không được thì báo lỗi."""
    if reject and not manager(user):
        raise PermissionDenied("Chỉ quản lý được từ chối quy trình.")
    if not step_id:
        if reject:
            raise ValueError("Cần chọn bước để từ chối.")
        return
    row, blocked = ledger_workflow_repository.signing_step(step_id)
    if not row or row[2] != version.pk:
        raise PermissionDenied("Bước ký không thuộc phiên bản này.")
    role_id, status, _ = row
    if status == "REJECTED" or (not manager(user) and role_id and role_id != user.role_id):
        raise PermissionDenied("Không được ký bước workflow này.")
    if reject and status != "PENDING":
        raise PermissionDenied("Bước này đã được duyệt, không từ chối được nữa.")
    if blocked:
        raise PermissionDenied(
            "Các bước trước của quy trình chưa được duyệt xong, hoặc quy trình đã bị từ chối."
        )


# Được gọi bởi: ledger_operations_service.operations,
#   contract_operations_service._anchor_after_upload
def prepare(user, version, kind, credential_id=None, step_id=0, rejection=None):
    """Tạo nội dung cần ký (manifest) cho một phiên bản: mã băm file, người ký, bước duyệt, hạn ký.

    Gọi lại với cùng yêu cầu thì trả về yêu cầu cũ, không tạo thêm. rejection là lý do khi chữ ký này
    từ chối bước duyệt thay vì đồng ý."""
    if not user.company_id or user.company_id != version.contract.company_id:
        raise PermissionDenied("Cần tài khoản thuộc công ty của hợp đồng.")
    if not allowed(user, permission_for(kind)):
        raise PermissionDenied("Không có quyền ký/ghi ledger.")
    key = credential_for(user, credential_id) if kind == "SIGN" else None
    workflow_step(user, version, step_id, reject=rejection is not None)
    source = snapshot(version)
    decision = {} if rejection is None else {"decision": "REJECTED", "comment": rejection}
    same_request = {
        **decision,
        "version": version.pk,
        "company": user.company_id,
        "kind": kind,
        "actor": user.pk,
        "key": key.pk if key else None,
        "step": step_id,
    }
    idem = hashlib.sha256(canonical(same_request).encode()).hexdigest()
    with transaction.atomic():
        data_repository.get_record_for_prepare(version)
        now = timezone.now()
        window = {"issued_at": now.isoformat(), "expires_at": (now + SIGNING_WINDOW).isoformat()}
        existing = data_repository.first_contract_ledger_operation_for_prepare(idem)
        if existing:
            manifest = json.loads(existing.manifest)
            if manifest["document_hash"] != source["document_hash"]:
                raise ValueError(
                    "Nội dung phiên bản đã đổi sau khi chuẩn bị ký. Hãy tạo phiên bản mới."
                )
            if not existing.accepted_at and existing.expires_at < now:
                existing.manifest = canonical({**manifest, **window})
                existing.expires_at = now + SIGNING_WINDOW
                data_repository.save_existing_for_prepare(existing)
            return existing
        op_id = uuid.uuid4()
        manifest = {
            "schema": "contract-ledger-v1",
            "operation_id": str(op_id),
            "kind": kind,
            "company_id": user.company_id,
            "contract_id": version.contract_id,
            "version_id": version.pk,
            "version_number": version.version_number,
            "signer_id": user.pk,
            "step_id": step_id,
            "credential_fingerprint": key.fingerprint if key else "",
            **window,
            **decision,
            **source,
        }
        op = data_repository.create_contract_ledger_operation_for_prepare(
            canonical(manifest),
            key,
            user,
            version,
            op_id=op_id,
            kind=kind,
            step_id=step_id,
            idem=idem,
            now=now,
            expires_at=now + SIGNING_WINDOW,
        )
        audit(user, "LEDGER_PREPARE", str(op.id))
        return op


# ========================================================================================
# BƯỚC 2: nhận chữ ký, đưa vào hàng chờ
# ========================================================================================


# Được gọi bởi: ledger_operations_service.operation_action, ledger_operations_service.operations,
#   contract_operations_service._anchor_after_upload
def accept(user, op_id, signature=""):
    """Kiểm tra lại quyền, file và chữ ký rồi đưa yêu cầu vào hàng chờ ghi lên Fabric."""
    with transaction.atomic():
        op = data_repository.get_contract_ledger_operation_for_accept(op_id, user)
        if op.accepted_at:
            if op.kind == "SIGN" and signature != op.signature_base64:
                raise ValueError("Yêu cầu đã được ký bằng một chữ ký khác.")
            return op
        if op.expires_at < timezone.now():
            raise ValueError("Yêu cầu ký đã hết hạn. Chuẩn bị lại để ký.")
        if not allowed(user, permission_for(op.kind)):
            raise PermissionDenied("Quyền thao tác đã bị thu hồi.")
        if user.company_id != op.version.contract.company_id:
            raise PermissionDenied("Công ty của hợp đồng đã thay đổi.")
        manifest = json.loads(op.manifest)
        if not same_version(manifest, op.version):
            raise ValueError(
                "Thông tin phiên bản đã thay đổi. Cần chuẩn bị lại trên phiên bản mới."
            )
        if snapshot(op.version)["document_hash"] != manifest["document_hash"]:
            raise ValueError("File đã thay đổi. Cần tạo phiên bản mới.")
        workflow_step(user, op.version, op.step_id, reject=rejecting(op))
        if op.kind == "SIGN":
            credential_for(user, op.credential_id)
            if not verify_signature(op.credential.public_key_pem, signature, op.manifest):
                raise ValueError("Chữ ký không hợp lệ hoặc không thuộc phiên bản này.")
        op.accepted_at = timezone.now()
        op.signature_base64 = signature if op.kind == "SIGN" else ""
        op.ledger_payload = canonical(
            {
                "manifest": op.manifest,
                "signature": op.signature_base64,
                "public_key_pem": op.credential.public_key_pem if op.credential_id else "",
                "credential_owner": user.pk,
                "credential_company": user.company_id,
                "credential_approver": op.credential.approved_by_id if op.credential_id else None,
            }
        )
        data_repository.save_op_for_accept(op)
        audit(user, "LEDGER_QUEUED", str(op.id))
        return op


# Được gọi bởi: accept, commit
def same_version(manifest, version):
    """Nội dung đã ký có còn đúng hợp đồng và số phiên bản hiện tại không."""
    signed = (manifest["contract_id"], manifest["version_number"])
    return signed == (version.contract_id, version.version_number)


# ========================================================================================
# BƯỚC 3: worker lấy từng yêu cầu trong hàng chờ và ghi lên Fabric
# ========================================================================================


# Được gọi bởi: commit, process, revoke_pending, ledger_operations_service._verify_operation,
#   ledger_operations_service.integrity
def gateway(path, payload=None):
    """Gọi Fabric Gateway: có payload thì gửi lên (POST), không có thì đọc về (GET)."""
    base = getattr(settings, "FABRIC_GATEWAY_URL", "http://fabric-gateway:5000").rstrip("/")
    token = getattr(settings, "FABRIC_GATEWAY_TOKEN", "")
    if not token:
        raise RuntimeError("Thiếu FABRIC_GATEWAY_TOKEN.")
    headers = {"X-Contract-Gateway-Token": token}
    if payload is None:
        response = requests.get(base + path, headers=headers, timeout=15)
    else:
        response = requests.post(base + path, json=payload, headers=headers, timeout=80)
    response.raise_for_status()
    return response.json()


# Được gọi bởi: ledger_worker.Command.handle
def claim():
    """Nhận một yêu cầu đang chờ để xử lý; giữ chỗ 3 phút để worker khác không làm trùng."""
    now = timezone.now()
    with transaction.atomic():
        op = data_repository.next_claimable_operation(now)
        if not op:
            return None
        op.state = "SUBMITTED"
        op.attempts += 1
        op.lease_until = now + WORKER_LEASE
        op.lease_token = uuid.uuid4()
        data_repository.save_op_for_accept(op)
        return op


# Được gọi bởi: process, ledger_operations_service._verify_operation
def valid_receipt(op, record):
    """Bản ghi đọc từ Fabric có đúng là của yêu cầu này và có đủ mã giao dịch, số khối, mã khối không."""
    return (
        record.get("payload") == op.ledger_payload
        and record.get("company_id") == op.company_id
        and record.get("payload_hash") == hashlib.sha256(op.ledger_payload.encode()).hexdigest()
        and bool(re.fullmatch(SHA256_HEX, record.get("tx_id", "")))
        and bool(re.fullmatch(SHA256_HEX, record.get("block_hash", "")))
        and type(record.get("block_number")) is int
        and record["block_number"] >= 0
    )


# Được gọi bởi: process
def commit(op):
    """Kiểm tra yêu cầu lần cuối rồi ghi lên Fabric.

    Báo LedgerRejected khi không thể ghi (mất quyền, khóa bị thu hồi, phiên bản hoặc file đã đổi, hay
    chaincode từ chối). Lỗi mạng thì để nguyên lỗi, worker sẽ thử lại."""
    try:
        op.actor.refresh_from_db()
        if not op.actor.is_active or not allowed(op.actor, permission_for(op.kind)):
            raise PermissionDenied("Quyền người ký đã bị thu hồi.")
        if (
            op.actor.company_id != op.company_id
            or op.version.contract.company_id != op.company_id
        ):
            raise PermissionDenied("Công ty không còn khớp yêu cầu.")
        manifest = json.loads(op.manifest)
        if not same_version(manifest, op.version):
            raise ValueError("Thông tin phiên bản đã thay đổi; không ghi ledger.")
        if snapshot(op.version)["document_hash"] != manifest["document_hash"]:
            raise ValueError("File nguồn đã thay đổi; không ghi ledger.")
        if op.kind == "SIGN":
            credential_for(op.actor, op.credential_id)
        workflow_step(op.actor, op.version, op.step_id, reject=rejecting(op))
    except (PermissionDenied, ObjectDoesNotExist, ValueError) as exc:
        raise LedgerRejected(str(exc) or type(exc).__name__) from exc
    try:
        return gateway("/enterprise/commit", {"payload": op.ledger_payload})
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code in (400, 409, 422):
            try:
                reason = exc.response.json().get("error")
            except ValueError:
                reason = ""
            reason = reason or f"HTTP {exc.response.status_code}"
            raise LedgerRejected("Ledger từ chối: " + reason) from exc
        raise


# Được gọi bởi: ledger_worker.Command.handle
def process(op):
    """Xử lý một yêu cầu đã nhận: hỏi Fabric xem đã ghi chưa, chưa thì ghi, rồi lưu mã giao dịch.

    Hỏi trước khi ghi để gửi lại sau khi mất mạng không bị ghi trùng."""
    try:
        record = None
        try:
            record = gateway("/enterprise/operations/" + str(op.id))
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code != 404:
                raise
        if record is None:
            record = commit(op)
        if not valid_receipt(op, record):
            raise ValueError("Bằng chứng ledger không khớp yêu cầu.")
        with transaction.atomic():
            current = data_repository.get_contract_ledger_operation_for_process(op)
            if current.lease_token != op.lease_token:
                return
            current.state = "CONFIRMED"
            current.tx_id = record["tx_id"]
            current.block_number = record["block_number"]
            current.block_hash = record["block_hash"]
            current.confirmed_at = timezone.now()
            current.last_error = ""
            current.lease_until = None
            data_repository.save_current_for_process(current)
            audit(current.actor, "LEDGER_CONFIRMED", str(current.id))
    except LedgerRejected as exc:
        data_repository.reject_contract_ledger_operation_for_process(exc, op)
    except Exception as exc:
        data_repository.update_contract_ledger_operation_for_process(exc, op)


# ========================================================================================
# BƯỚC 4: việc worker làm thêm sau khi ghi
# ========================================================================================


# Được gọi bởi: ledger_worker.Command.handle
def sync_workflow(op):
    """Cập nhật bước duyệt theo chữ ký đã ghi lên Fabric (đồng ý hoặc từ chối)."""
    if not op.step_id or op.kind != "SIGN":
        return
    ledger_workflow_repository.synchronize_confirmed_signature(op)
    data_repository.update_contract_ledger_operation_for_sync_workflow(op)


# Được gọi bởi: ledger_worker.Command.handle
def revoke_pending():
    """Ghi lên Fabric các khóa đã thu hồi trên web, để chaincode cũng từ chối chúng.

    Mất kết nối thì dừng, vòng sau thử lại."""
    done = 0
    for key in data_repository.unrevoked_credentials():
        try:
            record = gateway("/enterprise/credentials/revoke", {"fingerprint": key.fingerprint})
        except (requests.RequestException, RuntimeError, ValueError):
            break
        if record.get("fingerprint") == key.fingerprint and re.fullmatch(
            SHA256_HEX, record.get("tx_id") or ""
        ):
            data_repository.mark_revoked_on_ledger(key, record["tx_id"])
            done += 1
    return done
