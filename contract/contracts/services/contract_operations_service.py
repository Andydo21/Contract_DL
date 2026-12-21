from django.db import IntegrityError, transaction
from contract.contracts.repositories import contract_operations_data_repository as data_repository
from contract.contracts.services.contract_service import ContractService
from contract.core.services.results import ServiceResult
from contract.core.services.access_service import check_contract_permission as _check_contract_permission
from contract.core.services.access_service import contract_access_error, is_admin, is_manager
import logging
logger = logging.getLogger(__name__)
contract_service = ContractService()
# What the client sees when something unexpected fails; the details go to the log, never to the browser.
INTERNAL_ERROR = 'Đã có lỗi hệ thống. Hãy thử lại; nếu vẫn lỗi, báo quản trị viên.'

LAW_ADMIN_ONLY = 'Chỉ quản trị viên được tải lên hoặc thay đổi văn bản pháp luật.'

def _law_of_admin(contract, user):
    """Whether this is a legal text and the user is not an administrator: only administrators manage the law."""
    from ai.legal_ai.repositories.knowledge_repository import legal_document_for
    return not is_admin(user) and legal_document_for(contract) is not None

def summarize_choice(form):
    """The upload form's "summarize right away" checkbox; None when the field was not sent (use the default)."""
    value = form.get('summarize')
    return None if value is None else value.lower() in ('1', 'true', 'on', 'yes')

def contract_detail_page(contract_id, user, query):
    """Render Contract Detail standalone UI Page (contract_detail.html)."""
    from contract.contracts.models import Contract
    try:
        contract_obj = data_repository.get_contract_for_contract_detail(contract_id)
        if not _check_contract_permission(user, contract_obj):
            return ServiceResult({}, status=403, template='contracts/access_denied.html')
    except Contract.DoesNotExist:
        return ServiceResult({}, status=404, template='common/not_found.html')
    version_id = query.get('version_id')
    details = contract_service.get_contract_details(contract_id, version_id=version_id)
    if not details:
        return ServiceResult({}, status=404, template='common/not_found.html')
    return ServiceResult({'contract': details}, template='contracts/contract_detail.html')

EDITABLE_FIELDS = ('contract_code', 'title', 'contract_type', 'start_date', 'end_date', 'contract_value')

def _clean_contract_fields(data, contract):
    """The metadata a manager may change; status, company and versions have their own flows."""
    from datetime import date
    from decimal import Decimal, InvalidOperation
    unknown = sorted(set(data) - set(EDITABLE_FIELDS))
    if unknown:
        raise ValueError('Không sửa được các trường: ' + ', '.join(unknown))
    fields = {}
    for name in ('contract_code', 'title'):
        if name in data:
            value = str(data[name] or '').strip()
            if not value:
                raise ValueError('Mã hợp đồng và tiêu đề không được để trống.')
            limit = contract._meta.get_field(name).max_length
            if len(value) > limit:
                raise ValueError(f'{name} dài quá {limit} ký tự.')
            fields[name] = value
    if 'contract_type' in data:
        value = str(data['contract_type'] or '').strip()
        if len(value) > 100:
            raise ValueError('contract_type dài quá 100 ký tự.')
        fields['contract_type'] = value
    for name in ('start_date', 'end_date'):
        if name in data:
            value = data[name]
            if value in (None, ''):
                fields[name] = None
            else:
                try:
                    fields[name] = date.fromisoformat(str(value))
                except ValueError:
                    raise ValueError(f'{name} phải có dạng YYYY-MM-DD.')
    if 'contract_value' in data:
        value = data['contract_value']
        if value in (None, ''):
            fields['contract_value'] = None
        else:
            try:
                amount = Decimal(str(value))
            except InvalidOperation:
                raise ValueError('Giá trị hợp đồng phải là số.')
            if not amount.is_finite() or amount < 0:
                raise ValueError('Giá trị hợp đồng phải là số không âm.')
            column = contract._meta.get_field('contract_value')
            limit = Decimal(10) ** (column.max_digits - column.decimal_places)
            if amount < limit:
                amount = amount.quantize(Decimal('0.01'))
            if amount >= limit:  # also after rounding: 9999999999999999.999 rounds up to one digit too many
                raise ValueError(f'Giá trị hợp đồng quá lớn (tối đa {column.max_digits - column.decimal_places} chữ số phần nguyên).')
            fields['contract_value'] = amount
    start = fields.get('start_date', contract.start_date)
    end = fields.get('end_date', contract.end_date)
    if start and end and end < start:
        raise ValueError('Ngày kết thúc phải sau ngày bắt đầu.')
    return fields

