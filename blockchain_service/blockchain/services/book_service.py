"""Sổ ledger của blockchain_service: lưu lại những gì web đã ghi thành công lên Fabric.

Web tự ghi lên Fabric và chaincode kiểm tra. Khi Fabric xác nhận, web gửi thông tin sang đây để lưu
vào 5 bảng: HashProof, BlockchainTransaction, BlockchainAudit, SignatureCertificate và
DigitalSignature. Gửi lại cùng một giao dịch không tạo thêm dòng.
"""

import hashlib
import json
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from blockchain.repositories.book_repository import BookRepository as repo
from blockchain.services import certificate_service

CHANNEL = "contracts-channel"
CHAINCODE = "contract_verify"
NETWORK_NAME = f"Hyperledger Fabric · {CHANNEL}"
ISSUER = "ContractGuard CA"

# ========================================================================================
# DÙNG CHUNG
# ========================================================================================


# Được gọi bởi: record_operation
def when(value):
    """Đổi chuỗi thời gian thành datetime; không có thì lấy giờ hiện tại."""
    return (parse_datetime(value) if isinstance(value, str) else value) or timezone.now()


# Được gọi bởi: register_user, record_operation, record_verification
def audit(tx, user_id, company_id, action, resource, after, status="SUCCESS"):
    """Thêm một dòng nhật ký, gắn với giao dịch Fabric nếu có."""
    return repo.create_audit(
        transaction=tx,
        user_id=user_id,
        company_id=company_id,
        action=action,
        resource=resource,
        after_state=json.dumps(after, ensure_ascii=False, default=str),
        status=status,
    )


# ========================================================================================
# CHỨNG THƯ CỦA NGƯỜI DÙNG
# ========================================================================================


# Được gọi bởi: certificate_for, register_user
def issue_certificate(user_id, valid_days=365):
    """Tạo chứng thư cho người dùng mới; chưa có khóa nên để trạng thái PENDING_KEY."""
    now = timezone.now()
    return repo.create_certificate(
        user_id=user_id,
        serial_number=f"CG-{user_id}-{secrets.token_hex(4).upper()}",
        issuer=ISSUER,
        valid_from=now,
        valid_to=now + timedelta(days=valid_days),
        status="PENDING_KEY",
    )


# Được gọi bởi: record_credential, record_operation
def certificate_for(user_id, *, public_key=None):
    """Chứng thư hiện tại của người dùng, chưa có thì tạo.

    Có khóa công khai mới thì CA nội bộ ký lại chứng thư X.509 cho khóa đó."""
    certificate = repo.current_certificate(user_id)
    if certificate is None:
        certificate = issue_certificate(user_id)
    if public_key and certificate.public_key != public_key:
        certificate.serial_number, certificate.certificate_pem = (
            certificate_service.sign_user_certificate(
                user_id,
                public_key,
                valid_from=certificate.valid_from,
                valid_to=certificate.valid_to,
            )
        )
        certificate.public_key = public_key
        certificate.status = "ACTIVE"
        certificate.signature_algorithm = "SHA256withRSA"
        repo.save(
            certificate,
            ["serial_number", "public_key", "certificate_pem", "status", "signature_algorithm"],
        )
    return certificate


# Được gọi bởi: API /book/users/ (book_views), do ledger_book_service.register_user của web gọi
@transaction.atomic
def register_user(data):
    """Cấp chứng thư khi đăng ký tài khoản; đăng ký lại thì trả về chứng thư đã có."""
    user_id = data["user_id"]
    certificate = repo.current_certificate(user_id, latest=False) or issue_certificate(user_id)
    after = {
        "username": data.get("username"),
        "role": data.get("role"),
        "certificate": certificate.serial_number,
    }
    audit(None, user_id, data.get("company_id"), "USER_REGISTERED", f"user:{user_id}", after)
    return {
        "certificate_id": certificate.pk,
        "serial_number": certificate.serial_number,
        "certificate_status": certificate.status,
        "valid_to": certificate.valid_to.isoformat(),
        "network": NETWORK_NAME,
    }


