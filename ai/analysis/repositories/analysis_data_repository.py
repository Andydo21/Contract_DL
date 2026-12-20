"""Database operations for analysis workflows."""

from contract.contracts.models import Contract


# Được gọi bởi: analysis_service.analyze_contract
def get_contract_for_analyze_contract(contract_id):
    return Contract.objects.get(id=contract_id)
