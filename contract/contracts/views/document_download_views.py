from contract.core.views.http_results import service_errors
from contract.core.views.access import api_login_required, api_manager_required
from contract.core.views.http_results import respond
from contract.contracts.services import document_download_service

@api_manager_required
@service_errors
def api_download_file(request, file_id):
    return respond(request, document_download_service.download_file(file_id, user=request.user, content_type=request.content_type))

@api_manager_required
@service_errors
def api_download_contract_pdf(request, contract_id):
    return respond(request, document_download_service.download_contract_pdf(contract_id, user=request.user, query=request.GET))

@api_login_required
@service_errors
def api_contract_pages(request, contract_id):
    return respond(request, document_download_service.contract_pages(contract_id, user=request.user, query=request.GET))

@api_login_required
@service_errors
def api_contract_page_image(request, contract_id, page_number):
    return respond(request, document_download_service.contract_page_image(contract_id, page_number, user=request.user, query=request.GET))
