import secrets

from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_db
from app.models.system_event import SystemEvent
from app.utils.enums import EventType
from app.utils.redis_client import clear_auth_failures, get_auth_failure_count, record_auth_failure

bearer_scheme = HTTPBearer(auto_error=False)
API_AUTH_LIMIT = 10
API_AUTH_WINDOW_SECONDS = 600


def _client_fingerprint(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    host = forwarded or (request.client.host if request.client else "unknown")
    return host or "unknown"


async def _log_auth_failure(db: AsyncSession, actor: str, detail: str, path: str) -> None:
    db.add(
        SystemEvent(
            event_type=EventType.API_AUTH_FAILED.value,
            actor=actor,
            description=detail,
            context={"path": path},
        )
    )
    await db.commit()


async def verify_api_token(
    request: Request,
    db: AsyncSession = Depends(get_db),
    credentials: HTTPAuthorizationCredentials | None = Security(bearer_scheme),
) -> None:
    settings = get_settings()
    fingerprint = _client_fingerprint(request)
    failures = await get_auth_failure_count("api", fingerprint)
    if failures >= API_AUTH_LIMIT:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Слишком много неуспешных попыток авторизации API. Повторите позже.",
        )

    if credentials and secrets.compare_digest(credentials.credentials, settings.ADMIN_API_TOKEN):
        await clear_auth_failures("api", fingerprint)
        return

    count = await record_auth_failure("api", fingerprint, API_AUTH_WINDOW_SECONDS)
    await _log_auth_failure(
        db,
        actor=f"api:{fingerprint}",
        detail=f"Неуспешная bearer-аутентификация ({count}/{API_AUTH_LIMIT})",
        path=str(request.url.path),
    )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing API token",
        headers={"WWW-Authenticate": "Bearer"},
    )
