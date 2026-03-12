"""
Control API endpoints — all require bearer token authentication.
Used by web dashboard and external integrations.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import verify_api_token
from app.database import get_db
from app.models.bot_state import BotState
from app.models.system_event import SystemEvent
from app.services.runtime_settings import get_runtime_settings
from app.utils.enums import EventType

router = APIRouter(
    prefix="/control",
    dependencies=[Depends(verify_api_token)],
)


async def _get_bot_state(db: AsyncSession) -> BotState:
    return await db.get(BotState, 1)


async def _log_event(db: AsyncSession, event_type: EventType, actor: str = "api") -> None:
    db.add(SystemEvent(event_type=event_type.value, actor=actor))


@router.post("/pause")
async def pause(db: AsyncSession = Depends(get_db)):
    bot_state = await _get_bot_state(db)
    if bot_state:
        bot_state.is_paused = True
        await _log_event(db, EventType.PAUSED)
        await db.commit()
    return {"status": "paused"}


@router.post("/resume")
async def resume(db: AsyncSession = Depends(get_db)):
    bot_state = await _get_bot_state(db)
    if bot_state:
        bot_state.is_paused = False
        await _log_event(db, EventType.RESUMED)
        await db.commit()
    return {"status": "resumed"}


@router.post("/safe-mode")
async def enable_safe_mode(db: AsyncSession = Depends(get_db)):
    bot_state = await _get_bot_state(db)
    if bot_state:
        bot_state.is_safe_mode = True
        await _log_event(db, EventType.SAFE_MODE_ENABLED)
        await db.commit()
    return {"status": "safe_mode_enabled"}


@router.post("/live-enable")
async def enable_live(db: AsyncSession = Depends(get_db)):
    settings = await get_runtime_settings(db)
    if settings.BYBIT_TESTNET:
        return {"error": "Cannot enable LIVE mode: BYBIT_TESTNET=true. Disable testnet in runtime settings first."}
    bot_state = await _get_bot_state(db)
    if bot_state:
        old_mode = bot_state.mode
        bot_state.mode = "LIVE"
        await _log_event(db, EventType.LIVE_ENABLED)
        await db.commit()
        return {"status": "live_enabled", "old_mode": old_mode}
    return {"error": "BotState not found"}


@router.post("/live-disable")
async def disable_live(db: AsyncSession = Depends(get_db)):
    bot_state = await _get_bot_state(db)
    if bot_state and bot_state.mode == "LIVE":
        bot_state.mode = "DRY_RUN"
        await _log_event(db, EventType.LIVE_DISABLED)
        await db.commit()
        return {"status": "live_disabled", "mode": "DRY_RUN"}
    return {"status": "not_in_live_mode"}
