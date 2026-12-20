from django.db import models


# Được gọi bởi: DigitalSignature, book_repository.BookRepository.create_certificate,
#   book_repository.BookRepository.current_certificate,
#   book_repository.BookRepository.revoked_certificates
class SignatureCertificate(models.Model):
    """Chứng thư của người dùng, gắn với khóa ký."""
    user_id = models.BigIntegerField(verbose_name="User ID", db_index=True)
    serial_number = models.CharField(max_length=255, unique=True, verbose_name="Serial Number")
    issuer = models.CharField(max_length=255, verbose_name="Issuer")
    valid_from = models.DateTimeField(verbose_name="Valid From")
    valid_to = models.DateTimeField(verbose_name="Valid To")
    status = models.CharField(max_length=50, default='ACTIVE', verbose_name="Status")
    certificate_pem = models.TextField(blank=True, null=True, verbose_name="Certificate PEM")
    public_key = models.TextField(blank=True, null=True, verbose_name="Public Key")
    signature_algorithm = models.CharField(max_length=50, default="SHA256withRSA", verbose_name="Signature Algorithm")
    revoked = models.BooleanField(default=False, verbose_name="Revoked")
    revoked_at = models.DateTimeField(blank=True, null=True, verbose_name="Revoked At")

    class Meta:
        verbose_name = 'Signature Certificate'
        verbose_name_plural = 'Signature Certificates'

    def __str__(self):
        return f"Certificate {self.serial_number} for user {self.user_id}"


# Được gọi bởi: BlockchainTransaction, DigitalSignature,
#   book_repository.BookRepository.create_proof, book_repository.BookRepository.lock_proof
class HashProof(models.Model):
    """Mã băm của một phiên bản hợp đồng đã ghi lên Fabric."""
    version_id = models.BigIntegerField(unique=True, verbose_name="Version ID")
    hash_algorithm = models.CharField(max_length=50, default='SHA-256', verbose_name="Hash Algorithm")
    document_hash = models.CharField(max_length=64, verbose_name="Document Hash")
    generated_at = models.DateTimeField(auto_now_add=True, verbose_name="Generated At")
    hash_version = models.IntegerField(default=1, verbose_name="Hash Version")
    previous_hash = models.CharField(max_length=64, blank=True, null=True, verbose_name="Previous Hash")
    merkle_root = models.CharField(max_length=64, blank=True, null=True, verbose_name="Merkle Root")
    verified = models.BooleanField(default=False, verbose_name="Verified")
    verified_at = models.DateTimeField(blank=True, null=True, verbose_name="Verified At")

    class Meta:
        verbose_name = 'Hash Proof'
        verbose_name_plural = 'Hash Proofs'

    def __str__(self):
        return f"Hash Proof ({self.hash_algorithm}) - v{self.version_id}"


# Được gọi bởi: BlockchainAudit, book_repository.BookRepository.create_transaction,
#   book_repository.BookRepository.latest_transaction_for_version,
#   book_repository.BookRepository.transaction_by_hash
class BlockchainTransaction(models.Model):
    """Giao dịch Fabric đã xác nhận."""
    proof = models.ForeignKey(HashProof, on_delete=models.CASCADE, null=True, blank=True, related_name='transactions', verbose_name="Hash Proof")
    tx_hash = models.CharField(max_length=255, unique=True, verbose_name="Transaction Hash")
    block_hash = models.CharField(max_length=255, blank=True, null=True, verbose_name="Block Hash")
    block_number = models.BigIntegerField(blank=True, null=True, verbose_name="Block Number")
    status = models.CharField(max_length=50, default='PENDING', verbose_name="Status")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created At")
    tx_type = models.CharField(max_length=50, default="INVOKE", verbose_name="Transaction Type")
    sender = models.CharField(max_length=255, blank=True, null=True, verbose_name="Sender")
    endorser = models.CharField(max_length=255, blank=True, null=True, verbose_name="Endorser")
    channel_name = models.CharField(max_length=100, default="contracts-channel", verbose_name="Channel Name")
    chaincode_name = models.CharField(max_length=100, default="contract_verify", verbose_name="Chaincode Name")
    fabric_tx_id = models.CharField(max_length=255, blank=True, null=True, verbose_name="Fabric Transaction ID")

    class Meta:
        verbose_name = 'Blockchain Transaction'
        verbose_name_plural = 'Blockchain Transactions'

    def __str__(self):
        return f"Tx: {self.tx_hash[:10]}... ({self.status})"


# Được gọi bởi: book_repository.BookRepository.create_audit
class BlockchainAudit(models.Model):
    """Nhật ký: ghi ledger, kiểm chứng, cấp chứng thư."""
    # Empty for an event that is not a ledger transaction (a user's registration and certificate).
    transaction = models.ForeignKey(BlockchainTransaction, on_delete=models.CASCADE, null=True, blank=True, related_name='audits', verbose_name="Blockchain Transaction")
    user_id = models.BigIntegerField(null=True, blank=True, verbose_name="User ID")
    company_id = models.BigIntegerField(null=True, blank=True, verbose_name="Company ID")
    action = models.CharField(max_length=100, default="Hash Generated", verbose_name="Action")
    resource = models.CharField(max_length=255, default="UNKNOWN", verbose_name="Resource")
    after_state = models.TextField(blank=True, null=True, verbose_name="After State")
    status = models.CharField(max_length=50, default="SUCCESS", verbose_name="Status")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created At")

    class Meta:
        verbose_name = 'Blockchain Audit'
        verbose_name_plural = 'Blockchain Audits'

    def __str__(self):
        tx_part = self.transaction.tx_hash[:8] if self.transaction else 'none'
        return f"Audit for Tx {tx_part} - {self.action}"


# Được gọi bởi: book_repository.BookRepository.create_signature
class DigitalSignature(models.Model):
    """Chữ ký của một người trên một mã băm."""
    certificate = models.ForeignKey(SignatureCertificate, on_delete=models.CASCADE, related_name='signatures', verbose_name="Certificate")
    hashproof = models.ForeignKey(HashProof, on_delete=models.CASCADE, related_name='signatures', verbose_name="Hash Proof")
    signature = models.TextField(verbose_name="Signature Value")
    algorithm = models.CharField(max_length=50, default="SHA256withRSA", verbose_name="Signing Algorithm")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Created At")
    verified = models.BooleanField(default=False, verbose_name="Verified")
    verified_at = models.DateTimeField(blank=True, null=True, verbose_name="Verified At")
    tx_hash = models.CharField(max_length=255, blank=True, null=True, verbose_name="Transaction Hash")
    block_number = models.BigIntegerField(blank=True, null=True, verbose_name="Block Number")
    block_hash = models.CharField(max_length=255, blank=True, null=True, verbose_name="Block Hash")

    class Meta:
        verbose_name = 'Digital Signature'
        verbose_name_plural = 'Digital Signatures'

    def __str__(self):
        return f"Sig by Cert {self.certificate.serial_number[:8]} for Proof {self.hashproof.id}"
