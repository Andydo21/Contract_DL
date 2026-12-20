from blockchain.models import (
    SignatureCertificate, HashProof, BlockchainTransaction, BlockchainAudit, DigitalSignature
)


# Được gọi bởi: book_service._save_proof, book_service.audit, book_service.certificate_for,
#   book_service.issue_certificate, book_service.record_credential, book_service.record_operation,
#   book_service.record_verification, book_service.register_user, public_views.ca_crl_pem,
#   public_views.health_check
class BookRepository:
    """Mọi câu đọc, ghi database của sổ ledger."""

    # Được gọi bởi: book_service.certificate_for, book_service.register_user
    @staticmethod
    def current_certificate(user_id, latest=True):
        """Chứng thư chưa thu hồi của người dùng; latest thì lấy cái mới nhất."""
        qs = SignatureCertificate.objects.filter(user_id=user_id, revoked=False)
        return (qs.order_by('-valid_from') if latest else qs).first()

    # Được gọi bởi: book_service.issue_certificate
    @staticmethod
    def create_certificate(**fields):
        """Thêm chứng thư."""
        return SignatureCertificate.objects.create(**fields)

    # Được gọi bởi: book_service._save_proof, book_service.certificate_for,
    #   book_service.record_credential
    @staticmethod
    def save(obj, update_fields=None):
        """Lưu bản ghi; có update_fields thì chỉ lưu các cột đó."""
        obj.save(update_fields=update_fields) if update_fields else obj.save()
        return obj

    # Được gọi bởi: book_service.audit
    @staticmethod
    def create_audit(**fields):
        """Thêm dòng nhật ký."""
        return BlockchainAudit.objects.create(**fields)

    # Được gọi bởi: book_service.record_operation
    @staticmethod
    def transaction_by_hash(tx_hash):
        """Giao dịch đã lưu theo mã giao dịch Fabric."""
        return BlockchainTransaction.objects.filter(tx_hash=tx_hash).first()

    # Được gọi bởi: book_service._save_proof
    @staticmethod
    def lock_proof(version_id):
        """Mã băm đã lưu của phiên bản, khóa dòng để sửa."""
        return HashProof.objects.select_for_update().filter(version_id=version_id).first()

    # Được gọi bởi: book_service._save_proof
    @staticmethod
    def create_proof(**fields):
        """Thêm mã băm cho phiên bản."""
        return HashProof.objects.create(**fields)

    # Được gọi bởi: book_service.record_operation
    @staticmethod
    def create_transaction(**fields):
        """Thêm giao dịch."""
        return BlockchainTransaction.objects.create(**fields)

    # Được gọi bởi: book_service.record_operation
    @staticmethod
    def create_signature(**fields):
        """Thêm chữ ký."""
        return DigitalSignature.objects.create(**fields)

    # Được gọi bởi: book_service.record_verification
    @staticmethod
    def latest_transaction_for_version(version_id):
        """Giao dịch mới nhất của phiên bản."""
        return BlockchainTransaction.objects.filter(proof__version_id=version_id).order_by('-block_number').first()

    # Được gọi bởi: public_views.ca_crl_pem
    @staticmethod
    def revoked_certificates():
        """Số sê-ri và ngày thu hồi của các chứng thư đã thu hồi."""
        return list(SignatureCertificate.objects.filter(revoked=True).values_list('serial_number', 'revoked_at'))

    # Được gọi bởi: public_views.health_check
    @staticmethod
    def ping():
        """Thử kết nối database."""
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
