"""Việc container AI làm thay cho web (gọi từ ai_internal_views)."""

from ai.ai_extract.repositories import layout_repository


# Được gọi bởi: ai_internal_views.qwen
def ask_qwen(data):
    """Chạy một việc của Qwen, như tóm tắt hoặc đọc rủi ro."""
    from ai.ai_extract.services.contract_pipeline_service import request_qwen  # nặng, nạp khi cần

    return request_qwen(data["task"], data["payload"])


# Được gọi bởi: ai_internal_views.knowledge_search
def search_for_user(data):
    """Tìm trong kho tài liệu theo quyền của người hỏi; generate=True thì trả lời luôn."""
    from ai.legal_ai.services.knowledge_search_service import search_knowledge  # nặng, nạp khi cần

    return search_knowledge(
        layout_repository.user_by_id(data["user_id"]),
        data["query"],
        generate=data.get("generate") is True,
        corpus=data.get("corpus", "knowledge"),
    )
