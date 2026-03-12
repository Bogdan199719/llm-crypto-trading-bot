from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import verify_api_token
from app.database import get_db
from app.models.bot_state import BotState
from app.services.position_sync_service import build_position_sync_snapshot
from app.services.runtime_settings import get_runtime_settings
from app.utils.redis_client import redis_ping

router = APIRouter()


@router.get("/health")
async def health():
    return {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()}


@router.get("/status", dependencies=[Depends(verify_api_token)])
async def status(db: AsyncSession = Depends(get_db)):
    bot_state = await db.get(BotState, 1)
    if not bot_state:
        return {"error": "BotState not initialized"}

    db_ok = True
    redis_ok = await redis_ping()

    now = datetime.now(timezone.utc)
    heartbeat_age = (now - bot_state.last_heartbeat.replace(tzinfo=timezone.utc)).total_seconds()

    return {
        "mode": bot_state.mode,
        "is_paused": bot_state.is_paused,
        "is_safe_mode": bot_state.is_safe_mode,
        "daily_trade_count": bot_state.daily_trade_count,
        "daily_loss_usd": bot_state.daily_loss_usd,
        "last_heartbeat": bot_state.last_heartbeat.isoformat(),
        "heartbeat_age_seconds": int(heartbeat_age),
        "last_pipeline_run": bot_state.last_pipeline_run.isoformat() if bot_state.last_pipeline_run else None,
        "services": {
            "database": "ok" if db_ok else "error",
            "redis": "ok" if redis_ok else "error",
        },
    }


@router.get("/scheduler", dependencies=[Depends(verify_api_token)])
async def scheduler_status(request: Request):
    scheduler = getattr(request.app.state, "scheduler", None)
    if scheduler is None:
        return {"status": "unavailable", "jobs": []}

    return {
        "status": "running",
        "jobs": scheduler.get_job_status(),
    }


@router.get("/positions-sync", dependencies=[Depends(verify_api_token)])
async def positions_sync_status(request: Request, db: AsyncSession = Depends(get_db)):
    exchange = getattr(request.app.state, "exchange", None)
    if exchange is None:
        return {"status": "unavailable", "is_synced": False}

    runtime_settings = await get_runtime_settings(db)
    snapshot = await build_position_sync_snapshot(db, exchange, runtime_settings)
    return {
        "status": "ok",
        **snapshot,
    }