def _managed_contract(contract_id, user):
    """The contract a manager of its company may change, or the error result to return."""
    from contract.contracts.models import Contract
    if not is_manager(user):
        return None, ServiceResult({'error': 'Permission Denied: Only Managers can change contracts.'}, status=403)
    try:
        contract = data_repository.get_contract_for_contract_detail(contract_id)
    except Contract.DoesNotExist:
        return None, ServiceResult({'error': 'Contract not found.'}, status=404)
    if not _check_contract_permission(user, contract):
        return None, ServiceResult({'error': 'Permission Denied: You do not have access to this contract.'}, status=403)
    if _law_of_admin(contract, user):
        return None, ServiceResult({'error': LAW_ADMIN_ONLY}, status=403)
    return contract, None

# Read from the document itself, never typed at upload: what the contract states about its value and term.
DOCUMENT_FIELDS = ('contract_type', 'start_date', 'end_date', 'contract_value')

def fields_from_document(file_obj, raw_content):
    """Type, dates and value the uploaded file (or pasted text) states, cleaned like an edit; {} when it says none
    or cannot be read (a scan without OCR, a damaged file). Read by rules, so the upload does not wait on a model."""
    from contract.contracts.models import Contract
    from ai.ai_extract.services.summary_service import read_suggestions
    try:
        if file_obj:
            data = file_obj.read()
            file_obj.seek(0)
            name = file_obj.name
        elif (raw_content or '').strip():
            data, name = raw_content.encode('utf-8'), 'contract.txt'
        else:
            return {}
        found = read_suggestions(name, data)
        return _clean_contract_fields({k: found[k] for k in DOCUMENT_FIELDS if found.get(k) not in (None, '')}, Contract())
    except Exception as error:  # the upload never fails because the document could not be read
        logger.info('Reading contract fields from the document failed: %s', error)
        return {}

def _refresh_from_document(user, contract, version, found):
    """A new version brings its own value and term: overwrite what the new document states, keep what it does not
    (a value the manager added because the document is silent). The type is the manager's classification and stays."""
    import json
    from contract.contracts.repositories.contract_repository import ContractRepository
    changed = {name: value for name, value in found.items()
               if name != 'contract_type' and value is not None and getattr(contract, name) != value}
    start, end = changed.get('start_date', contract.start_date), changed.get('end_date', contract.end_date)
    if start and end and end < start:  # the new pair would contradict itself with an old date: leave the dates alone
        changed.pop('start_date', None)
        changed.pop('end_date', None)
    if not changed:
        return
    diff = {name: [None if getattr(contract, name) is None else str(getattr(contract, name)), str(value)] for name, value in changed.items()}
    ContractRepository.update_contract(contract, changed)
    data_repository.log_contract_action(user, contract, f'Updated contract: đọc từ văn bản v{version.version_number}',
                                        json.dumps(diff, ensure_ascii=False))

TERM_FIELDS = ('start_date', 'end_date', 'contract_value')

def _save_confirmed_terms(user, contract, version, confirmed):
    """Value and term a manager confirmed while uploading a version; logged like an edit, only what changed."""
    import json
    from contract.contracts.repositories.contract_repository import ContractRepository
    changed = {name: value for name, value in confirmed.items() if getattr(contract, name) != value}
    if not changed:
        return
    diff = {name: [None if getattr(contract, name) is None else str(getattr(contract, name)),
                   None if value is None else str(value)] for name, value in changed.items()}
    ContractRepository.update_contract(contract, changed)
    data_repository.log_contract_action(user, contract, f'Updated contract: xác nhận khi tải v{version.version_number}',
                                        json.dumps(diff, ensure_ascii=False))

