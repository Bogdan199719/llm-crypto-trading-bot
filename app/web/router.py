from fastapi import APIRouter
from fastapi.responses import RedirectResponse

from app.web.pages import dashboard, login

web_router = APIRouter()

web_router.include_router(login.router)
web_router.include_router(dashboard.router)


@web_router.get("/")
async def web_root():
    return RedirectResponse("/web/dashboard")
