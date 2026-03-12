import asyncio

from app.config import get_settings
from app.database import get_session_factory, init_db_engine
from app.services.runtime_settings import set_override


INTRADAY_PROFILE = {
    "CANDLE_TIMEFRAME": "5m",
    "HTF_TIMEFRAMES_RAW": "15m,1h",
    "AUTO_PAIR_SELECTION": "true",
    "AUTO_PAIR_COUNT": "12",
    "AUTO_PAIR_MIN_VOLUME_USD": "25000000",
    "AUTO_PAIR_MAX_SPREAD_PCT": "0.20",
    "AUTO_PAIR_REFRESH_MINUTES": "120",
    "MAX_TRADES_PER_DAY": "30",
    "MAX_OPEN_POSITIONS": "4",
    "COOLDOWN_MINUTES": "10",
    "MIN_CONFIDENCE": "0.58",
    "MAX_POSITION_SIZE_PCT": "0.04",
    "MAX_RISK_PER_TRADE_PCT": "0.008",
    "MAX_DYNAMIC_LEVERAGE": "4",
    "MAX_ENTRY_SPREAD_PCT": "0.25",
    "MAX_ENTRY_ATR_PCT": "7.5",
    "MIN_ADX": "16",
    "MIN_EMA_STACK_SPREAD_PCT": "0.15",
    "MIN_BODY_TO_RANGE_RATIO": "0.30",
    "MAX_OPPOSITE_WICK_RATIO": "0.50",
    "MIN_CLOSE_LOCATION_LONG": "0.52",
    "MAX_CLOSE_LOCATION_SHORT": "0.48",
    "MIN_SETUP_SCORE": "0.56",
    "HIGH_SELECTIVITY_MIN_SETUP_SCORE": "0.62",
    "SHORT_SETUP_SCORE_PREMIUM": "0.02",
    "CHASE_ENTRY_ATR_FRACTION": "0.45",
    "CHASE_ENTRY_BB_PCT": "0.92",
    "CHASE_ENTRY_STOCH_THRESHOLD": "90",
    "TREND_RUNNER_MIN_SETUP_SCORE": "0.74",
    "LIVE_MIN_CONFIDENCE": "0.62",
    "LIVE_MAX_RISK_PER_TRADE_PCT": "0.0055",
    "LIVE_MAX_OPEN_POSITIONS": "3",
    "LIVE_COOLDOWN_MINUTES": "15",
    "LIVE_MIN_SETUP_SCORE": "0.58",
    "LIVE_HIGH_SELECTIVITY_MIN_SETUP_SCORE": "0.64",
}


async def main() -> None:
    settings = get_settings()
    init_db_engine(settings.DATABASE_URL)
    session_factory = get_session_factory()
    async with session_factory() as db:
        for key, value in INTRADAY_PROFILE.items():
            await set_override(
                db,
                key,
                value,
                set_by="scripts/apply_intraday_profile.py",
                description="Intraday high-frequency profile",
            )
        await db.commit()
    print(f"Applied {len(INTRADAY_PROFILE)} intraday overrides.")


if __name__ == "__main__":
    asyncio.run(main())
