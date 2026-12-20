"""The risk rule catalog: the kinds of risk an administrator sets; the risk analysis files each finding under one."""

from ai.analysis.repositories import risk_data_repository as data_repository
from ai.analysis.repositories.risk_repository import RiskRepository
from contract.core.repositories.audit_log_repository import AuditLogRepository
from contract.core.services.access_service import is_admin, is_manager
from contract.core.services.results import ServiceResult

SEVERITIES = ("LOW", "MEDIUM", "HIGH", "CRITICAL")


# Được gọi bởi: risk_views.api_risks_list
def risks_list(user, method, data):
    """Xem danh mục luật rủi ro, hoặc thêm luật mới (dành cho quản lý).

    GET: every risk rule with the user's contracts it was found in. POST (managers): a new risk rule."""
    if method == "GET":
        return ServiceResult(list_all_risks(user))
    if method == "POST":
        if not is_manager(user):
            return ServiceResult(
                {"error": "Permission Denied: Only Managers can add a risk rule."}, status=403
            )
        try:
            risk = create_new_risk(
                data.get("risk_name"),
                data.get("description", ""),
                data.get("severity_level", "MEDIUM"),
                user,
            )
        except ValueError as error:
            return ServiceResult({"error": str(error)}, status=400)
        return ServiceResult(
            {
                "success": True,
                "risk_id": risk.id,
                "risk_name": risk.rule_name,
                "severity_level": risk.severity,
            }
        )
    return ServiceResult({"error": "Method not allowed."}, status=405)


# Được gọi bởi: risks_list
def list_all_risks(user):
    """Danh sách luật rủi ro kèm các hợp đồng có rủi ro đó."""
    result = []
    for rule in RiskRepository.get_all_risks():
        contract_ids = data_repository.distinct_risk_finding_for_list_all_risks(rule)
        contracts = data_repository.only_contract_for_list_all_risks(user, contract_ids)
        result.append(
            {
                "id": rule.id,
                "risk_name": rule.rule_name,
                "risk_code": rule.rule_code,
                "description": rule.description,
                "severity_level": rule.severity,
                "contracts": [
                    {"id": c.id, "title": c.title, "contract_code": c.contract_code}
                    for c in contracts
                ],
            }
        )
    return result


# Được gọi bởi: risks_list
def create_new_risk(name, description, severity_level, user):
    """Kiểm tra dữ liệu, tạo luật rủi ro mới và ghi nhật ký."""
    if not name:
        raise ValueError("Risk name is required.")
    if severity_level not in SEVERITIES:
        raise ValueError("Invalid severity level. Must be LOW, MEDIUM, HIGH, or CRITICAL.")
    risk = RiskRepository.create_risk(name, description, severity_level)
    AuditLogRepository.log_action(user, "RISK_CREATED", "Risk", risk.id)
    return risk


LEVEL_ORDER = ("LOW", "MEDIUM", "HIGH")


# Được gọi bởi: risk_views.api_proposed_risks
def proposed_risks(user, method, data):
    """Quản trị viên xem các rủi ro mô hình tự đặt tên và duyệt thành luật.

    Risks the analysis named itself because no rule describes them (admins). GET: grouped by name. POST: approve
    one name as a rule (or into the existing rule of that name); its findings move under it."""
    from django.db import transaction
    from ai.analysis.repositories import risk_rule_repository

    if not is_admin(user):
        return ServiceResult({"error": "Chỉ quản trị viên mới duyệt được rủi ro mới."}, status=403)
    groups = {}
    for row in risk_rule_repository.proposed_findings():
        group = groups.setdefault(
            row["proposed_name"].casefold(),
            dict(name=row["proposed_name"], count=0, severity_level="LOW", example="", contract_ids=set()),
        )
        group["count"] += 1
        group["contract_ids"].add(row["analysis__version__contract_id"])
        if row["risk_level"] in LEVEL_ORDER and LEVEL_ORDER.index(row["risk_level"]) > LEVEL_ORDER.index(group["severity_level"]):
            group["severity_level"] = row["risk_level"]
        group["example"] = group["example"] or row["explanation"][:300]
    if method == "GET":
        result = []
        for group in sorted(groups.values(), key=lambda g: -g["count"]):
            contracts = data_repository.only_contract_for_list_all_risks(user, group.pop("contract_ids"))
            result.append(dict(group, contracts=[dict(id=c.id, contract_code=c.contract_code) for c in contracts]))
        return ServiceResult(result)
    if method != "POST":
        return ServiceResult({"error": "Method not allowed."}, status=405)
    name = (data.get("name") or "").strip()
    rule_name = (data.get("rule_name") or name).strip()[:255]
    severity = data.get("severity_level", "MEDIUM")
    if name.casefold() not in groups or not rule_name:
        return ServiceResult({"error": "Không có rủi ro nào chờ duyệt với tên này."}, status=400)
    if severity not in SEVERITIES:
        return ServiceResult({"error": "Mức độ không hợp lệ."}, status=400)
    with transaction.atomic():
        rule, _ = RiskRepository.get_or_create_risk(
            rule_name, dict(description=(data.get("description") or "").strip(), severity_level=severity)
        )
        moved = risk_rule_repository.refile_proposed(name, rule)
    AuditLogRepository.log_action(user, "RISK_APPROVED", "Risk", rule.id)
    return ServiceResult({"success": True, "risk_id": rule.id, "risk_name": rule.rule_name, "moved": moved})
