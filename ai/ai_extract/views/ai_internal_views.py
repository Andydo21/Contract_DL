"""2 API nội bộ của container AI (riskdl_ai) để web nhờ gọi mô hình và tìm kiếm. URL nằm trong internal_urls.py.

Chỉ container có AI_SERVICE_ROLE=ai mới trả lời; ở nơi khác các đường dẫn này coi như không tồn tại (404)."""

import hmac
import json

from django.conf import settings
from django.http import Http404, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from ai.ai_extract.services import ai_internal_service, ai_service_client
from shared.ai_provider import using


# Được gọi bởi: POST /internal/ai/qwen/
@csrf_exempt
@require_POST
def qwen(request):
    """Gọi Qwen (hoặc Gemini) thay cho web."""
    return run_for_web(request, ai_internal_service.ask_qwen)


# Được gọi bởi: POST /internal/ai/knowledge-search/
@csrf_exempt
@require_POST
def knowledge_search(request):
    """Tìm kiếm và trả lời câu hỏi thay cho web."""
    return run_for_web(request, ai_internal_service.search_for_user)


# Được gọi bởi: qwen, knowledge_search
def run_for_web(request, run):
    """Phần chung của 2 API: kiểm tra token, đọc JSON, gọi hàm run của service, trả JSON."""
    expected_token = getattr(settings, "AI_SERVICE_TOKEN", "")
    if getattr(settings, "AI_SERVICE_ROLE", "web") != "ai" or not expected_token:
        raise Http404()
    if not hmac.compare_digest(request.headers.get("X-AI-Token", ""), expected_token):
        error = dict(type="PermissionError", message="Invalid AI service token")
        return JsonResponse(dict(error=error), status=403)

    try:
        data = json.loads(request.body or b"{}")
        with using(request.headers.get("X-AI-Provider")):  # Qwen hay Gemini, theo người dùng chọn
            result = run(data)
        return JsonResponse(dict(result=result))
    except Exception as error:  # báo lại cho web; web dựng lại đúng loại lỗi (ai_service_client.rebuild)
        return JsonResponse(dict(error=ai_service_client.error_body(error)), status=502)
