from django.shortcuts import render
from contract.core.views.access import manager_required
from contract.core.views.http_results import request_data as _body, service_errors
from contract.core.views.access import api_manager_required, api_login_required
from contract.core.views.http_results import respond
from ai.analysis.services import analysis_service


# Được gọi bởi: đường dẫn web "api/contracts/<int:contract_id>/analyze/"
@api_login_required
@service_errors
def api_analyze_contract(request, contract_id):
    """API yêu cầu phân tích rủi ro một hợp đồng."""
    return respond(
        request,
        analysis_service.analyze_contract(
            contract_id,
            user=request.user,
            method=request.method,
            data=_body(request),
            form=request.POST,
            query=request.GET,
        ),
    )


# Được gọi bởi: đường dẫn web "api/analyses/<int:analysis_id>/review/"
@api_login_required
@service_errors
def api_submit_review(request, analysis_id):
    """API gửi đánh giá của chuyên gia pháp lý."""
    return respond(
        request,
        analysis_service.submit_review(
            analysis_id, method=request.method, data=_body(request), user=request.user
        ),
    )


# Được gọi bởi: đường dẫn web "api/analyses/"
@api_manager_required
@service_errors
def api_analyses_list(request):
    """API lấy danh sách các lần phân tích."""
    return respond(
        request,
        analysis_service.analyses_list(
            user=request.user, method=request.method, data=_body(request)
        ),
    )


# Được gọi bởi: đường dẫn web "analyses/"
@manager_required
def analysis_history(request):
    """Trang lịch sử phân tích.

    Render the AI analysis history page."""
    return render(request, "analysis/analysis_history.html")