def update_contract(contract_id, user, data):
    """PATCH/PUT: change a contract's metadata (code, title, type, dates, value)."""
    import json
    from contract.contracts.repositories.contract_repository import ContractRepository
    contract, error = _managed_contract(contract_id, user)
    if error:
        return error
    fields = _clean_contract_fields(data or {}, contract)
    changed = {name: value for name, value in fields.items() if getattr(contract, name) != value}
    if not changed:
        return ServiceResult({'success': True, 'contract_id': contract.id, 'changed': []})
    diff = {name: [str(getattr(contract, name)) if getattr(contract, name) is not None else None, str(value) if value is not None else None]
            for name, value in changed.items()}
    # The change and its audit row are saved together or not at all.
    with transaction.atomic():
        try:
            with transaction.atomic():
                ContractRepository.update_contract(contract, changed)
        except IntegrityError:
            return ServiceResult({'error': f'Mã hợp đồng "{changed.get("contract_code")}" đã tồn tại. Hãy dùng mã khác.'}, status=400)
        data_repository.log_contract_action(user, contract, f'Updated contract: {contract.contract_code}', json.dumps(diff, ensure_ascii=False))
    return ServiceResult({'success': True, 'contract_id': contract.id, 'changed': sorted(changed),
                          'contract': contract_service.contract_summary(contract)})

def delete_contract(contract_id, user):
    """DELETE: soft delete. The contract leaves every listing; its versions, files, ledger and audit history stay."""
    from contract.contracts.repositories.contract_repository import ContractRepository
    contract, error = _managed_contract(contract_id, user)
    if error:
        return error
    if contract.status == 'ANALYZING':
        return ServiceResult({'error': 'Hợp đồng đang được phân tích. Hãy đợi phân tích xong rồi xóa.'}, status=409)
    from ai.ai_extract.services.bulk_service import waiting_contract
    if waiting_contract(contract.pk):  # the job would fail half-way on a contract it can no longer find
        return ServiceResult({'error': 'Hợp đồng đang được trích xuất hoặc đang chờ xử lý. Hãy đợi xong rồi xóa.'}, status=409)
    with transaction.atomic():
        ContractRepository.soft_delete_contract(contract, user)
        data_repository.log_contract_action(user, contract, f'Deleted contract: {contract.contract_code}')
    return ServiceResult({'success': True, 'contract_id': contract.id, 'deleted_at': contract.deleted_at.isoformat()})

def deleted_contracts(user):
    """GET: the trash. What managers of the company deleted and can bring back."""
    from contract.contracts.repositories.contract_repository import ContractRepository
    if not is_manager(user):
        return ServiceResult({'error': 'Permission Denied: Only Managers can see deleted contracts.'}, status=403)
    if not user.is_superuser and not user.company_id:
        return ServiceResult({'contracts': []})
    limit = 200
    rows = list(ContractRepository.deleted_contracts(None if user.is_superuser else user.company_id)[:limit + 1])
    truncated, rows = len(rows) > limit, rows[:limit]  # the newest deletions; the page says when more exist
    in_use = ContractRepository.codes_in_use(rows)
    return ServiceResult({'truncated': truncated, 'contracts': [dict(
        id=row.id, contract_code=row.contract_code, title=row.title, deleted_at=row.deleted_at.isoformat(),
        deleted_by=row.deleted_by.username if row.deleted_by else None,
        # Another contract took the code meanwhile: restoring needs a new one.
        code_taken=(row.company_id, row.contract_code) in in_use) for row in rows]})

def restore_contract(contract_id, user, data=None):
    """POST: bring a deleted contract back, under a new code when another contract uses its code now."""
    from contract.contracts.models import Contract
    from contract.contracts.repositories.contract_repository import ContractRepository
    if not is_manager(user):
        return ServiceResult({'error': 'Permission Denied: Only Managers can restore contracts.'}, status=403)
    contract = ContractRepository.deleted_contract(contract_id)
    if contract is None:
        return ServiceResult({'error': 'Không tìm thấy hợp đồng đã xóa.'}, status=404)
    if not _check_contract_permission(user, contract):
        return ServiceResult({'error': 'Permission Denied: You do not have access to this contract.'}, status=403)
    new_code = _clean_contract_fields({'contract_code': (data or {})['contract_code']}, contract)['contract_code'] \
        if (data or {}).get('contract_code') else contract.contract_code
    old_code = contract.contract_code
    try:
        with transaction.atomic():
            if new_code != old_code:
                ContractRepository.update_contract(contract, {'contract_code': new_code})
            restored, _ = ContractRepository.restore_contracts(Contract.all_objects.filter(pk=contract.pk))
            if not restored:
                raise IntegrityError('code in use')
            note = f' (mã cũ {old_code})' if new_code != old_code else ''
            data_repository.log_contract_action(user, contract, f'Restored contract: {new_code}{note}')
    except IntegrityError:
        return ServiceResult({'error': f'Mã "{new_code}" đang được hợp đồng khác dùng. Hãy nhập mã mới để khôi phục.',
                              'code_taken': True}, status=409)
    return ServiceResult({'success': True, 'contract_id': contract.id, 'contract_code': new_code})

