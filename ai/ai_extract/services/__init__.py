"""Public domain classes; implementations are grouped by responsibility."""

from importlib import import_module

_public_services = {"SummarizeService", "ClauseExtractService"}


def __getattr__(name):
    """Chỉ nạp service khi có nơi gọi tới, để khởi động nhanh."""
    if name == 'SummarizeService':
        return getattr(import_module(f'{__name__}.summary_service'), name)
    if name in _public_services:
        return getattr(import_module(f"{__name__}.extraction_service"), name)
    raise AttributeError(name)
