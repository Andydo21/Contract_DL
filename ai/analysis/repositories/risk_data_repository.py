"""Database operations for risk workflows."""

from contract.contracts.models import RiskFinding, Contract


# Được gọi bởi: risk_service.list_all_risks
def distinct_risk_finding_for_list_all_risks(r):
    """Lấy mã các hợp đồng có rủi ro này."""
    return (
        RiskFinding.objects.filter(rule=r)
        .values_list("analysis__version__contract_id", flat=True)
        .distinct()
    )


# Được gọi bởi: risk_service.list_all_risks, risk_service.proposed_risks
def only_contract_for_list_all_risks(user, contract_ids):
    """Lấy các hợp đồng mà người dùng được xem trong danh sách mã."""
    contracts = Contract.objects.filter(id__in=contract_ids)
    if not user.is_superuser:
        contracts = contracts.filter(company_id=user.company_id, company__isnull=False)
    return contracts.only("id", "title", "contract_code")