# Được gọi bởi: API /book/credentials/ (book_views), do ledger_book_service.record_credential của
#   web gọi
@transaction.atomic
def record_credential(data):
    """Cập nhật chứng thư khi khóa ký được duyệt hoặc bị thu hồi trên web."""
    certificate = certificate_for(data["user_id"], public_key=data.get("public_key_pem"))
    if data["status"] == "REVOKED":
        certificate.revoked = True
        certificate.revoked_at = timezone.now()
        certificate.status = "REVOKED"
        repo.save(certificate, ["revoked", "revoked_at", "status"])
    public_key = data.get("public_key_pem") or ""
    return {
        "certificate_id": certificate.pk,
        "serial_number": certificate.serial_number,
        "certificate_status": certificate.status,
        "fingerprint": hashlib.sha256(public_key.encode()).hexdigest()[:16],
    }


# ========================================================================================
# GIAO DỊCH VÀ KIỂM CHỨNG
# ========================================================================================


# Được gọi bởi: API /book/operations/ (book_views), do ledger_book_service.book_pending của web gọi
@transaction.atomic
def record_operation(data):
    """Lưu một giao dịch Fabric đã xác nhận: mã băm, giao dịch, nhật ký, và chữ ký nếu là SIGN."""
    existing = repo.transaction_by_hash(data["tx_id"])
    if existing:
        return {"transaction_id": existing.pk, "proof_id": existing.proof_id, "recorded": False}
    confirmed_at = when(data["confirmed_at"])
    proof = _save_proof(data["version_id"], data["document_hash"], confirmed_at)
    tx = repo.create_transaction(
        proof=proof,
        tx_hash=data["tx_id"],
        fabric_tx_id=data["tx_id"],
        block_hash=data["block_hash"],
        block_number=data["block_number"],
        status="CONFIRMED",
        tx_type=data["kind"],
        sender=str(data["actor_id"]),
        endorser="Org1MSP",
        channel_name=CHANNEL,
        chaincode_name=CHAINCODE,
    )
    resource = f"contract:{data['contract_id']}/version:{data['version_id']}"
    after = {
        "operation_id": data["operation_id"],
        "document_hash": data["document_hash"],
        "step_id": data.get("step_id"),
    }
    audit(tx, data["actor_id"], data["company_id"], "LEDGER_" + data["kind"], resource, after)
    if data["kind"] == "SIGN":
        repo.create_signature(
            certificate=certificate_for(data["actor_id"], public_key=data["public_key_pem"]),
            hashproof=proof,
            signature=data["signature"],
            algorithm="SHA256withRSA",
            verified=True,
            verified_at=confirmed_at,
            tx_hash=data["tx_id"],
            block_number=data["block_number"],
            block_hash=data["block_hash"],
        )
    return {"transaction_id": tx.pk, "proof_id": proof.pk, "recorded": True}


# Được gọi bởi: record_operation
def _save_proof(version_id, document_hash, confirmed_at):
    """Lưu mã băm của phiên bản; mã băm đổi thì giữ lại mã cũ và tăng số lần đổi."""
    proof = repo.lock_proof(version_id)
    if proof is None:
        return repo.create_proof(
            version_id=version_id,
            document_hash=document_hash,
            verified=True,
            verified_at=confirmed_at,
        )
    if proof.document_hash != document_hash:
        proof.previous_hash = proof.document_hash
        proof.document_hash = document_hash
        proof.hash_version += 1
        proof.verified = True
        proof.verified_at = confirmed_at
        repo.save(proof)
    return proof


# Được gọi bởi: API /book/verifications/ (book_views), do ledger_book_service.record_verification
#   của web gọi
@transaction.atomic
def record_verification(data):
    """Ghi vào nhật ký một lần web kiểm chứng phiên bản, khớp hay không khớp."""
    tx = repo.latest_transaction_for_version(data["version_id"])
    after = {
        "result": bool(data["result"]),
        "reason": data.get("reason") or "",
        "uploaded_hash": data.get("uploaded_hash"),
        "checks": data.get("checks"),
    }
    entry = audit(
        tx,
        data.get("user_id"),
        data.get("company_id"),
        "LEDGER_VERIFIED",
        f"version:{data['version_id']}",
        after,
        status="SUCCESS" if data["result"] else "MISMATCH",
    )
    return {"verification_id": entry.pk}
