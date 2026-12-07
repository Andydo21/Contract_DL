from blockchain.ledger.repositories import ledger_api_repository
from blockchain.ledger.repositories import ledger_workflow_repository
from blockchain.ledger.repositories import ledger_operations_repository as workflow_repository
import hashlib
import json
from django.core.exceptions import PermissionDenied, ObjectDoesNotExist
from django.db import transaction
from django.utils import timezone
from blockchain.ledger.services import ledger_service as ledger
from contract.core.services.results import ServiceResult
from blockchain.ledger.repositories.ledger_api_repository import version_for

def serialize(op):
    return {'id': str(op.pk), 'kind': op.kind, 'state': op.state, 'version_id': op.version_id, 'actor': op.actor.username, 'manifest': op.manifest, 'signature': op.signature_base64, 'credential_id': op.credential_id, 'attempts': op.attempts, 'last_error': op.last_error, 'tx_id': op.tx_id, 'block_number': op.block_number, 'block_hash': op.block_hash, 'accepted': bool(op.accepted_at), 'workflow_synced': op.workflow_synced, 'created_at': op.created_at.isoformat()}

def workspace(user, query):
    """The signing keys of the user; with version_id (opened from a workflow), also signing and
    verifying that version; with push, signing it submits it to the workflow."""
    version_id, step_id = query.get('version_id', ''), query.get('step_id', '')
    selected = ledger_api_repository.workspace_version(user, version_id) if version_id.isdigit() else None
    return ServiceResult({'selected': selected, 'step_id': int(step_id) if step_id.isdigit() else 0, 'push': query.get('push') == '1' and ledger.manager(user), 'reject': query.get('reject') == '1' and ledger.manager(user), 'can_manage': ledger.manager(user), 'can_sign': ledger.allowed(user, 'ledger.sign')}, template='ledger/ledger.html')

def approved_by_rule(user, key, data):
    """A key needs no manager when it is the user's first and the login password is given again, or when a key the user
    already has in use signs it. Otherwise (the old key is lost or revoked) it waits for a manager."""
    others = workflow_repository.other_credentials(key)
    if not others:
        password = data.get('password')
        if password and not user.check_password(password):
            raise ValueError('Sai mật khẩu đăng nhập.')
        return bool(password)
    signature = data.get('old_signature')
    if not signature:
        return False
    if not any(old.status == 'ACTIVE' and old.company_id == user.company_id
               and ledger.verify_signature(old.public_key_pem, signature, 'contract-key-rotation-v1:' + key.fingerprint) for old in others):
        raise ValueError('Chữ ký xác nhận không thuộc khóa đang dùng của bạn.')
    return True

def replace_old_keys(user, key):
    """One key in use per person: a key that comes into use revokes the owner's others. Their rows stay, because the
    signatures already made are verified with them. Answers the revoked keys that were in use."""
    old_keys = [old for old in workflow_repository.other_credentials(key) if old.status != 'REVOKED']
    in_use = [old for old in old_keys if old.status == 'ACTIVE']
    if workflow_repository.has_unwritten_signatures(in_use):  # the ledger would refuse them once the key is revoked
        raise ValueError('Khóa cũ còn chữ ký đang chờ ghi lên ledger. Hãy thử lại khi ghi xong, hoặc thu hồi khóa cũ trước.')
    for old in old_keys:
        old.status, old.revoked_at = ('REVOKED', timezone.now())
        workflow_repository.save_record_for_credential_action(old)
        ledger.audit(user, 'SIGNING_KEY_REPLACED', str(old.pk))
    return in_use

def credentials(user, method, data):
    if method == 'GET':
        keys = ledger_api_repository.credentials_for(user, ledger.manager(user))
        return ServiceResult({'keys': [{'id': k.pk, 'owner': k.owner.username, 'owner_id': k.owner_id, 'fingerprint': k.fingerprint, 'status': k.status, 'public_key_pem': k.public_key_pem, 'approved_by': k.approved_by_id, 'approved_by_name': (k.approved_by.first_name or k.approved_by.username) if k.approved_by_id else None, 'revoked_on_ledger': bool(k.revocation_tx_id), 'can_approve': ledger.manager(user) and k.owner_id != user.pk and (k.status == 'PENDING')} for k in keys]})
    if not user.company_id or not ledger.allowed(user, 'ledger.sign'):
        raise PermissionDenied('Cần quyền ký và công ty để đăng ký public key.')
    _, normalized, fingerprint = ledger.public_key(data['public_key_pem'])
    with transaction.atomic():
        workflow_repository.lock_owner(user)
        key, created = workflow_repository.get_or_create_contract_signing_credential_for_credentials(fingerprint, normalized, user)
        if key.owner_id != user.pk or key.company_id != user.company_id:
            raise PermissionDenied('Public key đã thuộc tài khoản khác.')
        if created:
            ledger.audit(user, 'SIGNING_KEY_REGISTERED', str(key.pk))
        approved = key.status == 'PENDING' and approved_by_rule(user, key, data)
        if approved:
            key.status, key.approved_by, key.approved_at = ('ACTIVE', workflow_repository.system_approver(), timezone.now())
            workflow_repository.save_record_for_credential_action(key)
            ledger.audit(user, 'SIGNING_KEY_AUTO_APPROVED', str(key.pk))
            replaced = replace_old_keys(user, key)
    if approved:
        from blockchain.ledger.services.ledger_book_service import record_credential
        for changed in [*replaced, key]:  # the old certificate is revoked before the new key gets its own
            record_credential(changed)
    return ServiceResult({'id': key.pk, 'status': key.status, 'fingerprint': key.fingerprint}, status=201 if created else 200)

