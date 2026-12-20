from django.apps import AppConfig


class LedgerConfig(AppConfig):
    """Cấu hình app ledger của web."""
    default_auto_field = "django.db.models.BigAutoField"
    name = "blockchain.ledger"
