import pytest
import pandas as pd
import numpy as np

from app.config import Settings
from app.utils.enums import TradingMode


@pytest.fixture
def settings():
    return Settings(
        TRADING_MODE=TradingMode.DRY_RUN,
        BYBIT_API_KEY="test",
        BYBIT_API_SECRET="test",
        DEEPSEEK_API_KEY="test",
        NEWSAPI_API_KEY="",
        BRAVE_SEARCH_API_KEY="",
        TRADING_ECONOMICS_API_KEY="",
        TRADING_ECONOMICS_API_SECRET="",
        LLM_MAX_DAILY_COST_USD=0.0,
        LLM_MAX_DAILY_TOKENS=0,
        ALLOW_LONGS=True,
        ALLOW_SHORTS=True,
        TELEGRAM_BOT_TOKEN="test",
        TELEGRAM_ADMIN_IDS=[12345],
        ADMIN_API_TOKEN="test-token",
        WEB_SECRET_KEY="test-secret-key-32characters!",
        DATABASE_URL="postgresql+asyncpg://bot:test@localhost/test",
        RSI_PERIOD=14,
        MACD_FAST=12,
        MACD_SLOW=26,
        MACD_SIGNAL=9,
        ATR_PERIOD=14,
        HTF_TIMEFRAMES_RAW="1h,4h",
        EMA_PERIODS=[9, 21, 50],
        MIN_CONFIDENCE=0.60,
        MIN_POSITION_SIZE_PCT=0.02,
        MAX_POSITION_SIZE_PCT=0.05,
        MAX_RISK_PER_TRADE_PCT=0.01,
        MAX_DAILY_LOSS_PCT=0.03,
        MAX_TRADES_PER_DAY=15,
        MAX_OPEN_POSITIONS=3,
        COOLDOWN_MINUTES=20,
        MIN_BALANCE_USDT=50.0,
        TRADING_LEVERAGE=1.0,
        AUTO_LEVERAGE_ENABLED=True,
        MIN_DYNAMIC_LEVERAGE=1.0,
        MAX_DYNAMIC_LEVERAGE=3.0,
        MAX_ENTRY_SPREAD_PCT=0.35,
        MAX_ENTRY_ATR_PCT=10.0,
        ADX_PERIOD=14,
        MIN_ADX=18.0,
        STRONG_ADX=25.0,
        MIN_EMA_STACK_SPREAD_PCT=0.20,
        MIN_BODY_TO_RANGE_RATIO=0.35,
        MAX_OPPOSITE_WICK_RATIO=0.45,
        MIN_CLOSE_LOCATION_LONG=0.55,
        MAX_CLOSE_LOCATION_SHORT=0.45,
        MIN_SETUP_SCORE=0.60,
        HIGH_SELECTIVITY_MIN_SETUP_SCORE=0.68,
        LIVE_MIN_SETUP_SCORE=0.62,
        LIVE_HIGH_SELECTIVITY_MIN_SETUP_SCORE=0.70,
        SETUP_SCORE_WEIGHT_TREND_STRENGTH=0.08,
        SETUP_SCORE_WEIGHT_CANDLE_QUALITY=0.07,
        SHORT_SETUP_SCORE_PREMIUM=0.04,
        LIVE_SHORT_SETUP_SCORE_PREMIUM=0.05,
        CHASE_ENTRY_ATR_FRACTION=0.35,
        CHASE_ENTRY_BB_PCT=0.88,
        CHASE_ENTRY_STOCH_THRESHOLD=85.0,
        TREND_RUNNER_MIN_SETUP_SCORE=0.78,
        TREND_RUNNER_MIN_VOLUME_PCT=15.0,
        TREND_RUNNER_SIZE_BOOST=0.12,
        TREND_RUNNER_REWARD_TO_RISK=3.2,
        TREND_RUNNER_BREAK_EVEN_TRIGGER_R=1.25,
        TREND_RUNNER_BREAK_EVEN_OFFSET_R=0.25,
        TREND_RUNNER_TRAIL_TRIGGER_R=2.0,
        TREND_RUNNER_TRAIL_LOCK_R=1.0,
        ATR_STOP_MULTIPLIER=1.5,
        ATR_TP_MULTIPLIER=3.0,
        STOP_LOOKBACK_CANDLES=5,
        STOP_STRUCTURE_BUFFER_ATR=0.25,
        BREAK_EVEN_TRIGGER_R=1.0,
        BREAK_EVEN_OFFSET_R=0.05,
        BREAK_EVEN_MIN_HOLD_MINUTES=10,
        SYMBOL_LOSS_STREAK_LIMIT=3,
        SYMBOL_COOL_OFF_MINUTES=120,
        GLOBAL_LOSS_STREAK_LIMIT=4,
        GLOBAL_COOL_OFF_MINUTES=180,
    )


@pytest.fixture
def sample_ohlcv_df():
    """Generate 100 synthetic OHLCV candles for testing."""
    np.random.seed(42)
    n = 100
    close = 50000.0 + np.cumsum(np.random.randn(n) * 200)
    high = close + np.abs(np.random.randn(n) * 100)
    low = close - np.abs(np.random.randn(n) * 100)
    open_ = close + np.random.randn(n) * 50
    volume = np.abs(np.random.randn(n) * 1000 + 5000)

    index = pd.date_range("2024-01-01", periods=n, freq="15min", tz="UTC")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=index,
    )
