from contract.contracts.models import RiskRule


# Được gọi bởi: risk_service.create_new_risk, risk_service.list_all_risks,
#   risk_service.proposed_risks
class RiskRepository:
    """Đọc và ghi danh mục luật rủi ro trong database."""

    # Được gọi bởi: risk_service.list_all_risks
    @staticmethod
    def get_all_risks():
        """Lấy mọi luật rủi ro, xếp theo tên."""
        return RiskRule.objects.all().order_by("rule_name")

    # Được gọi bởi: risk_service.create_new_risk
    @staticmethod
    def create_risk(name, description, severity_level):
        """Tạo một luật rủi ro mới."""
        code = name.upper().replace(" ", "_").replace("-", "_")
        return RiskRule.objects.create(
            rule_code=code, rule_name=name, description=description, severity=severity_level
        )

    # Được gọi bởi: risk_service.proposed_risks
    @staticmethod
    def get_or_create_risk(name, defaults):
        """Tìm luật rủi ro theo tên (không phân biệt hoa thường), chưa có thì tạo."""
        name_clean = name.strip()[:255]
        # Look up case-insensitively first to avoid duplicate risk rules
        existing = RiskRule.objects.filter(rule_name__iexact=name_clean).first()
        if existing:
            return existing, False

        mapped_defaults = {}
        for k, v in defaults.items():
            if k == "severity_level":
                mapped_defaults["severity"] = v
            else:
                mapped_defaults[k] = v
        if "rule_code" not in mapped_defaults:
            # Model names may be long or use any script, so the hash keeps codes unique.
            import hashlib
            import re

            cleaned_code = re.sub(
                r"[^A-Z0-9_]", "", name_clean.upper().replace(" ", "_").replace("-", "_")
            )[:40]
            digest = hashlib.sha256(name_clean.casefold().encode()).hexdigest()[:8]
            mapped_defaults["rule_code"] = f"{cleaned_code}_{digest}".lstrip("_")
        return RiskRule.objects.get_or_create(rule_name=name_clean, defaults=mapped_defaults)