def credential_action(key_id, user, data):
    with transaction.atomic():
        key = workflow_repository.get_contract_signing_credential_for_credential_action(key_id)
        if not user.is_superuser and key.company_id != user.company_id:
            raise ObjectDoesNotExist()
        action, was_in_use, replaced = data['action'], key.status == 'ACTIVE', []
        if action == 'approve':
            if not ledger.manager(user) or key.owner_id == user.pk:
                raise PermissionDenied('Người quản lý khác phải duyệt khóa.')
            if key.status != 'PENDING':
                raise ValueError('Chỉ duyệt khóa đang chờ.')
            workflow_repository.lock_owner(key.owner)
            key.status, key.approved_by, key.approved_at = ('ACTIVE', user, timezone.now())
            replaced = replace_old_keys(user, key)
        elif action == 'revoke':
            if key.owner_id != user.pk and (not ledger.manager(user)):
                raise PermissionDenied('Không có quyền thu hồi khóa.')
            key.status, key.revoked_at = ('REVOKED', timezone.now())
        else:
            raise ValueError('Action không hợp lệ.')
        workflow_repository.save_record_for_credential_action(key)
        ledger.audit(user, 'SIGNING_KEY_' + action.upper(), str(key.pk))
    # The user's certificate in the ledger book follows the key (after the transaction, so a slow service holds no lock).
    from blockchain.ledger.services.ledger_book_service import record_credential
    if action == 'approve' or was_in_use:  # a key that never came into use has no certificate to revoke
        for changed in [*replaced, key]:
            record_credential(changed)
    # A revocation is also written to Fabric, by the ledger worker (ledger.revoke_pending), so the chaincode refuses the key.
    return ServiceResult({'id': key.pk, 'status': key.status})

def operations(user, method, data, query):
    if method == 'GET':
        version = version_for(user, query['version_id']) if query.get('version_id') else None
        return ServiceResult({'operations': [serialize(op) for op in ledger_api_repository.operation_list(user, version)]})
    version = version_for(user, data['version_id'])
    kind = data.get('kind', 'SIGN')
    if kind not in {'SIGN', 'ANCHOR'}:
        raise ValueError('Kind không hợp lệ.')
    step_id = int(data.get('step_id') or 0)
    if step_id < 0:
        raise ValueError('Step ID không hợp lệ.')
    if kind == 'ANCHOR' and step_id:
        raise ValueError('Bước workflow cần chữ ký, không chỉ anchor.')
    decision = data.get('decision', 'APPROVED')
    if decision not in {'APPROVED', 'REJECTED'} or (kind == 'ANCHOR' and decision == 'REJECTED'):
        raise ValueError('Quyết định không hợp lệ.')
    rejection = str(data.get('comment') or '').strip()[:1000] if decision == 'REJECTED' else None
    op = ledger.prepare(user, version, kind, data.get('credential_id'), step_id, rejection)
    if kind == 'ANCHOR':
        op = ledger.accept(user, op.pk)
    return ServiceResult(serialize(op), status=200 if op.accepted_at else 201)

def workflow_steps(user, query):
    version = version_for(user, query['version_id'])
    steps = [{'id': row[0], 'name': row[1], 'status': row[2]} for row in ledger_workflow_repository.signature_steps(version) if ledger.manager(user) or not row[3] or row[3] == user.role_id]
    return ServiceResult({'steps': steps})

