"""4 API nội bộ để web chính ghi sổ. URL của từng API nằm trong blockchain/urls.py."""
import hmac
import json
import os

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from blockchain.services import book_service


# Được gọi bởi: POST /book/operations/
@csrf_exempt
@require_POST
def record_operation(request):
    """Ghi giao dịch ký hoặc ghi hash mà Fabric đã xác nhận."""
    return save_to_book(request, book_service.record_operation)


# Được gọi bởi: POST /book/verifications/
@csrf_exempt
@require_POST
def record_verification(request):
    """Ghi kết quả một lần kiểm tra hợp đồng có bị sửa không."""
    return save_to_book(request, book_service.record_verification)


# Được gọi bởi: POST /book/credentials/
@csrf_exempt
@require_POST
def record_credential(request):
    """Ghi trạng thái khóa ký của người dùng (đang dùng, thu hồi...)."""
    return save_to_book(request, book_service.record_credential)


# Được gọi bởi: POST /book/users/
@csrf_exempt
@require_POST
def register_user(request):
    """Đăng ký người dùng và cấp chứng thư."""
    return save_to_book(request, book_service.register_user)


# Được gọi bởi: record_operation, record_verification, record_credential, register_user
def save_to_book(request, save):
    """Phần chung của 4 API: kiểm tra token, đọc JSON, gọi hàm save của book_service, trả JSON."""
    expected_token = os.environ.get('LEDGER_BOOK_TOKEN', '')
    sent_token = request.headers.get('X-Ledger-Book-Token', '')
    if not expected_token or not hmac.compare_digest(sent_token, expected_token):
        return JsonResponse({'error': 'Service authentication required'}, status=401)

    try:
        data = json.loads(request.body)
        result = save(data)
    except (KeyError, ValueError, TypeError) as error:
        return JsonResponse({'error': f'{type(error).__name__}: {error}'}, status=400)
    return JsonResponse({'status': 'success', **result})
