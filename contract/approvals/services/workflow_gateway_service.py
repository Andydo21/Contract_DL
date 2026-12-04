from contract.approvals.services.workflow_service import SignatureRequired, WorkflowService
from contract.core.services.results import ServiceResult
from contract.core.services.access_service import contract_access_error, is_manager
workflow_service = WorkflowService()

def push_to_workflow(contract_id, user, method, data, query):
    """
    POST: Đẩy contract lên workflow-service để khởi tạo quy trình phê duyệt.
    """
    access_error = contract_access_error(user, contract_id)
    if access_error:
        return access_error
    if method == 'POST':
        if not is_manager(user):
            return ServiceResult({'error': 'Manager role required to push contract to workflow.'}, status=403)
        version_id = query.get('version_id') or (data or {}).get('version_id')
        try:
            result = workflow_service.push_to_workflow(contract_id, user, version_id=version_id)
            return ServiceResult({'success': True, **result})
        except SignatureRequired as e:
            return ServiceResult({'error': str(e), 'sign_url': f'/contract-ledger/?version_id={e.version_id}&push=1'}, status=409)
        except Exception as e:
            return ServiceResult({'error': str(e)}, status=400)
    return ServiceResult({'error': 'Method not allowed.'}, status=405)

def workflow_status(contract_id, user, method, query):
    """
    GET: Lấy trạng thái workflow hiện tại của contract từ workflow-service.
    """
    access_error = contract_access_error(user, contract_id)
    if access_error:
        return access_error
    if method == 'GET':
        version_id = query.get('version_id')
        try:
            result = workflow_service.get_workflow_status(contract_id, version_id=version_id)
            if result is None:
                return ServiceResult({'workflow': None})
            return ServiceResult({'workflow': result})
        except Exception as e:
            return ServiceResult({'error': str(e)}, status=400)
    return ServiceResult({'error': 'Method not allowed.'}, status=405)
