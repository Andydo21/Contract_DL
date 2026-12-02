"""Scoped ledger API reads, separate from transaction/outbox persistence."""
from contract.contracts.models import ContractVersion, ContractLedgerOperation
from ai.legal_ai.repositories.contract_repository import visible_contracts

def version_for(user, version_id):
    return ContractVersion.objects.select_related('contract').get(pk=version_id, contract__in=visible_contracts(user))

def operations_for(user):
    rows = ContractLedgerOperation.objects.filter(version__contract__in=visible_contracts(user))
    if not user.is_superuser:
        rows = rows.filter(company_id=user.company_id)
    return rows.select_related('credential__approved_by', 'actor', 'version__contract')


def operation_list(user, version=None, accepted_only=False):
    rows = operations_for(user)
    if version is not None:
        rows = rows.filter(version=version)
    if accepted_only:
        rows = rows.filter(accepted_at__isnull=False)
    return list(rows[:50])


def operation_for(user, operation_id):
    return operations_for(user).get(pk=operation_id)


def workspace_versions(user, version_id=None):
    qs = ContractVersion.objects.filter(
        contract__in=visible_contracts(user),
        contract__legal_document__isnull=True,
    )
    if user.company_id:
        qs = qs.filter(contract__company_id=user.company_id)
    versions = list(qs.select_related('contract__company').order_by('-created_at'))
    confirmed = {}
    for row in ContractLedgerOperation.objects.filter(version__in=versions, state='CONFIRMED').values('version_id', 'kind', 'block_number').order_by('confirmed_at'):
        prev = confirmed.get(row['version_id'])
        # Prefer SIGN over ANCHOR when both exist on the same version.
        if prev is None or row['kind'] == 'SIGN' or prev['kind'] != 'SIGN':
            confirmed[row['version_id']] = row
    for v in versions:
        info = confirmed.get(v.pk)
        if info and info['kind'] == 'SIGN':
            v.ledger_state = 'signed'
            v.ledger_badge = f"✓ Đã ký · Block #{info['block_number']}"
        elif info:
            v.ledger_state = 'anchored'
            v.ledger_badge = f"✓ Đã ghi hash · Block #{info['block_number']}"
        else:
            v.ledger_state = 'none'
            v.ledger_badge = 'Chưa ghi ledger'
    selected = next((v for v in versions if str(v.pk) == str(version_id)), versions[0] if versions else None)
    return versions, selected


def credentials_for(user, manager):
    from contract.contracts.models import ContractSigningCredential
    keys = ContractSigningCredential.objects.select_related('owner').all()
    if not user.is_superuser:
        keys = keys.filter(company_id=user.company_id) if manager and user.company_id else keys.filter(owner=user)
    return list(keys)
