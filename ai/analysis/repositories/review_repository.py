from contract.contracts.models import Review


# Được gọi bởi: contract_service.ContractService.__init__
class ReviewRepository:
    # Được gọi bởi: contract_service.ContractService.submit_expert_review
    @staticmethod
    def create_review(analysis, user, comment, final_risk_level):
        return Review.objects.create(
            analysis=analysis, user=user, note=comment, decision=final_risk_level
        )
