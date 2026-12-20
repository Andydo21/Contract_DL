"""HTML and JSON adapters for the A3 extraction pipeline."""

import json
from functools import wraps
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST, require_GET
from ai.ai_extract.services import bulk_service, layout_service


# ========================================================================================
# DÙNG CHUNG: đổi lỗi thành trang 404 hoặc JSON
# ========================================================================================


# Được gọi bởi: page_inspector, summary_lab, api_extraction_status, api_cancel_extraction,
#   api_start_bulk, api_bulk_status, api_cancel_bulk
def page_errors(view):
    """Bọc view: đổi lỗi thành trang 404 hoặc JSON 400."""
    @wraps(view)
    def adapter(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except ObjectDoesNotExist as error:
            raise Http404("Contract version or extraction page not found.") from error
        except ValueError as error:
            return JsonResponse({"success": False, "error": str(error)}, status=400)

    return adapter


# ========================================================================================
# TRANG WEB
# ========================================================================================


# Được gọi bởi: đường dẫn web "ai-extract/contracts/<int:contract_id>/pages/<int:page_number>/"
@login_required
@page_errors
def page_inspector(request, contract_id, page_number):
    """Trang xem chi tiết một trang đã trích xuất."""
    return render(
        request,
        "document_viewer/page_inspector.html",
        layout_service.inspect_page(
            request.user,
            contract_id,
            page_number,
            request.GET.get("version_id"),
            request.GET.get("graph_relation", "all"),
            request.GET.get("graph_offset", "0"),
            request.GET.get("graph_node"),
            request.GET.get("run_id"),
        ),
    )


# Được gọi bởi: đường dẫn web "ai-extract/summary-lab/"
@login_required
@page_errors
def summary_lab(request):
    """Trang phòng thử tóm tắt, chỉ dành cho quản trị.

    Test screen for the contract summary: a pasted text, an uploaded file, two versions or a stored contract.
    Admins only: it shows the pipeline's internals (chunks, cache, confidence)."""
    from contract.core.services.access_service import is_admin
    from ai.ai_extract.services import summary_service

    if not is_admin(request.user):
        raise PermissionDenied("Summary Lab chỉ dành cho quản trị viên.")
    return render(
        request, "document_viewer/summary_lab.html", summary_service.summary_lab_page(request.user)
    )


# ========================================================================================
# API TRÍCH XUẤT của một hợp đồng
# ========================================================================================


# Được gọi bởi: đường dẫn web "contracts/<int:contract_id>/extraction-status/"
@require_GET
@login_required
@page_errors
def api_extraction_status(request, contract_id):
    """API trạng thái trích xuất."""
    return JsonResponse(layout_service.get_extraction_status(request.user, contract_id))


# Được gọi bởi: đường dẫn web "contracts/<int:contract_id>/extraction/cancel/"
@require_POST
@login_required
@page_errors
def api_cancel_extraction(request, contract_id):
    """API huỷ lượt trích xuất đang chạy."""
    try:
        found = bulk_service.cancel_extraction(request.user, contract_id)
    except PermissionDenied as error:
        return JsonResponse(dict(success=False, error=str(error)), status=403)
    if not found:
        return JsonResponse(dict(success=False, error="Không có lượt trích xuất nào đang chạy"), status=409)
    return JsonResponse(dict(success=True))


# ========================================================================================
# API JOB HÀNG LOẠT
# ========================================================================================


# Được gọi bởi: api_start_bulk, api_bulk_status, api_cancel_bulk
def bulk_payload(job):
    """Thông tin job trả về cho giao diện.

    What the dashboard shows of a bulk job; the process id and owner stay on the server."""
    if job is None:
        return dict(success=True, job=None)
    return dict(
        success=True,
        job={
            k: job[k]
            for k in ("id", "mode", "status", "items", "done", "error", "created_at", "updated_at")
            if k in job
        },
    )


# Được gọi bởi: đường dẫn web "bulk/"
@require_POST
@login_required
@page_errors
def api_start_bulk(request):
    """API bắt đầu job hàng loạt."""
    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        raise ValueError("Invalid JSON request")
    if not isinstance(body, dict):
        raise ValueError("Expected a JSON object")
    try:
        job = bulk_service.start(request.user, body.get("contract_ids"), body.get("mode"))
    except PermissionDenied as error:
        return JsonResponse(dict(success=False, error=str(error)), status=403)
    return JsonResponse(bulk_payload(job), status=202)


# Được gọi bởi: đường dẫn web "bulk/<str:job_id>/", đường dẫn web "bulk/status/"
@require_GET
@login_required
@page_errors
def api_bulk_status(request, job_id=None):
    """API trạng thái job hàng loạt."""
    if job_id is None:
        return JsonResponse(
            bulk_payload(bulk_service.active_job() or bulk_service.latest_job(request.user))
        )
    job = bulk_service.read_job(job_id)
    if job.get("user_id") != request.user.pk and not request.user.is_superuser:
        raise Http404("Bulk job not found")
    return JsonResponse(bulk_payload(job))


# Được gọi bởi: đường dẫn web "bulk/<str:job_id>/cancel/"
@require_POST
@login_required
@page_errors
def api_cancel_bulk(request, job_id):
    """API huỷ job hàng loạt."""
    try:
        job = bulk_service.cancel_job(request.user, job_id)
    except PermissionDenied as error:
        return JsonResponse(dict(success=False, error=str(error)), status=403)
    return JsonResponse(bulk_payload(job))
