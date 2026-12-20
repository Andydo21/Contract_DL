"""Đọc, ghi PostgreSQL cho việc đăng ký, duyệt và thu hồi khóa ký."""

from contract.contracts.models import ContractLedgerOperation, ContractSigningCredential, User


# Được gọi bởi: ledger_operations_service.credential_action, ledger_operations_service.credentials
def lock_owner(user):
    """Khóa dòng người dùng, để hai lần đăng ký cùng lúc không cùng được coi là khóa đầu tiên."""
    return User.objects.select_for_update().get(pk=user.pk)


# Được gọi bởi: ledger_operations_service.credentials
def get_or_create_contract_signing_credential_for_credentials(fingerprint, normalized, user):
    """Lấy khóa theo mã nhận diện, chưa có thì tạo mới cho người này."""
    return ContractSigningCredential.objects.get_or_create(
        fingerprint=fingerprint,
        defaults={"owner": user, "company_id": user.company_id, "public_key_pem": normalized},
    )


# Được gọi bởi: ledger_operations_service.credential_action
def get_contract_signing_credential_for_credential_action(key_id):
    """Lấy và khóa dòng khóa ký để duyệt hoặc thu hồi."""
    return ContractSigningCredential.objects.select_for_update().get(pk=key_id)


# Được gọi bởi: ledger_operations_service.credential_action, ledger_operations_service.credentials,
#   ledger_operations_service.replace_old_keys
def save_record_for_credential_action(key):
    """Lưu khóa sau khi đổi trạng thái."""
    return key.save()


# Được gọi bởi: ledger_operations_service.approved_by_rule,
#   ledger_operations_service.replace_old_keys
def other_credentials(key):
    """Các khóa khác của cùng chủ."""
    return list(
        ContractSigningCredential.objects.filter(owner_id=key.owner_id).exclude(pk=key.pk)
    )


# Được gọi bởi: ledger_operations_service.replace_old_keys
def has_unwritten_signatures(keys):
    """Có chữ ký nào của các khóa này còn đang chờ ghi lên Fabric không."""
    return (
        ContractLedgerOperation.objects.filter(credential__in=keys, accepted_at__isnull=False)
        .exclude(state__in=["CONFIRMED", "REJECTED"])
        .exists()
    )


# Được gọi bởi: ledger_operations_service.credentials
def system_approver():
    """Tài khoản "Hệ thống tự duyệt", ghi là người duyệt khi khóa được duyệt tự động.

    Không ai đăng nhập được tài khoản này."""
    account, created = User.objects.get_or_create(
        username="he_thong_tu_duyet",
        is_active=False,
        company=None,
        defaults={"first_name": "Hệ thống tự duyệt", "status": "SYSTEM"},
    )
    if created:
        account.set_unusable_password()
        account.save()
    return account
