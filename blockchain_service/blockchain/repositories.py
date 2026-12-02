from .models import (
    SignatureCertificate, HashProof, BlockchainTransaction, BlockchainAudit, DigitalSignature
)


class BookRepository:
    """Queries of the ledger book (book.py)."""

    @staticmethod
    def current_certificate(user_id, latest=True):
        qs = SignatureCertificate.objects.filter(user_id=user_id, revoked=False)
        return (qs.order_by('-valid_from') if latest else qs).first()

    @staticmethod
    def create_certificate(**fields):
        return SignatureCertificate.objects.create(**fields)

    @staticmethod
    def save(obj, update_fields=None):
        obj.save(update_fields=update_fields) if update_fields else obj.save()
        return obj

    @staticmethod
    def create_audit(**fields):
        return BlockchainAudit.objects.create(**fields)

    @staticmethod
    def transaction_by_hash(tx_hash):
        return BlockchainTransaction.objects.filter(tx_hash=tx_hash).first()

    @staticmethod
    def lock_proof(version_id):
        return HashProof.objects.select_for_update().filter(version_id=version_id).first()

    @staticmethod
    def create_proof(**fields):
        return HashProof.objects.create(**fields)

    @staticmethod
    def create_transaction(**fields):
        return BlockchainTransaction.objects.create(**fields)

    @staticmethod
    def create_signature(**fields):
        return DigitalSignature.objects.create(**fields)

    @staticmethod
    def latest_transaction_for_version(version_id):
        return BlockchainTransaction.objects.filter(proof__version_id=version_id).order_by('-block_number').first()

    @staticmethod
    def revoked_certificates():
        return list(SignatureCertificate.objects.filter(revoked=True).values_list('serial_number', 'revoked_at'))

    @staticmethod
    def ping():
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
