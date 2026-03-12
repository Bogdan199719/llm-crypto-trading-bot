from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.database import get_session_factory
from app.models.system_event import SystemEvent
from app.utils.enums import EventType
from app.utils.redis_client import clear_auth_failures, get_auth_failure_count, record_auth_failure
from app.web.auth import (
    SESSION_COOKIE,
    SESSION_MAX_AGE,
    build_session_value,
    check_credentials,
    is_authenticated,
)

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")
LOGIN_LIMIT = 5
LOGIN_WINDOW_SECONDS = 900


def _client_fingerprint(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    host = forwarded or (request.client.host if request.client else "unknown")
    return host or "unknown"


async def _log_login_failure(request: Request, username: str, detail: str) -> None:
    factory = get_session_factory()
    async with factory() as db:
        db.add(
            SystemEvent(
                event_type=EventType.LOGIN_FAILED.value,
                actor=f"web:{_client_fingerprint(request)}",
                description=detail,
                context={"username": username[:100], "path": str(request.url.path)},
            )
        )
        await db.commit()


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if is_authenticated(request):
        return RedirectResponse("/web/dashboard", status_code=303)
    return templates.TemplateResponse(
        "login.html",
        {"request": request, "error": None, "last_username": ""},
    )


@router.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    fingerprint = _client_fingerprint(request)
    failures = await get_auth_failure_count("web", fingerprint)
    if failures >= LOGIN_LIMIT:
        return templates.TemplateResponse(
            "login.html",
            {
                "request": request,
                "error": "Слишком много неуспешных попыток входа. Повторите позже.",
                "last_username": username,
            },
            status_code=429,
        )

    if check_credentials(username, password):
        await clear_auth_failures("web", fingerprint)
        response = RedirectResponse("/web/dashboard", status_code=303)
        response.set_cookie(
            SESSION_COOKIE,
            build_session_value(username),
            httponly=True,
            samesite="strict",
            max_age=SESSION_MAX_AGE,
            secure=request.url.scheme == "https",
        )
        return response

    count = await record_auth_failure("web", fingerprint, LOGIN_WINDOW_SECONDS)
    await _log_login_failure(
        request,
        username,
        f"Неуспешный вход в админку ({count}/{LOGIN_LIMIT})",
    )
    return templates.TemplateResponse(
        "login.html",
        {
            "request": request,
            "error": "Неверный логин или пароль.",
            "last_username": username,
        },
        status_code=401,
    )


@router.get("/logout")
async def logout():
    response = RedirectResponse("/web/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, samesite="strict")
    return response
