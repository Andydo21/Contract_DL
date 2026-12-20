from django.apps import AppConfig


class AiExtractConfig(AppConfig):
    """Khai báo app trích xuất với Django."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "ai.ai_extract"
    verbose_name = "AI Extract & Summarize"

    # Được gọi bởi: Django tự gọi khi khởi động
    def ready(self):
        """Khi dữ liệu trích xuất đổi hoặc bị xoá, đánh dấu bản chỉ mục tìm kiếm là đã cũ."""
        from django.db.models.signals import post_save, post_delete
        from contract.contracts.models import ContractContext
        from .models import LayoutExtractionRun, LayoutExtractionPage, LayoutExtractionBlock, Clause

        def invalidate(sender, instance, **kwargs):
            if kwargs.get("raw"):
                return
            if sender is LayoutExtractionBlock:
                lookup = dict(version__layout_extraction_runs__pages__pk=instance.page_id)
            elif sender is LayoutExtractionPage:
                lookup = dict(version__layout_extraction_runs__pk=instance.run_id)
            else:
                lookup = dict(version_id=instance.version_id)
            from .repositories.layout_repository import mark_snapshots_dirty

            mark_snapshots_dirty(**lookup)

        for sender in (
            LayoutExtractionRun,
            LayoutExtractionPage,
            LayoutExtractionBlock,
            Clause,
            ContractContext,
        ):
            for signal in (post_save, post_delete):
                signal.connect(
                    invalidate,
                    sender=sender,
                    weak=False,
                    dispatch_uid="retrieval-index:" + sender.__name__,
                )
