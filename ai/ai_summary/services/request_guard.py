"""Limits on the summary endpoints a signed-in user can reach directly: input size, how often one account may start a
model call, and who may bypass the cache (force). Every route that can reach the model checks here first."""
from django.conf import settings

from contract.core.services import rate_limit_service
from contract.core.services.access_service import is_manager


# Được gọi bởi: check_size, check, summary_service.check_source_size, summary_service.guard,
#   summary_views.summary_api
class GuardError(Exception):
    """Lỗi khi yêu cầu bị chặn vì quá giới hạn."""

    def __init__(self, message, status):
        """Lưu thông báo và mã trạng thái HTTP."""
        super().__init__(message)
        self.status = status


# Được gọi bởi: check_size
def max_upload_bytes():
    """Dung lượng tệp tải lên tối đa, tính bằng byte."""
    return int(getattr(settings, 'AI_SUMMARY_MAX_UPLOAD_MB', 25)) * 1024 * 1024


# Được gọi bởi: check, summary_service.check_source_size
def check_size(texts=(), uploads=()):
    """Chặn văn bản hoặc tệp quá lớn.

    texts: strings to summarize; uploads: files (anything with .size and .name)."""
    limit = int(getattr(settings, 'AI_SUMMARY_MAX_TEXT_CHARS', 500_000))
    for text in texts:
        if isinstance(text, str) and len(text) > limit:
            raise GuardError(f'Văn bản dài quá {limit:,} ký tự.'.replace(',', '.'), 413)
    cap = max_upload_bytes()
    for upload in uploads:
        if upload is not None and (upload.size or 0) > cap:
            raise GuardError(f'File {upload.name} vượt quá {cap // (1024 * 1024)} MB.', 413)


# Được gọi bởi: summary_service.guard, summary_views.guard, summary_views.prepare_contract,
#   summary_views.read_upload
def check(user, *, force=False, texts=(), uploads=(), model_call=True):
    """Kiểm tra mọi giới hạn trước khi chạy: dung lượng, quyền chạy lại và số lần gọi mô hình mỗi phút.

    texts, uploads: what the request itself carries (see check_size).
    model_call: whether the request may call the model (and so counts against the per-minute budget)."""
    check_size(texts, uploads)
    if force and not is_manager(user):
        # force skips the cache and runs the model again; a viewer reads the summary that is there.
        raise GuardError('Chỉ quản lý mới chạy lại được bản tóm tắt (force).', 403)
    if model_call:
        try:
            rate_limit_service.check(user, 'summary', int(getattr(settings, 'AI_SUMMARY_RATE_PER_MINUTE', 10)))
        except rate_limit_service.RateLimited as error:
            raise GuardError(str(error), 429) from error
