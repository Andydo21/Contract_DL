from contract.administration.repositories import administration_data_repository as data_repository
import os as _os
import requests as _req
from contract.core.services.access_service import is_admin
from contract.core.services.results import ServiceResult

def admin_stats(query):
    """GET → stats, service health checks, and recent audit logs."""
    import time
    total_users = data_repository.count_user_for_admin_stats()
    total_companies = data_repository.count_company_for_admin_stats()
    total_contracts = data_repository.count_contract_for_admin_stats()
    from django.conf import settings as _settings
    # The ledger is Fabric, reached through its gateway; the blockchain service keeps the ledger book.
    health_services = {'Fabric Gateway': getattr(_settings, 'FABRIC_GATEWAY_URL', 'http://fabric-gateway:5000').rstrip('/') + '/health',
                       'Blockchain Service (ledger book)': getattr(_settings, 'BLOCKCHAIN_SERVICE_URL', 'http://blockchain-service:8000').rstrip('/') + '/health/',
                       'Workflow Service': _os.environ.get('WORKFLOW_SERVICE_URL', 'http://localhost:8003'),
                       'AI Service': (getattr(_settings, 'AI_SERVICE_URL', '') or 'http://ai:8000') + '/internal/ai/qwen/'}
    health_results = {}
    for name, url in health_services.items():
        status = 'OFFLINE'
        latency = 0.0
        try:
            start_time = time.time()
            if name == 'MCP Server':
                r = _req.post(url, json={'jsonrpc': '2.0', 'method': 'ping', 'id': 1}, timeout=2)
            else:
                r = _req.get(url, timeout=2)
            latency = round((time.time() - start_time) * 1000, 1)
            if r.status_code < 500:
                status = 'ONLINE'
        except Exception:
            status = 'OFFLINE'
        health_results[name] = {'status': status, 'latency': latency, 'url': url}
    try:
        page = int(query.get('page', 1))
    except ValueError:
        page = 1
    limit = 10
    offset = (page - 1) * limit
    total_logs = data_repository.count_audit_log_for_admin_stats()
    logs = data_repository.order_by_audit_log_for_admin_stats()[offset:offset + limit]
    logs_data = []
    for l in logs:
        logs_data.append({'id': l.id, 'user': l.user.username if l.user else 'System', 'action': l.action, 'contract_code': l.contract.contract_code if l.contract else None, 'ip_address': l.ip_address or 'N/A', 'payload': l.payload, 'created_at': l.created_at.strftime('%Y-%m-%d %H:%M:%S')})
    users = data_repository.order_by_user_for_admin_stats()
    users_data = []
    for u in users:
        users_data.append({'id': u.id, 'username': u.username, 'email': u.email,
                           'company_id': u.company_id, 'company_name': u.company.company_name if u.company else 'N/A',
                           'role_id': u.role_id, 'role_name': u.role.role_name if u.role else 'Staff',
                           'status': u.status, 'is_active': u.is_active, 'is_staff': u.is_staff,
                           'is_superuser': u.is_superuser, 'block_number': u.sign_block, 'tx_hash': u.sign_tx})
    return ServiceResult({'stats': {'total_users': total_users, 'total_companies': total_companies, 'total_contracts': total_contracts}, 'health': health_results, 'logs': logs_data, 'logs_pagination': {'page': page, 'total_logs': total_logs, 'limit': limit, 'total_pages': (total_logs + limit - 1) // limit if total_logs > 0 else 1}, 'users': users_data, 'skip_ocr': _os.environ.get('SKIP_OCR', 'False').lower() in ('true', '1', 'yes')})

def admin_export_logs_rows(query):
    """Return audit log rows filtered by optional ?q= for CSV export."""
    q = (query.get('q') or '').strip().lower()
    rows = []
    for l in data_repository.order_by_audit_log_for_admin_stats()[:2000]:
        user_name = l.user.username if l.user else 'System'
        code = l.contract.contract_code if l.contract else ''
        ip = l.ip_address or ''
        payload = l.payload or ''
        if q and q not in f'{user_name} {l.action} {code} {ip}'.lower():
            continue
        rows.append([l.id, l.created_at.strftime('%Y-%m-%d %H:%M:%S'), user_name, l.action, code, ip, payload])
    return rows


def admin_create_user(user, data):
    """POST -> Create a new user account from the admin dashboard."""
    from contract.contracts.models import User
    data = data if isinstance(data, dict) else {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    email = (data.get('email') or '').strip()
    if not username or not password:
        return ServiceResult({'error': 'Cần nhập tên đăng nhập và mật khẩu.'}, status=400)
    if data_repository.username_exists(username):
        return ServiceResult({'error': f'Tên đăng nhập "{username}" đã tồn tại.'}, status=400)
    company_id = data.get('company_id') or None
    if not user.is_superuser:
        company_id = user.company_id
    elif company_id and not data_repository.company_exists(company_id):
        return ServiceResult({'error': 'Doanh nghiệp không tồn tại.'}, status=400)
    role_id = data.get('role_id') or None
    if role_id and not data_repository.role_exists(role_id):
        return ServiceResult({'error': 'Vai trò không tồn tại.'}, status=400)
    is_active = bool(data.get('is_active', True))
    is_staff = bool(data.get('is_staff', False)) if user.is_superuser else False
    is_superuser = bool(data.get('is_superuser', False)) if user.is_superuser else False
    created = User(username=username, email=email, company_id=company_id, role_id=role_id,
                   is_active=is_active, is_staff=is_staff, is_superuser=is_superuser,
                   status='ACTIVE' if is_active else 'INACTIVE')
    created.set_password(password)
    created.save()
    return ServiceResult({'status': 'success', 'user_id': created.pk}, status=201)


def admin_update_user(user_id, user, data):
    """POST -> Update an existing user's email, company, role, active state, privileges, or password."""
    from contract.contracts.models import User
    data = data if isinstance(data, dict) else {}
    try:
        target = data_repository.get_user_for_admin_delete_user(user_id)
    except User.DoesNotExist:
        return ServiceResult({'error': 'Không tìm thấy người dùng.'}, status=404)
    if not user.is_superuser and target.company_id != user.company_id:
        return ServiceResult({'error': 'Không tìm thấy người dùng.'}, status=404)
    if 'email' in data:
        target.email = (data.get('email') or '').strip()
    if 'company_id' in data and user.is_superuser:
        cid = data.get('company_id') or None
        if cid and not data_repository.company_exists(cid):
            return ServiceResult({'error': 'Doanh nghiệp không tồn tại.'}, status=400)
        target.company_id = cid
    if 'role_id' in data:
        rid = data.get('role_id') or None
        if rid and not data_repository.role_exists(rid):
            return ServiceResult({'error': 'Vai trò không tồn tại.'}, status=400)
        target.role_id = rid
    if 'is_active' in data:
        active = bool(data.get('is_active'))
        if target.pk == user.pk and not active:
            return ServiceResult({'error': 'Không thể tự khóa tài khoản của chính mình.'}, status=400)
        target.is_active = active
        target.status = 'ACTIVE' if active else 'INACTIVE'
    if user.is_superuser:
        if 'is_staff' in data:
            target.is_staff = bool(data.get('is_staff'))
        if 'is_superuser' in data:
            su = bool(data.get('is_superuser'))
            if target.pk == user.pk and not su:
                return ServiceResult({'error': 'Không thể tự gỡ quyền quản trị của chính mình.'}, status=400)
            target.is_superuser = su
    password = data.get('password') or ''
    if password:
        target.set_password(password)
    target.save()
    return ServiceResult({'status': 'success', 'user_id': target.pk})


def admin_delete_user(user_id, user):
    if user.pk == user_id:
        return ServiceResult({'error': 'Cannot delete your own account'}, status=400)
    'POST -> Delete a user from the local database.'
    from contract.contracts.models import User
    try:
        target = data_repository.get_user_for_admin_delete_user(user_id)
        if not user.is_superuser and target.company_id != user.company_id:
            raise User.DoesNotExist  # another company's account: answered as not found
        if is_admin(target) and not is_admin(user):
            return ServiceResult({'error': 'Chỉ quản trị viên được xóa tài khoản quản trị.'}, status=403)
        data_repository.delete_user_for_admin_delete_user(target)
        return ServiceResult({'status': 'success', 'deleted_id': user_id})
    except User.DoesNotExist:
        return ServiceResult({'error': 'User not found'}, status=404)
    except Exception as e:
        return ServiceResult({'error': str(e)}, status=500)

def admin_retry_user(user_id, user, data, authorization_headers):
    """POST -> Issue the blockchain certificate of a user left in ERROR or waiting since sign-up, then activate the user."""
    from contract.contracts.models import User
    try:
        target = data_repository.get_user_for_admin_delete_user(user_id)
        if not user.is_superuser and target.company_id != user.company_id:
            raise User.DoesNotExist  # another company's account: answered as not found
        approver, user = user, target
        if not user.company or not user.role:
            return ServiceResult({'error': 'User missing company or role'}, status=400)
        # Issue the certificate the registration could not get from the blockchain service.
        from blockchain.ledger.services.ledger_book_service import register_user as issue_certificate, LedgerBookError
        try:
            certificate = issue_certificate(user, user.company, user.role)
        except LedgerBookError as e:
            return ServiceResult({'error': f'Blockchain service: {str(e)}'}, status=502)
        waited = not user.is_active and user.status == 'PENDING'  # a self-registered manager waiting for approval
        user.is_active = user.is_active or waited
        user.status = 'ACTIVE'
        data_repository.save_user_for_admin_retry_user(user)
        if waited:  # approving the account approves the key made at sign-up
            from blockchain.ledger.services.ledger_operations_service import credential_action
            for key_id in data_repository.waiting_keys_for_admin_retry_user(user):
                credential_action(key_id, approver, {'action': 'approve'})
        return ServiceResult({'status': 'success', 'user_id': user.id, 'certificate_serial': certificate.get('serial_number')})
    except User.DoesNotExist:
        return ServiceResult({'error': 'User not found'}, status=404)
    except Exception as e:
        return ServiceResult({'error': str(e)}, status=500)

def admin_toggle_ocr(user, method, data, metadata):
    """GET or POST → view or toggle dynamic OCR engine setting."""
    if method == 'GET':
        skip_ocr = _os.environ.get('SKIP_OCR', 'False').lower() in ('true', '1', 'yes')
        return ServiceResult({'skip_ocr': skip_ocr})
    elif method == 'POST':
        try:
            skip_ocr = data.get('skip_ocr', True)
            if isinstance(skip_ocr, str):  # form posts send 'true' / 'false' as text
                skip_ocr = skip_ocr.strip().lower() in ('true', '1', 'yes', 'on')
            skip_ocr = bool(skip_ocr)
            _os.environ['SKIP_OCR'] = 'True' if skip_ocr else 'False'
            data_repository.create_audit_log_for_admin_toggle_ocr(metadata, skip_ocr, user)
            return ServiceResult({'status': 'success', 'skip_ocr': skip_ocr})
        except Exception as e:
            return ServiceResult({'error': str(e)}, status=500)
    return ServiceResult({'error': 'Method not allowed'}, status=405)


def _may_switch_legal(user, document):
    """Public law is shared by every company, so only the system administrator switches it; a manager switches the
    legal texts of the manager's own company."""
    return user.is_superuser or (not document.public and bool(user.company_id)
                                 and document.contract.company_id == user.company_id)


def _legal_row(user, document):
    from ai.legal_ai.repositories import knowledge_repository
    from ai.ai_extract.repositories import layout_repository
    version = document.contract.latest_version if document.contract_id else None
    run = layout_repository.latest_run(version) if version else None
    completed = layout_repository.latest_run(version, completed=True) if version else None
    return {'id': document.pk, 'number': document.number, 'title': document.title, 'doc_type': document.doc_type,
            'status': document.status, 'off': document.status == document.REPEALED,
            'applied': knowledge_repository.legal_applied(document), 'public': document.public,
            'effective_on': document.effective_on.isoformat() if document.effective_on else None,
            'contract_id': document.contract_id, 'can_switch': _may_switch_legal(user, document),
            'extraction_status': run.status if run else 'NONE',
            'extraction_at': (run.completed_at or run.started_at).strftime('%d/%m %H:%M') if run else None,
            'has_completed_run': completed is not None}


def admin_legal_documents(user):
    """GET -> the legal texts of the knowledge base, with whether search and risk analysis read each one now."""
    from ai.legal_ai.repositories import knowledge_repository
    return ServiceResult({'documents': [_legal_row(user, d) for d in knowledge_repository.legal_documents_for_admin(user)]})


def admin_switch_legal(document_id, user, data, metadata):
    """POST {on: true|false} -> turn a legal text on or off. Off, it stays in store but is never read as law; on, it
    gets back the status it had. Later searches and analyses follow at once; earlier results stay as they are."""
    from ai.legal_ai.repositories import knowledge_repository
    on = data.get('on')
    if isinstance(on, str):
        on = on.strip().lower() in ('true', '1', 'yes', 'on')
    if not isinstance(on, bool):
        return ServiceResult({'error': 'Cần trường "on" (true hoặc false).'}, status=400)
    document = knowledge_repository.legal_document_by_id(document_id)
    visible = document is not None and (user.is_superuser or document.public
                                        or (bool(user.company_id) and document.contract.company_id == user.company_id))
    if not visible:
        return ServiceResult({'error': 'Không tìm thấy văn bản.'}, status=404)
    if not _may_switch_legal(user, document):
        return ServiceResult({'error': 'Chỉ quản trị hệ thống được bật / tắt văn bản pháp luật dùng chung.'}, status=403)
    changed = knowledge_repository.switch_legal(document, on)
    if changed:
        data_repository.create_audit_log_for_admin_switch_legal(metadata, document, user)
    return ServiceResult({'status': 'success', 'changed': changed, 'document': _legal_row(user, document)})


def _parse_legal_fields(data, *, user, existing=None):
    from datetime import date
    from ai.ai_extract.models import LegalDocument
    from contract.contracts.services.legal_mark_service import STATUSES
    number = ' '.join(str(data.get('number') or '').split())[:120]
    title = ' '.join(str(data.get('title') or '').split())
    if not number or not title:
        return None, ServiceResult({'error': 'Cần nhập Số hiệu và Tên văn bản.'}, status=400)
    doc_type = ' '.join(str(data.get('doc_type') or '').split())[:60] or (existing.doc_type if existing else 'Luật')
    status = data.get('status') or (existing.status if existing else LegalDocument.FULLY_IN_FORCE)
    if status not in STATUSES:
        return None, ServiceResult({'error': f'Tình trạng không hợp lệ: {status}'}, status=400)
    effective_on = None
    raw_date = str(data.get('effective_on') or '').strip()
    if raw_date:
        try:
            effective_on = date.fromisoformat(raw_date)
        except ValueError:
            return None, ServiceResult({'error': 'Ngày hiệu lực không hợp lệ (YYYY-MM-DD).'}, status=400)
    if status == LegalDocument.NOT_YET_IN_FORCE and effective_on is None:
        return None, ServiceResult({'error': 'Văn bản chưa có hiệu lực cần ngày hiệu lực.'}, status=400)
    public = existing.public if existing else False
    if user.is_superuser and 'public' in data:
        raw_pub = data.get('public')
        public = raw_pub.strip().lower() in ('true', '1', 'yes', 'on') if isinstance(raw_pub, str) else bool(raw_pub)
    return dict(number=number, title=title, doc_type=doc_type, status=status,
                effective_on=effective_on, public=public), None


def admin_create_legal(user, data, uploads):
    """POST multipart -> upload a legal document file, register LegalDocument, and queue extraction."""
    import uuid
    from ai.legal_ai.repositories import knowledge_repository
    from ai.ai_extract.services.bulk_service import extract_after_upload
    from contract.contracts.services.contract_service import ContractService
    from contract.contracts.services.page_images_service import PageImagesError, document_upload
    fields, error = _parse_legal_fields(data, user=user)
    if error:
        return error
    try:
        file_obj = document_upload(uploads)
    except PageImagesError as err:
        return ServiceResult({'error': str(err)}, status=400)
    if not file_obj:
        return ServiceResult({'error': 'Cần chọn tệp văn bản (PDF hoặc DOCX).'}, status=400)
    code = f"LAW-{uuid.uuid4().hex[:10].upper()}"
    contract = ContractService().create_and_analyze_contract(
        code=code, title=fields['title'], contract_type=fields['doc_type'],
        start_date=fields['effective_on'], end_date=None, contract_value='0.00',
        file_obj=file_obj, raw_content=None, company=getattr(user, 'company', None))
    document = knowledge_repository.mark_legal(contract, **fields)
    job = extract_after_upload(user, contract.pk)
    return ServiceResult({'status': 'success', 'document': _legal_row(user, document),
                          'extraction_job_id': job['id'] if job else None}, status=201)


def admin_update_legal(document_id, user, data, uploads=None):
    """POST JSON or multipart -> edit metadata of an existing legal document, optionally replacing its file."""
    from ai.legal_ai.repositories import knowledge_repository
    from ai.ai_extract.services.bulk_service import extract_after_upload
    from contract.contracts.services.contract_service import ContractService
    from contract.contracts.services.page_images_service import PageImagesError, document_upload
    document = knowledge_repository.legal_document_by_id(document_id)
    if document is None:
        return ServiceResult({'error': 'Không tìm thấy văn bản.'}, status=404)
    if not _may_switch_legal(user, document):
        return ServiceResult({'error': 'Bạn không có quyền sửa văn bản pháp luật này.'}, status=403)
    fields, error = _parse_legal_fields(data, user=user, existing=document)
    if error:
        return error
    file_obj = None
    if uploads:
        try:
            file_obj = document_upload(uploads)
        except PageImagesError as err:
            return ServiceResult({'error': str(err)}, status=400)
    document = knowledge_repository.update_legal(document, **fields)
    if document.contract.title != fields['title']:
        document.contract.title = fields['title']
        document.contract.save(update_fields=['title'])
    job = None
    if file_obj:
        ContractService().create_new_version(
            document.contract_id, file_obj=file_obj, change_summary='Cập nhật tệp văn bản pháp luật')
        job = extract_after_upload(user, document.contract_id)
    return ServiceResult({'status': 'success', 'document': _legal_row(user, document),
                          'extraction_job_id': job['id'] if job else None})


def admin_delete_legal(document_id, user):
    """DELETE -> remove a legal document along with its contract, files, graph and vectors."""
    from ai.legal_ai.repositories import knowledge_repository
    from contract.contracts.services.contract_operations_service import delete_contract
    document = knowledge_repository.legal_document_by_id(document_id)
    if document is None:
        return ServiceResult({'error': 'Không tìm thấy văn bản.'}, status=404)
    if not _may_switch_legal(user, document):
        return ServiceResult({'error': 'Bạn không có quyền xoá văn bản pháp luật này.'}, status=403)
    return delete_contract(document.contract_id, user)


def _tag_row(tag):
    count = getattr(tag, 'contract_count', None)
    return {'id': tag.pk, 'name': tag.tag_name,
            'contract_count': count if count is not None else tag.contracts.count()}


def _clean_tag_name(data, *, exclude_id=None):
    raw = data.get('name') if isinstance(data, dict) else ''
    name = ' '.join(str(raw or '').split())
    if not name:
        return None, ServiceResult({'error': 'Cần nhập tên tag.'}, status=400)
    if len(name) > 100:
        return None, ServiceResult({'error': 'Tên tag tối đa 100 ký tự.'}, status=400)
    if data_repository.tag_name_exists(name, exclude_id=exclude_id):
        return None, ServiceResult({'error': f'Tag "{name}" đã tồn tại.'}, status=400)
    return name, None


def admin_tags():
    return ServiceResult({'tags': [_tag_row(t) for t in data_repository.list_tags()]})


def admin_create_tag(data):
    name, error = _clean_tag_name(data)
    if error:
        return error
    tag = data_repository.create_tag(name)
    return ServiceResult({'status': 'success', 'tag': _tag_row(tag)}, status=201)


def admin_update_tag(tag_id, data):
    tag = data_repository.get_tag(tag_id)
    if tag is None:
        return ServiceResult({'error': 'Không tìm thấy tag.'}, status=404)
    name, error = _clean_tag_name(data, exclude_id=tag.pk)
    if error:
        return error
    tag = data_repository.update_tag(tag, name)
    return ServiceResult({'status': 'success', 'tag': _tag_row(tag)})


def admin_delete_tag(tag_id):
    tag = data_repository.get_tag(tag_id)
    if tag is None:
        return ServiceResult({'error': 'Không tìm thấy tag.'}, status=404)
    data_repository.delete_tag(tag)
    return ServiceResult({'status': 'success'})