HISTORY_LABELS = (('Created contract', 'Tạo hợp đồng'), ('Updated contract', 'Sửa thông tin'), ('Deleted contract', 'Xóa hợp đồng'),
                  ('Restored contract', 'Khôi phục hợp đồng'), ('Added version', 'Thêm phiên bản'),
                  ('PUSHED_TO_WORKFLOW', 'Đưa vào quy trình phê duyệt'), ('Triggered AI analysis', 'Chạy phân tích rủi ro'),
                  ('Submitted expert review', 'Gửi đánh giá chuyên gia'))
FIELD_LABELS = dict(contract_code='Mã hợp đồng', title='Tiêu đề', contract_type='Loại hợp đồng', start_date='Ngày bắt đầu',
                    end_date='Ngày kết thúc', contract_value='Giá trị')

def contract_history(contract_id, user):
    """GET: who changed what on a contract, newest first, for everyone who may open it."""
    import json
    access_error = contract_access_error(user, contract_id)
    if access_error:
        return access_error
    history = []
    for row in data_repository.contract_history_rows(contract_id):
        label = next((text for prefix, text in HISTORY_LABELS if row.action.startswith(prefix)), row.action)
        detail = row.action.split(': ', 1)[1] if ': ' in row.action and label != row.action else ''
        changes = []
        if row.action.startswith('Updated contract') and row.payload:
            try:  # only this payload is a diff; other rows may carry a raw request body, which is never shown
                changes = [dict(field=name, label=FIELD_LABELS.get(name, name), before=before, after=after)
                           for name, (before, after) in json.loads(row.payload).items()]
            except (ValueError, TypeError):
                changes = []
        history.append(dict(at=row.created_at.isoformat(), user=row.user.username if row.user else None, label=label,
                            detail=detail, changes=changes))
    return ServiceResult({'history': history})

def contract_detail(contract_id, user, method, query, data=None):
    """
    GET: Get full detail of a contract.
    PATCH/PUT: Change its metadata (managers only).
    DELETE: Soft delete it (managers only).
    """
    if method in ('PATCH', 'PUT'):
        return update_contract(contract_id, user, data)
    if method == 'DELETE':
        return delete_contract(contract_id, user)
    if method == 'GET':
        from contract.contracts.models import Contract
        try:
            contract_obj = data_repository.get_contract_for_contract_detail(contract_id)
            if not _check_contract_permission(user, contract_obj):
                return ServiceResult({'error': 'Permission Denied: You do not have access to this contract.'}, status=403)
        except Contract.DoesNotExist:
            return ServiceResult({'error': 'Contract not found.'}, status=404)
        version_id = query.get('version_id')
        details = contract_service.get_contract_details(contract_id, version_id=version_id)
        if not details:
            return ServiceResult({'error': 'Contract not found.'}, status=404)
        return ServiceResult(details)
    return ServiceResult({'error': 'Method not allowed.'}, status=405)


def _delete_blocker(contract):
    """Why the contract cannot be deleted right now, or None. Only ledger work the worker has not finished postpones a
    deletion; an extraction or analysis running in the background is cancelled for this contract instead."""
    if data_repository.ledger_in_flight_for_delete(contract):
        return 'Có giao dịch blockchain của hợp đồng đang được gửi/ghi sổ; hãy chờ worker hoàn tất rồi xoá.'
    return None


