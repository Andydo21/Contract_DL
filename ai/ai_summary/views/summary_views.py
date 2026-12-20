"""HTTP views of the contract summary service: plain text or an uploaded PDF/DOCX/TXT file in, a structured,
source-verified summary out. The work is in services/summary_service.py; these views only read the request,
check it and map errors to status codes (400 bad input, 422 unreadable file or bad option, 502 model failure)."""
import json
import logging

from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST
from pydantic import ValidationError

from ai.ai_summary.schemas import CompareRequest, RenderOptions, SummarizeRequest
from ai.ai_summary.services import insights_service as insights
from ai.ai_summary.services import llm_service as llm
from ai.ai_summary.services import reader_service as reader
from ai.ai_summary.services import request_guard
from ai.ai_summary.services import summary_service as services
from contract.core.services.access_service import is_admin
from contract.core.views.access import api_login_required

logger = logging.getLogger('ai_summary')


# ========================================================================================
# DÙNG CHUNG: lỗi, đọc yêu cầu, giới hạn
# ========================================================================================


# Được gọi bởi: summary_api, json_body, read_upload
class RequestError(Exception):
    """Lỗi khi yêu cầu gửi lên không hợp lệ."""

    def __init__(self, message, status):
        """Lưu thông báo và mã trạng thái HTTP."""
        super().__init__(message)
        self.status = status


