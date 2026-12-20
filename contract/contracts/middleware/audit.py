import json
import logging
import re

from contract.core.repositories.audit_log_repository import AuditLogRepository

logger = logging.getLogger(__name__)

WRITE_METHODS = ('POST', 'PUT', 'DELETE', 'PATCH')
SECRET_FIELDS = ('password', 'password_hash', 'secret')


class UserActionAuditMiddleware:
    """Ghi nhật ký mọi thao tác thành công của người đã đăng nhập: ai, làm gì, trên hợp đồng nào, từ IP nào."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        """Chạy yêu cầu trước (để đăng nhập xong), rồi mới ghi nhật ký."""
        response = self.get_response(request)
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated or response.status_code >= 400 or _is_noise(request.path):
            return response
        action, contract = _describe(request)
        if action:
            try:
                payload = _payload(request)
                AuditLogRepository.record_request(
                    user=user,
                    contract=contract,
                    action=action[:100],
                    ip_address=_client_ip(request),
                    payload=payload[:4000] if payload else None,
                )
            except Exception as e:
                # Never block requests due to logging errors
                logger.error(f"Error writing audit log in middleware: {e}")
        return response


def _is_noise(path):
    """Tệp tĩnh và lệnh tự làm mới số liệu: không phải thao tác của người dùng."""
    return path.startswith(('/static/', '/media/')) or path == '/api/admin/stats/' or 'favicon' in path


def _describe(request):
    """Câu mô tả thao tác và hợp đồng liên quan (nếu có); (None, None) khi không cần ghi."""
    path, method = request.path, request.method
    if path == '/login/' and method == 'POST':
        return "Logged in successfully", None
    if path == '/logout/':
        return "Logged out", None
    if path == '/admin-dashboard/':
        return "Accessed custom Admin Dashboard", None
    if path == '/identity/':
        return "Accessed Identity Registry", None
    if path == '/workflows/':
        return "Accessed Workflow Board", None
    if path.startswith('/api/admin/users/') and '/delete/' in path:
        return f"Admin request to delete user (ID: {path.split('/')[-3]})", None
    if path.startswith('/api/admin/users/') and '/retry/' in path:
        return f"Admin request to retry anchoring user (ID: {path.split('/')[-3]})", None
    if path == '/api/contracts/' and method == 'POST':
        return "Uploaded/Created a new contract", None
    if analyzed := re.search(r'/contracts/(\d+)/analyze/', path):
        try:
            contract = AuditLogRepository.contract_by_id(int(analyzed.group(1)))
            return f"Triggered AI analysis for contract: {contract.contract_code}", contract
        except Exception:
            return f"Triggered AI analysis for contract (ID: {analyzed.group(1)})", None
    if method in WRITE_METHODS:
        return f"Performed {method} request on {path}", None
    if method == 'GET' and not path.startswith(('/api/', '/admin/')):
        return f"Visited page: {path}", None
    return None, None


def _client_ip(request):
    """Địa chỉ IP của người dùng, kể cả khi đi qua proxy."""
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
    return forwarded.split(',')[0] if forwarded else request.META.get('REMOTE_ADDR')


def _hide_secrets(fields):
    """Che mật khẩu và khóa bí mật trước khi lưu."""
    for key in SECRET_FIELDS:
        if key in fields:
            fields[key] = '******'


def _payload(request):
    """Dữ liệu người dùng gửi lên, dạng JSON; None khi không có hoặc không đọc được."""
    try:
        if request.method == 'GET':
            return json.dumps(request.GET.dict()) if request.GET else None
        if request.method not in WRITE_METHODS:
            return None
        if request.content_type == 'application/json':
            try:
                if request.body:
                    body = json.loads(request.body.decode('utf-8', errors='ignore'))
                    if isinstance(body, dict):
                        _hide_secrets(body)
                    return json.dumps(body)
            except Exception:
                pass  # not valid JSON, or the body was already consumed: log the form fields, if any
        form = request.POST.copy()
        _hide_secrets(form)
        return json.dumps(dict(form)) if form else None
    except Exception:
        return None