def _remove_stored_files(files, pages):
    """Uploaded files and page images; a file already gone is not an error."""
    from contract.core.services.stored_file_service import physical_path
    removed = 0
    for stored in list(files) + list(pages):
        path = physical_path(stored)
        try:
            if path and path.is_file():
                path.unlink()
                removed += 1
        except OSError:
            logger.warning('Could not remove stored file %s', stored, exc_info=True)
    return removed


def purge_contract(contract_id, user):
    """DELETE from the trash ("Xoá vĩnh viễn"): remove a deleted contract with its versions, files, extraction,
    analyses, graph and vectors. Only a contract already in the trash can go, so a delete is always undoable first."""
    import json
    from contract.contracts.repositories.contract_repository import ContractRepository
    if not is_manager(user):
        return ServiceResult({'error': 'Permission Denied: Only Managers can delete contracts.'}, status=403)
    contract = ContractRepository.deleted_contract(contract_id)
    if contract is None:
        return ServiceResult({'error': 'Chỉ xoá vĩnh viễn được hợp đồng đã ở trong thùng rác.'}, status=404)
    if not _check_contract_permission(user, contract):
        return ServiceResult({'error': 'Permission Denied: You do not have access to this contract.'}, status=403)
    blocker = _delete_blocker(contract)
    if blocker:
        return ServiceResult({'error': blocker, 'code': 'delete_blocked'}, status=409)
    from ai.ai_extract.services import layout_service
    from ai.ai_extract.services.bulk_service import cancel_contract
    # Background work on this contract stops here; a job extracting it right now cleans up its own output after.
    extracting = cancel_contract(contract.pk)
    try:
        index = layout_service.purge_contract_index(contract)
    except Exception as error:
        logger.exception('Index purge failed for contract %s', contract.pk)
        return ServiceResult({'error': f'Không xoá được dữ liệu chỉ mục (đồ thị/vector): {error}'}, status=502)
    from contract.approvals.services.workflow_service import WorkflowService
    versions = data_repository.version_ids_for_delete(contract)
    try:
        workflows = WorkflowService().delete_workflows(versions)
    except RuntimeError as error:
        return ServiceResult({'error': f'Không xoá được quy trình duyệt: {error}'}, status=502)
    files, pages = data_repository.stored_paths_for_delete(contract)
    payload = json.dumps(dict(contract_id=contract.pk, contract_code=contract.contract_code, title=contract.title,
                              company_id=contract.company_id, versions=versions, index=index, workflows=workflows,
                              dependents=data_repository.dependents_for_delete(contract),
                              ledger_evidence=data_repository.ledger_evidence_for_delete(contract)),
                         ensure_ascii=False, default=str)
    data_repository.delete_contract_records(contract, user, payload)
    removed = _remove_stored_files(files, pages)
    return ServiceResult({'success': True, 'contract_id': int(contract_id), 'removed_files': removed, 'index': index,
                          'workflows_deleted': workflows, 'background_extraction_cancelled': extracting})


LIST_PAGE_MAX = 200


def _page_params(query):
    """limit/offset of a paged list request, or (None, 0) for the whole list as before."""
    if not query or query.get('limit') in (None, ''):
        return None, 0
    try:
        limit, offset = int(query['limit']), int(query.get('offset') or 0)
    except (TypeError, ValueError):
        raise ValueError('limit và offset phải là số nguyên.')
    if limit < 1 or offset < 0:
        raise ValueError('limit phải ≥ 1 và offset ≥ 0.')
    return min(limit, LIST_PAGE_MAX), offset


def contracts_list(user, method, form=None, uploads=None, query=None):
    """
    GET: the contracts of the user's company. ?q= searches code/title/type, ?status= filters; with ?limit= (and
    ?offset=) the answer is one page: {items, total, offset, limit}. Without limit it is the whole list, as before.
    POST: create a contract (managers only).
    """
    if method == 'GET':
        if not user.is_superuser and not user.company_id:
            return ServiceResult([])
        query = query or {}
        try:
            limit, offset = _page_params(query)
        except ValueError as error:
            return ServiceResult({'error': str(error)}, status=400)
        company = None if user.is_superuser else user.company
        try:
            contracts = contract_service.list_all_contracts(company=company, query=(query.get('q') or '').strip() or None,
                                                            status=(query.get('status') or '').strip().upper() or None,
                                                            limit=limit, offset=offset)
        except Exception:
            logger.exception('Listing contracts failed')
            return ServiceResult({'error': INTERNAL_ERROR}, status=500)
        return ServiceResult(contracts)
    elif method == 'POST':
        if not is_manager(user):
            return ServiceResult({'error': 'Permission Denied: Only Managers can create contracts.'}, status=403)
        return create_contract(user, method, form or {}, uploads or {})
    return ServiceResult({'error': 'Method not allowed.'}, status=405)

