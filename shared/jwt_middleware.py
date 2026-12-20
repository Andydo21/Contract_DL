"""
Shared JWT validation for all RiskDL services.
Single source of truth — mounted into every container via Docker volume.

Django services: register JWTMiddleware (and optionally JWTUserMiddleware for main web) in settings.MIDDLEWARE:
    'shared.jwt_middleware.JWTMiddleware'
    'shared.jwt_middleware.JWTUserMiddleware'
"""

import os
import jwt as pyjwt
from pathlib import Path
from dotenv import load_dotenv

# Auto-load root .env (parent of the shared/ directory) to sync SECRET_KEY
shared_dir = Path(__file__).resolve().parent
env_path = shared_dir.parent / ".env"
if env_path.exists():
    load_dotenv(env_path)

SECRET_KEY = os.environ.get("SECRET_KEY", "django-insecure-default-change-me")
ALGORITHM = "HS256"


def decode_token(token: str) -> dict:
    """Decode and validate a JWT token. Raises jwt.ExpiredSignatureError or jwt.InvalidTokenError."""
    return pyjwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])


def extract_bearer(auth_header: str) -> str | None:
    """Extract token string from 'Bearer <token>' header. Returns None if missing/malformed."""
    if auth_header and auth_header.startswith("Bearer "):
        return auth_header[7:].strip()
    return None


# ── Django middleware ──────────────────────────────────────────────────────────

class JWTMiddleware:
    """
    Lightweight Django middleware — validates JWT and attaches payload to request.
    Does DB user lookup for the main web if the 'contract.contracts' app is installed.
    Safe for stateless microservices without a User database.

    Sets on request:
      - jwt_payload   : dict  — full decoded token payload
      - jwt_user_id   : int   — user ID from token
      - jwt_username  : str   — username from token
      - jwt_role      : str   — role from token
      - _jwt_user     : User  — DB User object (only on main web if user exists)
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        """Gắn người dùng vào request theo token; dịch vụ phụ không có token thì thử phiên đăng nhập của web."""
        from django.apps import apps

        main_web = apps.is_installed("contract.contracts")
        if not _attach_token_user(request, main_web) and not main_web:
            _attach_session_user(request)
        return self.get_response(request)


class LightweightRole:
    """Vai trò chỉ có tên, dùng ở dịch vụ không có bảng vai trò."""

    def __init__(self, name):
        self.role_name = name

    def __str__(self):
        return self.role_name


class LightweightUser:
    """Người dùng dựng từ token hoặc phiên đăng nhập, dùng ở dịch vụ không có bảng người dùng."""

    is_authenticated = True
    is_anonymous = False

    def __init__(self, uid, username, role_name, company_id, is_superuser=False):
        self.id = self.pk = uid
        self.username = username
        self.is_superuser = is_superuser
        self.company_id = company_id
        self.role = LightweightRole(role_name or "USER")


def _attach_token_user(request, main_web):
    """Đọc token trong header hoặc cookie rồi gắn người dùng; trả về đã gắn được hay chưa."""
    bearer = extract_bearer(request.headers.get("Authorization", ""))
    token = bearer or request.COOKIES.get("jwt_token") or request.COOKIES.get("access_token")
    if not token:
        return False
    try:
        payload = decode_token(token)
        request.jwt_payload      = payload
        # The system identity is user 0, so a missing ID must not be tested by truthiness.
        request.jwt_user_id      = payload.get("user_id", payload.get("id"))
        request.jwt_username     = payload.get("username", "")
        request.jwt_role         = payload.get("role", "USER")
        request.jwt_company_id   = payload.get("company_id")
        request.jwt_is_superuser = payload.get("is_superuser", False)
        # Cookie authentication must retain CSRF protection.
        request._dont_enforce_csrf_checks = bool(bearer)
        if main_web:
            from contract.accounts.repositories.user_repository import UserRepository
            request.user = request._jwt_user = UserRepository.get_by_id(request.jwt_user_id)
        else:
            request.user = LightweightUser(request.jwt_user_id, request.jwt_username, request.jwt_role,
                                           request.jwt_company_id, request.jwt_is_superuser)
        return True
    except Exception:  # expired or forged token, or a user deleted since: the request stays anonymous
        return False


def _attach_session_user(request):
    """Gắn người dùng theo phiên đăng nhập của web chính (cookie sessionid)."""
    session_key = request.COOKIES.get("sessionid")
    if not session_key:
        return
    try:
        from django.contrib.sessions.backends.db import SessionStore
        from shared.session_repository import session_data, session_user

        stored = session_data(session_key)
        user_id = SessionStore().decode(stored).get('_auth_user_id') if stored else None
        found = session_user(user_id) if user_id else None
        if found:
            uid, username, role, company_id, is_superuser = found
            request.user = LightweightUser(uid, username, role, company_id, is_superuser)
            request.jwt_user_id = uid
            request.jwt_username = username
            request.jwt_role = role
            request.jwt_company_id = company_id
            request.jwt_is_superuser = is_superuser
    except Exception:  # an unreadable session means not signed in
        pass


class JWTUserMiddleware:
    """
    Restores the JWT-authenticated user onto request.user AFTER
    Django's AuthenticationMiddleware overwrites it.
    Only needed on main web service.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if hasattr(request, "_jwt_user"):
            request.user = request._jwt_user
        return self.get_response(request)


# ── Token generation helpers for inter-service communication ────────────────────

import datetime

def generate_token(user_id, username: str, role: str, expires_in_hours: int = 24) -> str:
    """Generate a JWT token signed with the shared SECRET_KEY."""
    payload = {
        "user_id": user_id,
        "username": username,
        "role": role,
        "exp": datetime.datetime.utcnow() + datetime.timedelta(hours=expires_in_hours),
        "iat": datetime.datetime.utcnow(),
    }
    return pyjwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)

def get_auth_header(user_id, username: str, role: str) -> dict:
    """Get request headers with JWT Bearer authorization."""
    token = generate_token(user_id, username, role)
    return {"Authorization": f"Bearer {token}"}

def get_user_auth_header(user) -> dict:
    """Short-lived token carrying one signed-in user's real identity to another service."""
    payload = {
        "user_id": user.pk,
        "username": user.username,
        "role": user.role.role_name if user.role else "USER",
        "company_id": user.company_id,
        "is_superuser": user.is_superuser,
        "exp": datetime.datetime.utcnow() + datetime.timedelta(minutes=5),
        "iat": datetime.datetime.utcnow(),
    }
    return {"Authorization": "Bearer " + pyjwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)}


def get_system_auth_header() -> dict:
    """Get system-level authorization header."""
    return get_auth_header(0, "system", "ADMIN")
