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


def workspace_version(user, version_id):
    """The version to sign or verify, with its state on the ledger. Laws are not signed."""
    qs = ContractVersion.objects.filter(contract__in=visible_contracts(user), contract__legal_document__isnull=True)
    if user.company_id:
        qs = qs.filter(contract__company_id=user.company_id)
    version = qs.select_related('contract__company').get(pk=version_id)
    confirmed = ContractLedgerOperation.objects.filter(version=version, state='CONFIRMED').order_by('-confirmed_at')
    confirmed = confirmed.exclude(manifest__contains='"decision":"REJECTED"')  # a signed rejection does not make the version signed
    # Prefer SIGN over ANCHOR when both exist on the same version.
    info = confirmed.filter(kind='SIGN').first() or confirmed.first()
    if info is None:
        version.ledger_state, version.ledger_badge = 'none', 'Chưa ghi ledger'
    elif info.kind == 'SIGN':
        version.ledger_state, version.ledger_badge = 'signed', f'✓ Đã ký · Block #{info.block_number}'
    else:
        version.ledger_state, version.ledger_badge = 'anchored', f'✓ Đã ghi hash · Block #{info.block_number}'
    return version


def first_evidence(version):
    """The earliest hash of the version on Fabric: a later one may have been written after the file was changed."""
    return ContractLedgerOperation.objects.filter(version=version, state='CONFIRMED').order_by('confirmed_at').first()


def evidence_pending(version):
    return ContractLedgerOperation.objects.filter(version=version, accepted_at__isnull=False).exclude(state__in=['CONFIRMED', 'REJECTED']).exists()


def submission_signed(user, version):
    """The user signed this version itself (not a workflow step) with a key that still stands."""
    return ContractLedgerOperation.objects.filter(version=version, actor=user, kind='SIGN', step_id=0, accepted_at__isnull=False,
                                                  credential__status='ACTIVE').exclude(state='REJECTED').exists()


def credentials_for(user, manager):
    from contract.contracts.models import ContractSigningCredential
    keys = ContractSigningCredential.objects.select_related('owner', 'approved_by').order_by('-pk')
    if not user.is_superuser:
        keys = keys.filter(company_id=user.company_id) if manager and user.company_id else keys.filter(owner=user)
    return list(keys)
