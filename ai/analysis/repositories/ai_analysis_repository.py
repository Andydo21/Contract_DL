from contract.contracts.models import Contract, ContractVersion, AIAnalysis


# Được gọi bởi: analysis_history_service.AnalysisHistoryService.__init__,
#   contract_service.ContractService.__init__
class AIAnalysisRepository:
    """Đọc và ghi kết quả phân tích rủi ro trong database."""

    # Được gọi bởi: analysis_service.submit_review,
    #   contract_service.ContractService.submit_expert_review
    @staticmethod
    def get_analysis_by_id(analysis_id):
        """Lấy một lần phân tích; hợp đồng đã xoá thì trả về None."""
        try:
            # The analysis of a deleted contract is kept, but nothing may act on it.
            return AIAnalysis.objects.get(
                id=analysis_id, version__contract__deleted_at__isnull=True
            )
        except AIAnalysis.DoesNotExist:
            return None

    # Được gọi bởi: contract_service.ContractService._run_ai_analysis_via_api
    @staticmethod
    def create_analysis(contract_or_version, model_name, overall_score, summary):
        """Tạo một lần phân tích cho phiên bản hợp đồng."""
        if isinstance(contract_or_version, Contract):
            version, _ = ContractVersion.objects.get_or_create(
                contract=contract_or_version, version_number=1
            )
        else:
            version = contract_or_version
        return AIAnalysis.objects.create(
            version=version, model_name=model_name, overall_score=overall_score, summary=summary
        )

    # Được gọi bởi: analysis_history_service.AnalysisHistoryService.list_all_analyses
    @staticmethod
    def get_all_analyses():
        """Lấy mọi lần phân tích, mới nhất trước."""
        return (
            AIAnalysis.objects.filter(version__contract__deleted_at__isnull=True)
            .select_related("version__contract")
            .prefetch_related("findings__rule")
            .order_by("-created_at")
        )

    # Được gọi bởi: contract_service.ContractService._run_ai_analysis_via_api
    @staticmethod
    def save(analysis, update_fields=None):
        """Lưu thay đổi của một lần phân tích."""
        analysis.save(update_fields=update_fields) if update_fields else analysis.save()
        return analysis
