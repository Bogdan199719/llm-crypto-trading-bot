from __future__ import annotations

import secrets

from fastapi import Request
from itsdangerous import BadSignature, BadTimeSignature, URLSafeTimedSerializer

from app.config import get_settings

SESSION_COOKIE = "bot_session"
SESSION_MAX_AGE = 86400 * 7


def get_serializer() -> URLSafeTimedSerializer:
    settings = get_settings()
    return URLSafeTimedSerializer(settings.WEB_SECRET_KEY, salt="web-admin-session")


def check_credentials(username: str, password: str) -> bool:
    settings = get_settings()
    return secrets.compare_digest(username, settings.ADMIN_USERNAME) and secrets.compare_digest(
        password, settings.ADMIN_PASSWORD
    )


def build_session_value(username: str) -> str:
    return get_serializer().dumps({"username": username})


def get_session_username(request: Request) -> str | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    try:
        data = get_serializer().loads(token, max_age=SESSION_MAX_AGE)
    except (BadSignature, BadTimeSignature):
        return None
    username = data.get("username")
    return username if isinstance(username, str) and username else None


def is_authenticated(request: Request) -> bool:
    return get_session_username(request) is not None
