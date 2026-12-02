"""The blockchain service as the ledger book: it records what the contract web has confirmed on Fabric.

The web writes version-bound operations to Fabric itself (an anchor of a version's files, or an RSA signature by an
approved key; the chaincode validates both). Once Fabric confirms one, the web sends it here and this service files it
in the 5 core ledger tables: HashProof, BlockchainTransaction, BlockchainAudit, SignatureCertificate, and DigitalSignature.
Every write is idempotent on the Fabric tx id.
"""
import hashlib
import json
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import ca
from .repositories import BookRepository as repo

CHANNEL = 'contracts-channel'
CHAINCODE = 'contract_verify'
NETWORK_NAME = f'Hyperledger Fabric · {CHANNEL}'
ISSUER = 'ContractGuard CA'


def when(value):
    return (parse_datetime(value) if isinstance(value, str) else value) or timezone.now()


def certificate_for(user_id, *, public_key=None, fingerprint=None):
    """The user's certificate: when a real public key is bound, sign an X.509 v3 cert with ContractGuard CA."""
    certificate = repo.current_certificate(user_id)
    if certificate is None:
        certificate = issue_certificate(user_id)
    if public_key and certificate.public_key != public_key:
        serial_hex, cert_pem = ca.sign_user_certificate(
            user_id, public_key, valid_from=certificate.valid_from, valid_to=certificate.valid_to
        )
        certificate.serial_number = serial_hex
        certificate.public_key = public_key
        certificate.certificate_pem = cert_pem
        certificate.status = 'ACTIVE'
        certificate.signature_algorithm = 'SHA256withRSA'
        repo.save(certificate, ['serial_number', 'public_key', 'certificate_pem', 'status', 'signature_algorithm'])
    return certificate


def issue_certificate(user_id, valid_days=365):
    """A certificate for a registered user; its key is not known yet (PENDING_KEY) until the user's key is used."""
    now = timezone.now()
    return repo.create_certificate(user_id=user_id, serial_number=f'CG-{user_id}-{secrets.token_hex(4).upper()}',
                                   issuer=ISSUER, valid_from=now, valid_to=now + timedelta(days=valid_days),
                                   status='PENDING_KEY')


@transaction.atomic
def register_user(data):
    """Registration: one certificate per user (a repeat registration returns the existing one)."""
    certificate = repo.current_certificate(data['user_id'], latest=False) or issue_certificate(data['user_id'])
    audit(None, data['user_id'], data.get('company_id'), 'USER_REGISTERED', f'user:{data["user_id"]}',
          dict(username=data.get('username'), role=data.get('role'), certificate=certificate.serial_number))
    return dict(certificate_id=certificate.pk, serial_number=certificate.serial_number, certificate_status=certificate.status,
                valid_to=certificate.valid_to.isoformat(), network=NETWORK_NAME)


def audit(tx, user_id, company_id, action, resource, after, status='SUCCESS'):
    return repo.create_audit(transaction=tx, user_id=user_id, company_id=company_id, action=action, resource=resource,
                             after_state=json.dumps(after, ensure_ascii=False, default=str), status=status)


@transaction.atomic
def record_operation(data):
    """A confirmed Fabric operation (ANCHOR or SIGN), filed once per transaction."""
    existing = repo.transaction_by_hash(data['tx_id'])
    if existing:
        return dict(transaction_id=existing.pk, proof_id=existing.proof_id, recorded=False)
    proof = repo.lock_proof(data['version_id'])
    if proof is None:
        proof = repo.create_proof(version_id=data['version_id'], document_hash=data['document_hash'],
                                  merkle_root=data.get('merkle_root'), verified=True, verified_at=when(data['confirmed_at']))
    elif proof.document_hash != data['document_hash']:
        proof.previous_hash, proof.document_hash, proof.hash_version = proof.document_hash, data['document_hash'], proof.hash_version + 1
        proof.verified, proof.verified_at = True, when(data['confirmed_at'])
        repo.save(proof)
    tx = repo.create_transaction(proof=proof, tx_hash=data['tx_id'], fabric_tx_id=data['tx_id'],
                                 block_hash=data['block_hash'], block_number=data['block_number'], status='CONFIRMED',
                                 tx_type=data['kind'], sender=str(data['actor_id']), endorser='Org1MSP', channel_name=CHANNEL,
                                 chaincode_name=CHAINCODE)
    resource = f'contract:{data["contract_id"]}/version:{data["version_id"]}'
    audit(tx, data['actor_id'], data['company_id'], 'LEDGER_' + data['kind'], resource,
          dict(operation_id=data['operation_id'], document_hash=data['document_hash'], step_id=data.get('step_id')))
    if data['kind'] == 'SIGN':
        certificate = certificate_for(data['actor_id'], public_key=data['public_key_pem'], fingerprint=data.get('credential_fingerprint'))
        repo.create_signature(certificate=certificate, hashproof=proof, signature=data['signature'], algorithm='SHA256withRSA',
                              verified=True, verified_at=when(data['confirmed_at']), tx_hash=data['tx_id'],
                              block_number=data['block_number'], block_hash=data['block_hash'])
    return dict(transaction_id=tx.pk, proof_id=proof.pk, recorded=True)


@transaction.atomic
def record_verification(data):
    """A verification the web ran against Fabric, recorded in BlockchainAudit."""
    tx = repo.latest_transaction_for_version(data['version_id'])
    entry = audit(tx, data.get('user_id'), data.get('company_id'), 'LEDGER_VERIFIED', f'version:{data["version_id"]}',
                  dict(result=bool(data['result']), reason=data.get('reason') or '',
                       uploaded_hash=data.get('uploaded_hash'), checks=data.get('checks')),
                  status='SUCCESS' if data['result'] else 'MISMATCH')
    return dict(verification_id=entry.pk)


@transaction.atomic
def record_credential(data):
    """A signing key approved or revoked in the web: the user's certificate follows it."""
    certificate = certificate_for(data['user_id'], public_key=data.get('public_key_pem'))
    if data['status'] == 'REVOKED':
        certificate.revoked, certificate.revoked_at, certificate.status = True, timezone.now(), 'REVOKED'
        repo.save(certificate, ['revoked', 'revoked_at', 'status'])
    return dict(certificate_id=certificate.pk, serial_number=certificate.serial_number, certificate_status=certificate.status,
                fingerprint=hashlib.sha256((data.get('public_key_pem') or '').encode()).hexdigest()[:16])
