from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from contract.core.views.http_results import request_data as _body, service_errors
from contract.core.views.access import _get_headers, api_admin_required, api_manager_required
from contract.core.views.http_results import respond
from contract.administration.services import administration_service

@api_admin_required
@service_errors
def api_admin_stats(request):
    return respond(request, administration_service.admin_stats(query=request.GET))

@api_admin_required
def api_admin_export_logs(request):
    import csv
    from django.http import HttpResponse
    rows = administration_service.admin_export_logs_rows(query=request.GET)
    resp = HttpResponse(content_type='text/csv; charset=utf-8-sig')
    resp['Content-Disposition'] = 'attachment; filename="audit_logs.csv"'
    writer = csv.writer(resp)
    writer.writerow(['ID', 'Time', 'Operator', 'Action', 'Contract Code', 'IP Address', 'Payload'])
    for r in rows:
        writer.writerow(r)
    return resp

@api_admin_required
@service_errors
def api_admin_create_user(request):
    if request.method != 'POST':
        from django.http import JsonResponse
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    return respond(request, administration_service.admin_create_user(user=request.user, data=_body(request)))

@api_admin_required
@service_errors
def api_admin_update_user(request, user_id):
    if request.method != 'POST':
        from django.http import JsonResponse
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    return respond(request, administration_service.admin_update_user(user_id, user=request.user, data=_body(request)))

@api_manager_required  # also called from the managers' staff page
@service_errors
def api_admin_delete_user(request, user_id):
    return respond(request, administration_service.admin_delete_user(user_id, user=request.user))

@api_manager_required  # also called from the managers' staff page
@service_errors
def api_admin_retry_user(request, user_id):
    return respond(request, administration_service.admin_retry_user(user_id, user=request.user, data=_body(request), authorization_headers=_get_headers(request)))

@api_admin_required
@service_errors
def api_admin_toggle_ocr(request):
    return respond(request, administration_service.admin_toggle_ocr(user=request.user, method=request.method, data=_body(request), metadata=request.META))


@ensure_csrf_cookie  # the page's switches post with the token from this cookie
@api_admin_required
def admin_dashboard(request):
    """Render the custom Admin Dashboard."""
    return render(request, 'administration/admin_dashboard.html')


@api_admin_required
@service_errors
def api_admin_legal_documents(request):
    return respond(request, administration_service.admin_legal_documents(user=request.user))


@api_admin_required
@service_errors
def api_admin_create_legal(request):
    if request.method != 'POST':
        from django.http import JsonResponse
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    return respond(request, administration_service.admin_create_legal(
        user=request.user, data=request.POST, uploads=request.FILES))


@api_admin_required
@service_errors
def api_admin_update_legal(request, document_id):
    if request.method != 'POST':
        from django.http import JsonResponse
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    data = request.POST if request.FILES or request.POST else _body(request)
    return respond(request, administration_service.admin_update_legal(
        document_id, user=request.user, data=data, uploads=request.FILES))


@api_admin_required
@service_errors
def api_admin_delete_legal(request, document_id):
    if request.method not in ('DELETE', 'POST'):
        from django.http import JsonResponse
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    return respond(request, administration_service.admin_delete_legal(document_id, user=request.user))


@api_admin_required
@service_errors
def api_admin_switch_legal(request, document_id):
    if request.method != 'POST':
        from django.http import JsonResponse
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    return respond(request, administration_service.admin_switch_legal(document_id, user=request.user, data=_body(request),
                                                                      metadata=request.META))


@api_admin_required
@service_errors
def api_admin_tags(request):
    return respond(request, administration_service.admin_tags())


@api_admin_required
@service_errors
def api_admin_create_tag(request):
    if request.method != 'POST':
        from django.http import JsonResponse
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    return respond(request, administration_service.admin_create_tag(data=_body(request)))


@api_admin_required
@service_errors
def api_admin_update_tag(request, tag_id):
    if request.method != 'POST':
        from django.http import JsonResponse
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    return respond(request, administration_service.admin_update_tag(tag_id, data=_body(request)))


@api_admin_required
@service_errors
def api_admin_delete_tag(request, tag_id):
    if request.method not in ('DELETE', 'POST'):
        from django.http import JsonResponse
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    return respond(request, administration_service.admin_delete_tag(tag_id))
