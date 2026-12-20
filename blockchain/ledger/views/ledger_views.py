"""Trang ký và các API ledger: đọc request, gọi ledger_operations_service, trả JSON."""

import json
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.http import Http404, JsonResponse

from blockchain.ledger.services import ledger_operations_service
from contract.core.views.http_results import respond

# ========================================================================================
# DÙNG CHUNG: kiểm tra đăng nhập, đổi lỗi thành mã HTTP, đọc dữ liệu gửi lên
# ========================================================================================


# Được gọi bởi: workspace
def workspace_errors(view):
    """Bọc trang ký: không tìm thấy phiên bản thì trả trang 404."""

    @wraps(view)
    def adapter(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except ObjectDoesNotExist as error:
            raise Http404("Version not found.") from error

    return adapter


# Được gọi bởi: credentials, credential_action, workflow_steps, operations, operation_action,
#   integrity, verify
def api(methods):
    """Bọc một API: bắt buộc đăng nhập, chỉ nhận các method cho phép, đổi lỗi thành JSON."""

    def decorate(fn):
        @wraps(fn)
        def view(request, *args, **kwargs):
            if not request.user.is_authenticated or not request.user.is_active:
                return JsonResponse({"error": "Authentication required."}, status=401)
            if request.method not in methods:
                return JsonResponse({"error": "Method not allowed."}, status=405)
            try:
                return fn(request, *args, **kwargs)
            except PermissionDenied as exc:
                return JsonResponse({"error": str(exc)}, status=403)
            except ObjectDoesNotExist:
                return JsonResponse({"error": "Không tìm thấy tài nguyên."}, status=404)
            except (ValueError, TypeError, KeyError) as exc:
                return JsonResponse({"error": str(exc)}, status=400)

        return view

    return decorate


# Được gọi bởi: credentials, credential_action, operations, operation_action, verify
def body(request):
    """JSON người dùng gửi lên; form có kèm file (multipart) thì trả về rỗng vì không phải JSON."""
    if request.content_type.startswith("multipart/"):
        return {}
    data = json.loads(request.body or "{}")
    if not isinstance(data, dict):
        raise ValueError("Cần JSON object.")
    return data


# ========================================================================================
# TRANG KÝ VÀ KHÓA KÝ
# ========================================================================================


# Được gọi bởi: đường dẫn web "contract-ledger/"
@login_required
@workspace_errors
def workspace(request):
    """Trang ký hợp đồng."""
    return respond(request, ledger_operations_service.workspace(request.user, request.GET))


# Được gọi bởi: đường dẫn web "api/ledger/credentials/"
@api(["GET", "POST"])
def credentials(request):
    """Xem danh sách khóa ký, hoặc đăng ký khóa mới."""
    result = ledger_operations_service.credentials(request.user, request.method, body(request))
    return respond(request, result)


# Được gọi bởi: đường dẫn web "api/ledger/credentials/<int:key_id>/"
@api(["POST"])
def credential_action(request, key_id):
    """Duyệt hoặc thu hồi một khóa ký."""
    result = ledger_operations_service.credential_action(key_id, request.user, body(request))
    return respond(request, result)


# ========================================================================================
# KÝ VÀ GHI LÊN LEDGER
# ========================================================================================


# Được gọi bởi: đường dẫn web "api/ledger/workflow-steps/"
@api(["GET"])
def workflow_steps(request):
    """Các bước duyệt người dùng có thể ký."""
    return respond(request, ledger_operations_service.workflow_steps(request.user, request.GET))


# Được gọi bởi: đường dẫn web "api/ledger/operations/"
@api(["GET", "POST"])
def operations(request):
    """Xem danh sách yêu cầu, hoặc chuẩn bị yêu cầu mới."""
    result = ledger_operations_service.operations(
        request.user, request.method, body(request), request.GET
    )
    return respond(request, result)


# Được gọi bởi: đường dẫn web "api/ledger/operations/<uuid:operation_id>/"
@api(["POST"])
def operation_action(request, operation_id):
    """Gửi chữ ký, hoặc thử lại yêu cầu thất bại."""
    result = ledger_operations_service.operation_action(operation_id, request.user, body(request))
    return respond(request, result)


# ========================================================================================
# KIỂM CHỨNG
# ========================================================================================


# Được gọi bởi: đường dẫn web "api/ledger/integrity/"
@api(["GET"])
def integrity(request):
    """File đang lưu còn khớp mã băm trên Fabric không."""
    return respond(request, ledger_operations_service.integrity(request.user, request.GET))


# Được gọi bởi: đường dẫn web "api/ledger/verify/"
@api(["POST"])
def verify(request):
    """Kiểm chứng phiên bản, có thể kèm file tải lên."""
    result = ledger_operations_service.verify(
        request.user, body(request), request.POST, request.FILES, request.content_type
    )
    return respond(request, result)
