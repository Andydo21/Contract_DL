"""HTTP adapters: authentication, JSON input and service result serialization."""

import json
from functools import wraps
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods, require_POST
from ai.legal_ai.services import (
    contract_search_service,
    knowledge_search_service,
    search_job_service,
)
from ai.legal_ai.services.errors import KnowledgeError


# ========================================================================================
# DÙNG CHUNG: đọc JSON, đổi lỗi thành JSON
# ========================================================================================


# Được gọi bởi: search_knowledge, search_jobs, search_contract, ask
def json_body(request):
    """Đọc dữ liệu JSON của yêu cầu."""
    data = json.loads(request.body)
    if not isinstance(data, dict):
        raise ValueError("JSON phải là object.")
    return data


# Được gọi bởi: search_knowledge, search_jobs, evidence_sources, search_contract, ask
def knowledge_api(view):
    """Bọc các API hỏi đáp: bắt buộc đăng nhập và đổi lỗi thành phản hồi JSON."""
    @wraps(view)
    def adapter(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"success": False, "error": "Authentication required."}, status=401)
        try:
            return view(request, *args, **kwargs)
        except ObjectDoesNotExist:
            return JsonResponse(
                {"success": False, "error": "Không tìm thấy dữ liệu trong phạm vi quyền truy cập."},
                status=404,
            )
        except KnowledgeError as error:
            response = JsonResponse({"success": False, "error": str(error)}, status=error.status)
            if error.status == 429:
                response["Retry-After"] = "60"
            return response
        except (ValueError, TypeError, ValidationError) as error:
            return JsonResponse({"success": False, "error": str(error)}, status=400)

    return adapter


# ========================================================================================
# API kho tài liệu
# ========================================================================================


# Được gọi bởi: đường dẫn web "api/legal-ai/search/"
@require_POST
@knowledge_api
def search_knowledge(request):
    """API hỏi đáp trên kho tài liệu."""
    data = json_body(request)
    from ai.ai_extract.services.ai_service_client import delegated, call

    if delegated():  # the search and its answer run in the AI service
        return JsonResponse(
            call(
                "knowledge-search",
                dict(
                    user_id=request.user.pk,
                    query=data.get("query"),
                    generate=data.get("generate") is True,
                    corpus=data.get("corpus", "knowledge"),
                ),
            )
        )
    return JsonResponse(
        knowledge_search_service.search_knowledge(
            request.user,
            data.get("query"),
            generate=data.get("generate") is True,
            corpus=data.get("corpus", "knowledge"),
        )
    )


# Được gọi bởi: đường dẫn web "api/legal-ai/jobs/"
@require_http_methods(["GET", "POST"])
@knowledge_api
def search_jobs(request):
    """API gửi câu hỏi vào hàng đợi (POST) hoặc xem kết quả (GET)."""
    if request.method == "GET":
        return JsonResponse(search_job_service.read_job(request.user, request.GET.get("id")))
    return JsonResponse(
        search_job_service.enqueue_search(request.user, json_body(request)), status=202
    )


# Được gọi bởi: đường dẫn web "api/legal-ai/versions/<int:version_id>/sources/"
@require_http_methods(["GET"])
@knowledge_api
def evidence_sources(request, version_id):
    """API lấy các đoạn nguồn của một phiên bản."""
    return JsonResponse(search_job_service.available_sources(request.user, version_id))


# ========================================================================================
# API một hợp đồng
# ========================================================================================


# Được gọi bởi: đường dẫn web "api/legal-ai/contracts/<int:contract_id>/search/"
@require_POST
@knowledge_api
def search_contract(request, contract_id):
    """API hỏi đáp trong một hợp đồng, mã hợp đồng nằm trên đường dẫn."""
    result = contract_search_service.search_contract(request.user, contract_id, json_body(request))
    return JsonResponse(dict(result, search_engine="legal_ai_a3"))


# Được gọi bởi: đường dẫn web "api/legal-ai/ask/"
@require_POST
@knowledge_api
def ask(request):
    """API hỏi đáp trong một hợp đồng, mã hợp đồng nằm trong dữ liệu gửi lên.

    Body-based endpoint for legal_ai clients that already send contract_id."""
    data = json_body(request)
    contract_id = data.get("contract_id")
    if type(contract_id) is not int or contract_id < 1:
        raise ValueError("Chọn hợp đồng trước khi tìm tài liệu A3.")
    result = contract_search_service.search_contract(request.user, contract_id, data)
    return JsonResponse(dict(result, search_engine="legal_ai_a3"))
