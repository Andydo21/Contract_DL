"""Web nhờ container AI (riskdl_ai) làm việc: nửa trên là bên web gửi đi, nửa dưới là bên container AI làm.

The web container answers pages and API requests; model calls (Qwen) and long jobs (extraction, risk analysis,
knowledge search) run in the AI service, which shares the database and media files. A call is a JSON POST to
/internal/ai/<name>/ with a shared token; the AI container runs the same function locally.
"""

import json

import requests
from django.conf import settings

from shared.ai_provider import current


# ========================================================================================
# BÊN WEB: gửi việc sang container AI
# ========================================================================================


# Được gọi bởi: bulk_service.runs_jobs, contract_pipeline_service.request_qwen,
#   knowledge_views.search_knowledge
def delegated():
    """Tiến trình này có chuyển việc AI sang container AI không.

    Whether this process hands AI work to the AI service (the web container), rather than running it itself."""
    return (
        bool(getattr(settings, "AI_SERVICE_URL", ""))
        and getattr(settings, "AI_SERVICE_ROLE", "web") != "ai"
    )


# Được gọi bởi: call, rebuild
class AIServiceError(RuntimeError):
    """Lỗi khi gọi sang container AI."""


# Được gọi bởi: contract_pipeline_service.request_qwen, knowledge_views.search_knowledge
def call(name, payload, timeout=None):
    """Gọi sang container AI; lỗi bên đó được báo lại đúng loại.

    POST to the AI service; an error it reports is raised again here with its own class when known."""
    try:
        response = requests.post(
            f"{settings.AI_SERVICE_URL}/internal/ai/{name}/",
            data=json.dumps(payload, ensure_ascii=False, default=str),
            headers={
                "Content-Type": "application/json",
                "X-AI-Token": settings.AI_SERVICE_TOKEN,
                "X-AI-Provider": current(),
            },
            timeout=timeout or settings.AI_SERVICE_TIMEOUT,
        )
    except requests.RequestException as error:
        raise AIServiceError(f"AI service unreachable: {type(error).__name__}") from error
    try:
        body = response.json()
    except ValueError:
        raise AIServiceError(f"AI service answered HTTP {response.status_code} without JSON")
    if response.ok and "error" not in body:
        return body["result"]
    raise rebuild(
        body.get("error") or dict(type="AIServiceError", message=f"HTTP {response.status_code}")
    )


# Được gọi bởi: call
def rebuild(error):
    """Dựng lại đúng loại lỗi mà container AI đã báo.

    The exception the AI service raised, as the caller's own class (callers catch Qwen errors by type)."""
    from ai.ai_extract.services import contract_pipeline_service as qwen
    from ai.legal_ai.services.errors import KnowledgeError

    known = {
        cls.__name__: cls
        for cls in (
            qwen.QwenGatewayError,
            qwen.QwenServerError,
            qwen.QwenContextLimitError,
            qwen.QwenIncompleteAnswerError,
            ValueError,
            PermissionError,
        )
    }
    if error.get("type") == "KnowledgeError":
        return KnowledgeError(error.get("message", ""), error.get("status", 400))
    cls = known.get(error.get("type"))
    if cls is None:
        return AIServiceError(error.get("message", "AI service error"))
    try:
        return cls(*error.get("args", [error.get("message", "")]))
    except TypeError:
        return qwen.QwenGatewayError(error.get("message", ""))


# ========================================================================================
# BÊN CONTAINER AI: làm việc web gửi sang
# ========================================================================================


# Được gọi bởi: ai_internal_views.qwen
def ask_qwen(data):
    """Chạy một việc của Qwen, như tóm tắt hoặc đọc rủi ro."""
    from ai.ai_extract.services.contract_pipeline_service import request_qwen  # nặng, nạp khi cần

    return request_qwen(data["task"], data["payload"])


# Được gọi bởi: ai_internal_views.knowledge_search
def search_for_user(data):
    """Tìm trong kho tài liệu theo quyền của người hỏi; generate=True thì trả lời luôn."""
    from ai.ai_extract.repositories import layout_repository
    from ai.legal_ai.services.knowledge_search_service import search_knowledge  # nặng, nạp khi cần

    return search_knowledge(
        layout_repository.user_by_id(data["user_id"]),
        data["query"],
        generate=data.get("generate") is True,
        corpus=data.get("corpus", "knowledge"),
    )


# Được gọi bởi: ai_internal_views.run_for_web
def error_body(error):
    """Container AI: đóng gói lỗi để gửi về web; hàm rebuild ở phần trên dựng lại."""
    from ai.ai_extract.services.contract_pipeline_service import QwenContextLimitError

    if isinstance(error, QwenContextLimitError):
        args = [error.capacity, error.prompt_tokens, error.output_tokens]
    else:
        args = [a if isinstance(a, (int, float, str, type(None))) else str(a) for a in error.args]
    return dict(
        type=type(error).__name__,
        message=str(error),
        args=args,
        status=getattr(error, "status", None),
    )
