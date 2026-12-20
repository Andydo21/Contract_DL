"""The risk rules an administrator sets; the risk analysis files each finding under one of them."""

from contract.contracts.models import RiskFinding, RiskRule

OTHER_CODE = "OTHER"


# Được gọi bởi: clause_risk_service.review_version
def active_rules():
    """Lấy các luật rủi ro đang dùng, trừ luật "khác"."""
    return list(RiskRule.objects.exclude(rule_code=OTHER_CODE).order_by("rule_code"))


# Được gọi bởi: contract_service.ContractService._run_ai_analysis_via_api
def rule_for(code):
    """Lấy luật rủi ro theo mã; rủi ro không khớp luật nào thì dùng luật "khác".

    The rule with this code, or the catch-all rule for a risk no rule describes."""
    rule = RiskRule.objects.filter(rule_code=code).first() if code and code != OTHER_CODE else None
    if rule is not None:
        return rule
    rule, _ = RiskRule.objects.get_or_create(
        rule_code=OTHER_CODE,
        defaults=dict(
            rule_name="Rủi ro khác",
            severity="MEDIUM",
            description="Rủi ro không thuộc danh mục rủi ro đã đặt sẵn.",
        ),
    )
    return rule


# Được gọi bởi: risk_service.proposed_risks
def proposed_findings():
    """Lấy các rủi ro do mô hình tự đặt tên, chờ quản trị viên duyệt thành luật.

    Risks filed under OTHER that carry the model's name for them: what an administrator may approve as rules."""
    return (
        RiskFinding.objects.filter(rule__rule_code=OTHER_CODE, is_suggestion=False)
        .exclude(proposed_name="")
        .values("proposed_name", "risk_level", "explanation", "analysis__version__contract_id")
    )


# Được gọi bởi: risk_service.proposed_risks
def refile_proposed(name, rule):
    """Chuyển mọi rủi ro mang tên đề xuất này sang luật đã duyệt.

    Every finding proposed under this name goes to the approved rule."""
    return RiskFinding.objects.filter(
        rule__rule_code=OTHER_CODE, proposed_name__iexact=name
    ).update(rule=rule, proposed_name="")
