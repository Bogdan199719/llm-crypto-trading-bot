from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.bot_state import BotState
from app.services.runtime_settings import get_runtime_settings

router = APIRouter()


@router.get("/config/public")
async def get_public_config(db: AsyncSession = Depends(get_db)):
    """Return non-sensitive configuration for dashboard display."""
    settings = await get_runtime_settings(db)
    bot_state = await db.get(BotState, 1)
    return {
        "trading_mode": bot_state.mode if bot_state else settings.TRADING_MODE.value,
        "trading_pairs": settings.TRADING_PAIRS,
        "schedule_interval_minutes": settings.SCHEDULE_INTERVAL_MINUTES,
        "candle_timeframe": settings.CANDLE_TIMEFRAME,
        "bybit_testnet": settings.BYBIT_TESTNET,
        "risk": {
            "max_position_size_pct": settings.MAX_POSITION_SIZE_PCT,
            "max_daily_loss_pct": settings.MAX_DAILY_LOSS_PCT,
            "max_trades_per_day": settings.MAX_TRADES_PER_DAY,
            "max_open_positions": settings.MAX_OPEN_POSITIONS,
            "cooldown_minutes": settings.COOLDOWN_MINUTES,
            "min_confidence": settings.MIN_CONFIDENCE,
            "atr_stop_multiplier": settings.ATR_STOP_MULTIPLIER,
            "atr_tp_multiplier": settings.ATR_TP_MULTIPLIER,
        },
        "llm": {
            "model": settings.DEEPSEEK_MODEL,
            "max_tokens": settings.DEEPSEEK_MAX_TOKENS,
            "daily_cost_cap_usd": settings.LLM_MAX_DAILY_COST_USD,
            "daily_token_cap": settings.LLM_MAX_DAILY_TOKENS,
        },
    }
