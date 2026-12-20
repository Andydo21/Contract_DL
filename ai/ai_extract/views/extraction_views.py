"""Authenticated JSON endpoints; extraction policy and persistence live below the view."""

import json
import logging
from functools import wraps
from django.core.exceptions import ObjectDoesNotExist
from django.http import HttpResponse, JsonResponse
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_http_methods
from ai.ai_extract.services import extraction_service, summary_service

logger = logging.getLogger("ai_extract")


# ========================================================================================
# DÙNG CHUNG: bọc API và đọc JSON
# ========================================================================================


# Được gọi bởi: api_summarize_contract, api_cancel_summary, api_get_summary, api_summary_changes,
#   api_summary_sections, api_summary_overview, api_summary_suggest, api_summary_lab_contract,
#   api_summary_lab_read, api_summary_lab_text, api_summary_lab_file, api_summary_lab_compare,
#   api_summary_lab_health
def extraction_api(method):
    """Bọc API: kiểm tra đăng nhập và đổi lỗi thành JSON."""

    def decorate(view):

        @require_http_methods([method])
        @wraps(view)
        def adapter(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return JsonResponse({"error": "Authentication required."}, status=401)
            try:
                return JsonResponse(view(request, *args, **kwargs))
            except ObjectDoesNotExist:
                return JsonResponse({"error": "Contract, version or clause not found."}, status=404)
            except extraction_service.ExtractionError as error:
                return JsonResponse({"error": str(error)}, status=error.status)
            except (ValueError, TypeError) as error:
                return JsonResponse({"error": str(error)}, status=400)
            except RuntimeError as error:
                logger.exception("AI extraction gateway failed")
                return JsonResponse({"error": str(error)}, status=502)
            except Exception:
                logger.exception("AI extraction failed")
                return JsonResponse({"error": "Internal server error."}, status=500)

        return adapter

    return decorate


# Được gọi bởi: api_summarize_contract, api_cancel_summary, api_summary_lab_text,
#   api_summary_lab_compare
def body(request):
    """Đọc JSON trong yêu cầu."""
    value = json.loads(request.body or "{}")
    if not isinstance(value, dict):
        raise ValueError("JSON body must be an object.")
    return value


# ========================================================================================
# API TÓM TẮT của hợp đồng
# ========================================================================================


# Được gọi bởi: đường dẫn web "contracts/<int:contract_id>/summarize/"
@extraction_api("POST")
def api_summarize_contract(request, contract_id):
    """API tóm tắt hợp đồng."""
    return summary_service.summarize(request.user, contract_id, body(request))


# Được gọi bởi: đường dẫn web "contracts/<int:contract_id>/summary/cancel/"
@extraction_api("POST")
def api_cancel_summary(request, contract_id):
    """API huỷ lượt tóm tắt."""
    return summary_service.cancel(request.user, contract_id, body(request))


# Được gọi bởi: đường dẫn web "contracts/<int:contract_id>/summary/"
@extraction_api("GET")
def api_get_summary(request, contract_id):
    """API lấy bản tóm tắt hiện có."""
    return summary_service.summary(request.user, contract_id, request.GET.get("version_id"))


# Được gọi bởi: đường dẫn web "contracts/<int:contract_id>/summary/changes/"
@extraction_api("GET")
def api_summary_changes(request, contract_id):
    """API so thay đổi với phiên bản khác."""
    return summary_service.changes_from_previous(
        request.user, contract_id, request.GET.get("version_id"), request.GET.get("against")
    )


# Được gọi bởi: đường dẫn web "contracts/<int:contract_id>/summary/sections/"
@extraction_api("GET")
def api_summary_sections(request, contract_id):
    """API các mục của hợp đồng."""
    return summary_service.clause_sections(request.user, contract_id, request.GET.get("version_id"))


# Được gọi bởi: đường dẫn web "contracts/<int:contract_id>/summary/export/"
@require_http_methods(["GET"])
def api_summary_export(request, contract_id):
    """Tải bản tóm tắt dạng Word."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)
    try:
        name, content = summary_service.export_docx(
            request.user,
            contract_id,
            request.GET.get("version_id"),
            summary_service.render_options(request.GET),
        )
    except ObjectDoesNotExist:
        return JsonResponse({"error": "Contract or version not found."}, status=404)
    except extraction_service.ExtractionError as error:
        return JsonResponse({"error": str(error)}, status=error.status)
    except (ValueError, TypeError) as error:  # a version_id that is not a number
        return JsonResponse({"error": str(error)}, status=400)
    except RuntimeError as error:  # another view has to be rendered by ai_summary, which is down
        return JsonResponse({"error": str(error)}, status=502)
    response = HttpResponse(
        content,
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    response["Content-Disposition"] = content_disposition_header(True, name)
    return response


# Được gọi bởi: đường dẫn web "summaries/overview/"
@extraction_api("GET")
def api_summary_overview(request):
    """API tình trạng tóm tắt của các hợp đồng."""
    return summary_service.summary_overview(request.user)


# Được gọi bởi: đường dẫn web "contracts/<int:contract_id>/summary/suggest/"
@extraction_api("GET")
def api_summary_suggest(request, contract_id):
    """API gợi ý mã, tên, ngày, giá trị hợp đồng đọc từ chính tài liệu."""
    return summary_service.metadata_suggestions(
        request.user, contract_id, request.GET.get("version_id")
    )


# ========================================================================================
# API PHÒNG THỬ TÓM TẮT
# ========================================================================================


# Được gọi bởi: đường dẫn web "summary-lab/contracts/<int:contract_id>/"
@extraction_api("GET")
def api_summary_lab_contract(request, contract_id):
    """API phòng thử: nội dung một hợp đồng để thử tóm tắt."""
    return summary_service.summary_lab_contract(request.user, contract_id)


# Được gọi bởi: đường dẫn web "summary-lab/read/"
@extraction_api("POST")
def api_summary_lab_read(request):
    """API phòng thử: đọc chữ từ tệp hoặc văn bản gửi lên."""
    return summary_service.summary_lab_read(request.user, request.FILES.get("file"), request.POST.get("text"))


# Được gọi bởi: đường dẫn web "summary-lab/text/"
@extraction_api("POST")
def api_summary_lab_text(request):
    """API phòng thử: tóm tắt một đoạn văn bản."""
    return summary_service.summary_lab_text(request.user, body(request))


# Được gọi bởi: đường dẫn web "summary-lab/file/"
@extraction_api("POST")
def api_summary_lab_file(request):
    """API phòng thử: tóm tắt một tệp gửi lên."""
    return summary_service.summary_lab_file(request.user, request.FILES.get("file"), request.POST)


# Được gọi bởi: đường dẫn web "summary-lab/compare/"
@extraction_api("POST")
def api_summary_lab_compare(request):
    """API phòng thử: so thay đổi giữa hai phiên bản hoặc hai văn bản."""
    return summary_service.summary_lab_compare(request.user, body(request))


# Được gọi bởi: đường dẫn web "summary-lab/health/"
@extraction_api("GET")
def api_summary_lab_health(request):
    """API tình trạng dịch vụ tóm tắt."""
    return summary_service.summary_lab_health(request.user)
