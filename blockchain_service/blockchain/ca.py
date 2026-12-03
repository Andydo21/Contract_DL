"""Minimal X.509 Root CA & CRL for ContractGuard (RFC 5280 via cryptography).

Issues real CA-signed X.509 v3 certificates when a user's signing public key is bound,
stores the CA private key encrypted on disk, and publishes a signed X.509 CRL for revoked certs.
"""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

CA_COMMON_NAME = 'ContractGuard CA'
CA_ORG = 'ContractGuard'


def _ca_dir():
    return Path(os.environ.get('CA_STORE_DIR') or Path(__file__).resolve().parent.parent / 'ca_store')


def _ca_passphrase():
    # shortcut: dev fallback passphrase when CA_KEY_PASSPHRASE is unset, require env secret in production
    return (os.environ.get('CA_KEY_PASSPHRASE') or 'contractguard-dev-ca-pass').encode('utf-8')


def ensure_ca():
    """Load or create the encrypted Root CA key and self-signed X.509 v3 certificate."""
    store = _ca_dir()
    key_path, cert_path = store / 'ca_key.enc.pem', store / 'ca_cert.pem'
    passphrase = _ca_passphrase()
    if key_path.exists() and cert_path.exists():
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=passphrase)
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        return key, cert
    store.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    subject = x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, CA_ORG),
        x509.NameAttribute(NameOID.COMMON_NAME, CA_COMMON_NAME),
    ])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(passphrase),
    ))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key, cert


def root_cert_pem():
    _, cert = ensure_ca()
    return cert.public_bytes(serialization.Encoding.PEM).decode('ascii')


def sign_user_certificate(user_id, public_key_pem, *, valid_from=None, valid_to=None):
    """Sign an X.509 v3 end-entity signing certificate for user's public key."""
    ca_key, ca_cert = ensure_ca()
    pub_key = serialization.load_pem_public_key(public_key_pem.encode('utf-8'))
    now = datetime.now(timezone.utc)
    not_before = valid_from or now
    not_after = valid_to or (now + timedelta(days=365))
    serial_int = x509.random_serial_number()
    subject = x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, CA_ORG),
        x509.NameAttribute(NameOID.COMMON_NAME, f'user-{user_id}'),
    ])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(pub_key)
        .serial_number(serial_int)
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=True, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=False,
                crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    return format(serial_int, 'X'), cert.public_bytes(serialization.Encoding.PEM).decode('ascii')


def verify_certificate_pem(cert_pem):
    """Verify that cert_pem was signed by our Root CA and is within its validity window."""
    _, ca_cert = ensure_ca()
    cert = x509.load_pem_x509_certificate(cert_pem.encode('utf-8'))
    ca_cert.public_key().verify(
        cert.signature,
        cert.tbs_certificate_bytes,
        padding.PKCS1v15(),
        cert.signature_hash_algorithm,
    )
    now = datetime.now(timezone.utc)
    return cert.not_valid_before_utc <= now <= cert.not_valid_after_utc


def build_crl_pem(revoked_entries):
    """Build a CA-signed X.509 CRL v2 from (serial_hex, revoked_at) pairs."""
    ca_key, ca_cert = ensure_ca()
    now = datetime.now(timezone.utc)
    builder = (
        x509.CertificateRevocationListBuilder()
        .issuer_name(ca_cert.subject)
        .last_update(now)
        .next_update(now + timedelta(days=7))
    )
    for serial_hex, revoked_at in revoked_entries:
        try:
            serial_int = int(serial_hex, 16)
        except (TypeError, ValueError):
            continue  # Skip legacy non-hex placeholder serials.
        builder = builder.add_revoked_certificate(
            x509.RevokedCertificateBuilder()
            .serial_number(serial_int)
            .revocation_date(revoked_at or now)
            .build()
        )
    crl = builder.sign(ca_key, hashes.SHA256())
    return crl.public_bytes(serialization.Encoding.PEM).decode('ascii')
