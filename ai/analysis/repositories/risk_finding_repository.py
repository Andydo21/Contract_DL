from contract.contracts.models import RiskFinding


# Được gọi bởi: contract_service.ContractService.__init__
class RiskFindingRepository:
    """Ghi các rủi ro tìm thấy vào database."""

    # Được gọi bởi: contract_service.ContractService._run_ai_analysis_via_api
    @staticmethod
    def create_finding(
        analysis,
        clause,
        risk,
        risk_level,
        explanation,
        recommendation,
        disadvantaged_party=None,
        is_suggestion=False,
        proposed_name="",
    ):
        """Lưu một rủi ro của một lần phân tích."""
        return RiskFinding.objects.create(
            analysis=analysis,
            clause=clause,
            rule=risk,
            risk_level=risk_level,
            explanation=explanation,
            recommendation=recommendation,
            disadvantaged_party=disadvantaged_party,
            is_suggestion=is_suggestion,
            proposed_name=proposed_name,
        )
