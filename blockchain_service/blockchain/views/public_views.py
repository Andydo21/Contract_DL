"""API mở, không cần token: chứng thư gốc, danh sách thu hồi và kiểm tra sức khỏe."""

from django.http import HttpResponse, JsonResponse

from blockchain.repositories.book_repository import BookRepository as repo
from blockchain.services import certificate_service


# Được gọi bởi: đường dẫn web "ca/root.pem"
def ca_root_pem(request):
    """Tải chứng thư gốc của CA nội bộ."""
    return HttpResponse(certificate_service.root_cert_pem(), content_type='application/x-pem-file')


# Được gọi bởi: đường dẫn web "ca/crl.pem"
def ca_crl_pem(request):
    """Tải danh sách chứng thư đã thu hồi (CRL)."""
    return HttpResponse(certificate_service.build_crl_pem(repo.revoked_certificates()), content_type='application/pkix-crl')


# Được gọi bởi: đường dẫn web "health/"
def health_check(request):
    """Báo database và Fabric Gateway có đang hoạt động không."""
    import os
    import requests
    database_ok = False
    fabric_ok = False
    try:
        repo.ping()
        database_ok = True
    except Exception:
        pass
    try:
        response = requests.get(os.getenv('FABRIC_GATEWAY_URL', 'http://localhost:5000') + '/health', timeout=7)
        fabric_ok = response.ok and response.json().get('status') == 'healthy'
    except (requests.RequestException, ValueError):
        pass
    healthy = database_ok and fabric_ok
    return JsonResponse({"status": "healthy" if healthy else "degraded",
        "service": "blockchain-django-service", "database_connected": database_ok,
        "fabric_connected": fabric_ok}, status=200 if healthy else 503)
