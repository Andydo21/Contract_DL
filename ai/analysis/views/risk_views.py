from contract.core.views.http_results import request_data as _body, service_errors
from contract.core.views.http_results import respond
from contract.core.views.access import api_login_required
from ai.analysis.services import risk_service


# Được gọi bởi: đường dẫn web "api/risks/"
@api_login_required
@service_errors
def api_risks_list(request):
    """API xem hoặc thêm luật rủi ro."""
    return respond(
        request,
        risk_service.risks_list(user=request.user, method=request.method, data=_body(request)),
    )


# Được gọi bởi: đường dẫn web "api/risks/proposed/"
@api_login_required
@service_errors
def api_proposed_risks(request):
    """API xem và duyệt các rủi ro mô hình đề xuất."""
    return respond(
        request,
        risk_service.proposed_risks(user=request.user, method=request.method, data=_body(request)),
    )
