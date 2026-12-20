from django.apps import AppConfig


class AiSummaryConfig(AppConfig):
    """Khai báo app tóm tắt với Django."""

    default_auto_field = 'django.db.models.BigAutoField'
    name = 'ai.ai_summary'
    label = 'ai_summary'
    verbose_name = 'AI Summary'