def operation_action(operation_id, user, data):
    op = ledger_api_repository.operation_for(user, operation_id)
    if data.get('action') == 'retry':
        if op.actor_id != user.pk and (not ledger.manager(user)):
            raise PermissionDenied('Không có quyền retry.')
        if op.state not in ('FAILED', 'REJECTED') or not op.accepted_at:
            raise ValueError('Chỉ retry yêu cầu đã gửi và thất bại.')
        with transaction.atomic():
            op = workflow_repository.get_contract_ledger_operation_for_operation_action(op)
            if op.state not in ('FAILED', 'REJECTED') or (op.lease_until and op.lease_until > timezone.now()):
                raise ValueError('Yêu cầu đang được xử lý.')
            op.state, op.attempts, op.next_attempt_at = ('PENDING', 0, timezone.now())
            workflow_repository.save_record_for_operation_action(op)
            ledger.audit(user, 'LEDGER_RETRY', str(op.id))
    else:
        if op.actor_id != user.pk:
            raise PermissionDenied('Chỉ người chuẩn bị yêu cầu được ký.')
        op = ledger.accept(user, op.pk, data.get('signature', ''))
    return ServiceResult(serialize(op))

def integrity(user, query):
    """Whether the stored file is still the one whose hash is on Fabric, for the badge on the contract page. The hash is read
    from Fabric itself: whoever can change the stored file may also change our database."""
    version = ledger_api_repository.workspace_version(user, query['version_id'])
    op = ledger_api_repository.first_evidence(version)
    if op is None:
        return ServiceResult({'state': 'pending' if ledger_api_repository.evidence_pending(version) else 'none'})
    try:
        current = ledger.snapshot(version)['document_hash']
    except ValueError:  # gone, or no longer decrypts because its bytes were changed
        return ServiceResult({'state': 'unreadable', 'block_number': op.block_number})
    try:
        record = ledger.gateway('/enterprise/operations/' + str(op.pk))
        manifest = json.loads(json.loads(record['payload'])['manifest'])
    except Exception:
        return ServiceResult({'state': 'unknown'})
    intact = manifest['version_id'] == version.pk and manifest['document_hash'] == current
    return ServiceResult({'state': 'intact' if intact else 'changed', 'block_number': record.get('block_number')})

def verify(user, data, form, uploads, content_type):
    version_id = form.get('version_id') if content_type.startswith('multipart/') else data['version_id']
    version = version_for(user, version_id)
    rows = ledger_api_repository.operation_list(user, version, accepted_only=True)
    uploaded = uploads.get('file')
    uploaded_hash = None
    if uploaded:
        h = hashlib.sha256()
        for chunk in uploaded.chunks():
            h.update(chunk)
        uploaded_hash = h.hexdigest()
    source_error = None
    try:
        current = ledger.snapshot(version)
    except ValueError as exc:
        current = None
        source_error = str(exc)
    results = []
    for op in rows:
        manifest = json.loads(op.manifest)
        file_id = form.get('file_id')
        expected = [f for f in manifest['files'] if not file_id or str(f['file_id']) == file_id]
        item = {'operation_id': str(op.pk), 'kind': op.kind, 'decision': manifest.get('decision'), 'comment': manifest.get('comment'), 'state': op.state, 'actor': op.actor.username, 'approved_by': op.credential.approved_by.username if op.credential_id and op.credential.approved_by_id else None, 'credential_fingerprint': op.credential.fingerprint if op.credential_id else None, 'confirmed_at': op.confirmed_at.isoformat() if op.confirmed_at else None, 'file_integrity': current['document_hash'] == manifest['document_hash'] if current else None, 'uploaded_file_matches': any((f['sha256'] == uploaded_hash for f in expected)) if uploaded else None, 'signature_valid': ledger.verify_signature(op.credential.public_key_pem, op.signature_base64, op.manifest) if op.kind == 'SIGN' else None, 'credential_currently_active': op.credential.status == 'ACTIVE' if op.credential_id else None, 'ledger_verified': None, 'tx_id': op.tx_id, 'block_number': op.block_number}
        try:
            record = ledger.gateway('/enterprise/operations/' + str(op.pk))
            item['ledger_verified'] = ledger.valid_receipt(op, record) and (not op.tx_id or record.get('tx_id') == op.tx_id)
            item['tx_id'], item['block_number'] = (record.get('tx_id'), record.get('block_number'))
        except Exception:
            item['ledger_error'] = 'Chưa đọc được bằng chứng ledger; không xác nhận blockchain.'
        results.append(item)
    ledger.audit(user, 'LEDGER_VERIFIED', str(version.pk))
    from blockchain.ledger.services.ledger_book_service import record_verification
    record_verification(user, version, results, uploaded_hash)
    return ServiceResult({'version_id': version.pk, 'uploaded_hash': uploaded_hash, 'source_error': source_error, 'results': results, 'trust_model': 'application_approved_RSA_key_not_qualified_CA_signature'})

