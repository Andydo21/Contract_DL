# Được gọi bởi: ai_service_client.rebuild, contract_search_service._contract_review_sources,
#   contract_search_service.answer_with_knowledge, contract_search_service.compare_with_law,
#   contract_search_service.search_contract, knowledge_search_service._check_receipt,
#   knowledge_search_service._rerank, knowledge_search_service._retrieve,
#   knowledge_search_service.search_knowledge, search_job_service._process_job,
#   search_job_service.enqueue_comparison, search_job_service.enqueue_search,
#   search_job_service.read_job, knowledge_views.knowledge_api,
#   contract_service.ContractService._run_ai_analysis_via_api
class KnowledgeError(Exception):
    """Lỗi hỏi đáp có thể báo thẳng cho người dùng, kèm mã trạng thái HTTP.

    A rejected knowledge operation, with an HTTP status for the API adapter."""

    def __init__(self, message, status=400):
        """Lưu thông báo và mã trạng thái HTTP."""
        super().__init__(message)
        self.status = status