def _extract_after_upload(user, contract_id):
    """An uploaded document starts extracting at once, in the background job queue."""
    from ai.ai_extract.services.bulk_service import extract_after_upload
    try:
        return extract_after_upload(user, contract_id)
        # [TRÍCH XUẤT HỢP ĐỒNG 03] tự trích xuất sau khi upload, nếu cấu hình cho phép
    except Exception:
        logger.exception('Could not queue extraction of contract %s', contract_id)
        return None

def _anchor_after_upload(user, version):
    """The hash of an uploaded version goes to Fabric by itself (the ledger worker sends it); it is not a signature.
    Laws are not anchored, and an upload never fails because of the ledger."""
    from ai.legal_ai.repositories.knowledge_repository import legal_document_for
    from blockchain.ledger.services import ledger_service
    try:
        if legal_document_for(version.contract) is None:
            ledger_service.accept(user, ledger_service.prepare(user, version, 'ANCHOR').pk)
    except Exception:
        logger.exception('Could not queue the ledger hash of version %s', version.pk)

def create_contract(user, method, form, uploads):
    """
    POST: Create a contract with its uploaded file or pasted text; extraction starts in the background.
    """
    if method != 'POST':
        return ServiceResult({'error': 'Method not allowed.'}, status=405)
    from contract.contracts.models import Contract
    if form.get('document_kind') == 'legal' and not is_admin(user):
        return ServiceResult({'error': LAW_ADMIN_ONLY}, status=403)
    raw_content = form.get('raw_content')
    if not form.get('contract_code') or not form.get('title'):
        return ServiceResult({'error': 'Cần nhập mã hợp đồng và tiêu đề.'}, status=400)
    # The same rules as an edit: no negative value, no end before the start, nothing longer than its column.
    try:
        fields = _clean_contract_fields({name: form.get(name) for name in EDITABLE_FIELDS if form.get(name) not in (None, '')}, Contract())
    except ValueError as error:
        return ServiceResult({'error': str(error)}, status=400)
    from contract.contracts.services.page_images_service import PageImagesError, check_raw_content, document_upload
    try:
        file_obj = document_upload(uploads)
        check_raw_content(raw_content)
    except PageImagesError as error:
        return ServiceResult({'error': str(error)}, status=400)
    if not file_obj and not (raw_content or '').strip():
        return ServiceResult({'error': 'Cần tải tệp hợp đồng hoặc dán nội dung hợp đồng.'}, status=400)
    # The web form shows the value and term read from the document and the person confirms or corrects them
    # (fields_checked): what they sent is final, and a box they left empty stays empty. Other clients still get the
    # value and term the document states, unless they send their own.
    if form.get('fields_checked') != '1':
        fields = {**fields_from_document(file_obj, raw_content), **fields}
        if fields.get('start_date') and fields.get('end_date') and fields['end_date'] < fields['start_date']:
            fields.pop('start_date'), fields.pop('end_date')
    code, title = fields['contract_code'], fields['title']
    contract_type = fields.get('contract_type', '')
    start_date, end_date = fields.get('start_date'), fields.get('end_date')
    contract_value = fields.get('contract_value')  # not stated anywhere = not known yet, which is not zero

    def record(contract):  # in the creating transaction: a contract never exists without its audit row
        if form.get('document_kind') == 'legal':
            from ai.legal_ai.repositories.knowledge_repository import mark_legal
            mark_legal(contract)
        data_repository.log_contract_action(user, contract, f'Created contract: {contract.contract_code}')
    try:
        company = getattr(user, 'company', None) if user.is_authenticated else None
        contract = contract_service.create_and_analyze_contract(code=code, title=title, contract_type=contract_type, start_date=start_date, end_date=end_date, contract_value=contract_value, file_obj=file_obj, raw_content=raw_content, company=company, summarize=summarize_choice(form), after_create=record)
    except IntegrityError:
        return ServiceResult({'error': f'Mã hợp đồng "{code}" đã tồn tại. Hãy dùng mã khác.'}, status=400)
    except ValueError as error:
        return ServiceResult({'error': str(error)}, status=400)
    except Exception:
        logger.exception('Creating contract %s failed', code)
        return ServiceResult({'error': INTERNAL_ERROR}, status=500)
    _anchor_after_upload(user, contract.latest_version)
    job = _extract_after_upload(user, contract.id) if file_obj or raw_content else None
    # [TRÍCH XUẤT HỢP ĐỒNG 02] xếp hợp đồng vừa lưu vào hàng đợi trích xuất
    return ServiceResult({'success': True, 'contract_id': contract.id, 'contract_code': contract.contract_code, 'status': contract.status,
                          'extraction_job_id': job and job['id']})

