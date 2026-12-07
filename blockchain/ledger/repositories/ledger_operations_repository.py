"""Database operations for ledger operations."""
from contract.contracts.models import ContractSigningCredential, ContractLedgerOperation, User

def get_or_create_contract_signing_credential_for_credentials(fingerprint, normalized, user):
    return ContractSigningCredential.objects.get_or_create(fingerprint=fingerprint, defaults={'owner': user, 'company_id': user.company_id, 'public_key_pem': normalized})

def lock_owner(user):
    """One key registration of a user at a time, so that two requests cannot both be the first key."""
    return User.objects.select_for_update().get(pk=user.pk)


def other_credentials(key):
    return list(ContractSigningCredential.objects.filter(owner_id=key.owner_id).exclude(pk=key.pk))


def has_unwritten_signatures(keys):
    return ContractLedgerOperation.objects.filter(credential__in=keys, accepted_at__isnull=False).exclude(state__in=['CONFIRMED', 'REJECTED']).exists()


def system_approver():
    """The account recorded as the approver of keys approved by the rule instead of by a person; nobody can log in to it."""
    account, created = User.objects.get_or_create(username='he_thong_tu_duyet', is_active=False, company=None,
                                                  defaults={'first_name': 'Hệ thống tự duyệt', 'status': 'SYSTEM'})
    if created:
        account.set_unusable_password()
        account.save()
    return account


def get_contract_signing_credential_for_credential_action(key_id):
    return ContractSigningCredential.objects.select_for_update().get(pk=key_id)

def save_record_for_credential_action(key):
    return key.save()

def get_contract_ledger_operation_for_operation_action(op):
    return ContractLedgerOperation.objects.select_for_update().get(pk=op.pk)

def save_record_for_operation_action(op):
    return op.save()