# Được gọi bởi: summarize_contract, compare_versions, prepare_contract, read_file, file_sections,
#   summarize_file, compare_files
def summary_api(view):
    """Bọc các API tóm tắt, đổi lỗi thành phản hồi JSON.

    Map the service's errors to JSON responses ({'detail': ...} with the status codes listed above)."""
    def wrapped(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except (RequestError, request_guard.GuardError) as error:
            return JsonResponse({'detail': str(error)}, status=error.status)
        except ValidationError as error:
            return JsonResponse({'detail': error.errors(include_url=False)}, status=422, json_dumps_params={'default': str})
        except reader.ReadError as error:
            return JsonResponse({'detail': str(error)}, status=422)
        except ValueError as error:
            return JsonResponse({'detail': str(error)}, status=400)
        except llm.LLMError as error:
            logger.warning('summary model failed: %s', error)
            return JsonResponse({'detail': str(error)}, status=502)
    wrapped.__name__ = view.__name__
    wrapped.__doc__ = view.__doc__
    return wrapped


# Được gọi bởi: summarize_contract, compare_versions, prepare_contract
def json_body(request):
    """Đọc dữ liệu JSON của yêu cầu."""
    try:
        return json.loads(request.body or b'{}')
    except (ValueError, UnicodeDecodeError):
        raise RequestError('Body must be JSON.', 400)


# Được gọi bởi: read_file, file_sections, summarize_file, compare_files
def read_upload(request, field):
    """Kiểm tra dung lượng rồi đọc chữ từ tệp tải lên."""
    upload = request.FILES.get(field)
    if upload is None:
        raise RequestError(f'Missing file field "{field}".', 422)
    request_guard.check(request.user, uploads=[upload], model_call=False)  # before reading it into memory
    return services.read_document(upload.read(), upload.name or '')


# Được gọi bởi: summarize_contract, compare_versions, summarize_file, compare_files
def guard(request, force=False, texts=(), fields=()):
    """Kiểm tra giới hạn trước khi chạy một API có thể gọi mô hình.

    Size, force and per-minute limits for a route that may call the model; checked before any work."""
    request_guard.check(request.user, force=force, texts=texts, uploads=[request.FILES.get(f) for f in fields])


# Được gọi bởi: summarize_file, compare_files
def form_options(request):
    """Đọc tuỳ chọn hiển thị từ form."""
    return RenderOptions(length=request.POST.get('length', 'detailed'),
                         explain_terms=request.POST.get('explain_terms', 'false').lower() in ('1', 'true', 'yes', 'on'))


# Được gọi bởi: summarize_file, compare_files
def form_flag(request, name):
    """Đọc một ô bật/tắt từ form."""
    return request.POST.get(name, 'false').lower() in ('1', 'true', 'yes', 'on')


# Được gọi bởi: read_file, summarize_file, compare_files
def source_info(document):
    """Thông tin về tệp đã đọc, không kèm nội dung.

    What was read from the file, without the text itself."""
    return {k: v for k, v in document.items() if k != 'text'}


# ========================================================================================
# API nhận văn bản (JSON)
# ========================================================================================


# Được gọi bởi: đường dẫn web "api/ai/summary/summarize/"
@require_POST
@api_login_required
@summary_api
def summarize_contract(request):
    """API tóm tắt một văn bản gửi lên dạng chữ.

    Summary of a plain text (JSON: text, contract_metadata, length, explain_terms, force, model)."""
    payload = SummarizeRequest(**json_body(request))
    guard(request, payload.force, [payload.text])
    return JsonResponse(services.summarize(payload.text, payload.contract_metadata, payload.force, payload.model,
                                           payload.length, payload.explain_terms))


# Được gọi bởi: đường dẫn web "api/ai/summary/compare/"
@require_POST
@api_login_required
@summary_api
def compare_versions(request):
    """API so sánh hai văn bản gửi lên dạng chữ.

    Summaries of two versions (or a contract and its amended text) and the field-level changes."""
    payload = CompareRequest(**json_body(request))
    guard(request, payload.force, [payload.old_text, payload.new_text])
    return JsonResponse(services.compare(payload.old_text, payload.new_text, payload.force, payload.model,
                                         payload.length, payload.explain_terms))


# Được gọi bởi: đường dẫn web "api/ai/summary/prepare/"
@require_POST
@api_login_required
@summary_api
def prepare_contract(request):
    """API xem trước văn bản sẽ được chia thế nào, không gọi mô hình.

    Sections, facts and chunk plan for a text; no model call."""
    payload = SummarizeRequest(**json_body(request))
    request_guard.check(request.user, texts=[payload.text], model_call=False)
    return JsonResponse(services.prepare(payload.text))


# ========================================================================================
# API nhận tệp tải lên
# ========================================================================================


# Được gọi bởi: đường dẫn web "api/ai/summary/read/"
@require_POST
@api_login_required
@summary_api
def read_file(request):
    """API đọc chữ từ tệp và xem trước cách chia, không gọi mô hình.

    Text read from a PDF/DOCX/TXT file plus the chunk plan; no model call."""
    document = read_upload(request, 'file')
    return JsonResponse({'source': source_info(document), 'text': document['text'],
                         'prepare': services.prepare(document['text']),
                         'preliminary': insights.preliminary(document['text']), 'suggest': insights.suggest(document['text'])})


# Được gọi bởi: đường dẫn web "api/ai/summary/sections/"
@require_POST
@api_login_required
@summary_api
def file_sections(request):
    """Clause text by the label summaries cite ("Điều 3"), so a citation can open the source; no model call."""
    return JsonResponse({'sections': services.sections_by_label(read_upload(request, 'file')['text'])})


# Được gọi bởi: đường dẫn web "api/ai/summary/summarize-file/"
@require_POST
@api_login_required
@summary_api
def summarize_file(request):
    """API tóm tắt một tệp tải lên.

    Read an uploaded file and summarize it."""
    options = form_options(request)
    guard(request, form_flag(request, 'force'), fields=['file'])
    document = read_upload(request, 'file')
    metadata = json.loads(request.POST.get('contract_metadata') or '{}')
    result = services.summarize(document['text'], metadata, form_flag(request, 'force'), request.POST.get('model') or None,
                                options.length, options.explain_terms)
    return JsonResponse({**result, 'source': source_info(document)})


# Được gọi bởi: đường dẫn web "api/ai/summary/compare-files/"
@require_POST
@api_login_required
@summary_api
def compare_files(request):
    """API so sánh hai tệp tải lên."""
    options = form_options(request)
    guard(request, form_flag(request, 'force'), fields=['old_file', 'new_file'])
    old, new = read_upload(request, 'old_file'), read_upload(request, 'new_file')
    result = services.compare(old['text'], new['text'], form_flag(request, 'force'), request.POST.get('model') or None,
                              options.length, options.explain_terms)
    return JsonResponse({**result, 'old_source': source_info(old), 'new_source': source_info(new)})


# ========================================================================================
# TÌNH TRẠNG dịch vụ
# ========================================================================================


# Được gọi bởi: đường dẫn web "api/ai/summary/health/"
@require_GET
def health_check(request):
    """API kiểm tra mô hình tóm tắt và OCR có dùng được không."""
    connected = llm.is_connected()
    # Open for monitoring, so the address of the model server (an internal URL) is shown to administrators only.
    show_url = request.user.is_authenticated and is_admin(request.user)
    return JsonResponse({
        'status': 'healthy' if connected else 'degraded',
        **({'llm_url': llm.base_url() or None} if show_url else {}),
        'model': llm.model_id(),
        'analysis_version': services.analysis_version(),
        'llm_connected': connected,
        'ocr_available': reader.ocr_available(),
    }, status=200 if connected else 503)