def contract_versions(contract_id, user, method, form, uploads):
    """
    GET: Get all versions of a contract.
    POST: Create a new version of the contract; its extraction starts in the background.
    """
    access_error = contract_access_error(user, contract_id)
    if access_error:
        return access_error
    if method == 'POST' and not is_manager(user):
        return ServiceResult({'error': 'Manager role required.'}, status=403)
    if method == 'POST' and _law_of_admin(contract_id, user):
        return ServiceResult({'error': LAW_ADMIN_ONLY}, status=403)
    if method == 'GET':
        # Only the list: not the whole detail payload (text, clauses, workflow call) it used to be cut from.
        from contract.contracts.repositories.contract_repository import ContractRepository
        from contract.contracts.services.contract_service import versions_list
        contract = ContractRepository.get_contract(contract_id)
        if not contract:
            return ServiceResult({'error': 'Contract not found.'}, status=404)
        return ServiceResult({'versions': versions_list(contract)})
    elif method == 'POST':
        change_summary = form.get('change_summary', '')
        raw_content = form.get('raw_content')
        from contract.contracts.services.page_images_service import PageImagesError, check_raw_content, document_upload
        try:
            file_obj = document_upload(uploads)
            check_raw_content(raw_content)
        except PageImagesError as error:
            return ServiceResult({'error': str(error)}, status=400)
        if not file_obj and not (raw_content or '').strip():
            return ServiceResult({'error': 'Either a file or text content is required for the new version.'}, status=400)
        if form.get('fields_checked') == '1':
            # The web form showed the value and term the new document states next to the saved ones, and the person
            # confirmed or corrected them: those are saved as sent, an emptied box included.
            from contract.contracts.models import Contract
            try:
                confirmed = _clean_contract_fields({name: form.get(name) or None for name in TERM_FIELDS}, Contract())
            except ValueError as error:
                return ServiceResult({'error': str(error)}, status=400)

            def record(v):  # same transaction as the version: its audit row and the confirmed value/term
                data_repository.log_contract_action(user, v.contract, f'Added version: v{v.version_number}')
                _save_confirmed_terms(user, v.contract, v, confirmed)
        else:
            found = fields_from_document(file_obj, raw_content)

            def record(v):  # same transaction as the version: its audit row and the value/term its document states
                data_repository.log_contract_action(user, v.contract, f'Added version: v{v.version_number}')
                _refresh_from_document(user, v.contract, v, found)
        try:
            version = contract_service.create_new_version(
                contract_id=contract_id, file_obj=file_obj, raw_content=raw_content, change_summary=change_summary,
                summarize=summarize_choice(form), after_create=record)
        except ValueError as error:
            return ServiceResult({'error': str(error)}, status=400)
        except Exception:
            logger.exception('Adding a version to contract %s failed', contract_id)
            return ServiceResult({'error': INTERNAL_ERROR}, status=500)
        _anchor_after_upload(user, version)
        job = _extract_after_upload(user, int(contract_id))
        return ServiceResult({'success': True, 'version_id': version.id, 'version_number': version.version_number, 'change_summary': version.change_summary,
                              'extraction_job_id': job and job['id']})
    return ServiceResult({'error': 'Method not allowed.'}, status=405)
