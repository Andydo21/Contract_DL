from ai.analysis.repositories import analysis_history_data_repository as data_repository
from ai.analysis.repositories.ai_analysis_repository import AIAnalysisRepository


# Được gọi bởi: file analysis_service
class AnalysisHistoryService:
    """Chuẩn bị dữ liệu cho trang lịch sử phân tích."""

    def __init__(self):
        """Chuẩn bị nơi đọc dữ liệu phân tích."""
        self.analysis_repo = AIAnalysisRepository()

    # Được gọi bởi: analysis_service.analyses_list
    def list_all_analyses(self, company=None):
        """Danh sách các lần phân tích kèm điểm, mức rủi ro và tên các rủi ro không trùng nhau."""
        if company:
            analyses = data_repository.order_by_ai_analysis_for_list_all_analyses(company)
        else:
            analyses = self.analysis_repo.get_all_analyses()
        result = []
        for a in analyses:
            risk_names_seen = set()
            findings = []
            for f in data_repository.all_findings_for_list_all_analyses(a):
                if f.is_suggestion:
                    continue  # drafting suggestions are not risks
                name = f.proposed_name or f.rule.rule_name
                if name not in risk_names_seen:
                    risk_names_seen.add(name)
                    findings.append(
                        {
                            "risk_name": name,
                            "risk_level": f.risk_level,
                            "severity_level": f.rule.severity,
                        }
                    )
            score = int(a.overall_score) if a.overall_score is not None else 0
            if a.risk_level in ("HIGH", "MEDIUM", "LOW"):
                risk_label = (
                    a.risk_level
                )  # the analysis's own level; the score only stands in for older rows
            elif score >= 80:
                risk_label = "HIGH"
            elif score >= 50:
                risk_label = "MEDIUM"
            else:
                risk_label = "LOW"
            result.append(
                {
                    "id": a.id,
                    "contract_id": a.version.contract.id,
                    "contract_code": a.version.contract.contract_code,
                    "contract_title": a.version.contract.title,
                    "contract_status": a.version.contract.status,
                    "model_name": a.model_name,
                    "overall_score": score,
                    "risk_label": risk_label,
                    "summary": a.summary,
                    "findings_count": data_repository.count_findings_for_list_all_analyses(
                        a, risks_only=True
                    ),
                    "findings_preview": findings[:3],
                    "created_at": a.created_at.strftime("%Y-%m-%d %H:%M"),
                }
            )
        return result
