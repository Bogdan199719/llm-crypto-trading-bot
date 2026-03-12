import json
from urllib.parse import urlsplit, urlunsplit
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.utils.enums import TradingMode


def _parse_list_str(val: str, cast=str) -> list:
    """Parse comma-separated or JSON list string."""
    val = val.strip()
    if val.startswith("["):
        return [cast(x) for x in json.loads(val)]
    return [cast(x.strip()) for x in val.split(",") if x.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # === Trading ===
    TRADING_MODE: TradingMode = TradingMode.DRY_RUN
    TRADING_PAIRS_RAW: str = "BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT"
    SCHEDULE_INTERVAL_MINUTES: int = 5
    DRY_RUN_BALANCE: float = 10000.0
    CANDLE_TIMEFRAME: str = "5m"
    CANDLE_LIMIT: int = 100
    HTF_TIMEFRAMES_RAW: str = "15m,1h"
    AUTO_PAIR_SELECTION: bool = True
    AUTO_PAIR_COUNT: int = 12
    AUTO_PAIR_MIN_VOLUME_USD: float = 25_000_000.0
    AUTO_PAIR_MAX_SPREAD_PCT: float = 0.20
    AUTO_PAIR_REFRESH_MINUTES: int = 120
    AUTO_PAIR_MIN_EXECUTION_HEADROOM: float = 1.1
    AUTO_PAIR_ALLOWLIST_RAW: str = (
        "BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,BNBUSDT,DOGEUSDT,ADAUSDT,LINKUSDT,"
        "AVAXUSDT,SUIUSDT,TONUSDT,TRXUSDT,LTCUSDT,NEARUSDT,APTUSDT,ATOMUSDT,"
        "UNIUSDT,AAVEUSDT,ETCUSDT,ARBUSDT,OPUSDT,DOTUSDT,XLMUSDT,HBARUSDT,"
        "GALAUSDT,ONDOUSDT,ENAUSDT,WIFUSDT,1000PEPEUSDT,MNTUSDT,CRVUSDT,"
        "SHIB1000USDT"
    )
    AUTO_PAIR_EXCLUDE_RAW: str = ""
    LLM_ONLY_ON_NEW_CANDLE: bool = True
    MULTI_AGENT_ENABLED: bool = True
    ALLOW_LONGS: bool = True
    ALLOW_SHORTS: bool = True

    # === Bybit ===
    BYBIT_API_KEY: str = ""
    BYBIT_API_SECRET: str = ""
    BYBIT_TESTNET: bool = True

    # === DeepSeek ===
    DEEPSEEK_API_KEY: str = ""
    DEEPSEEK_MODEL: str = "deepseek-chat"
    DEEPSEEK_MAX_TOKENS: int = 256
    DEEPSEEK_TEMPERATURE: float = 0.2
    DEEPSEEK_TIMEOUT: int = 30
    LLM_MAX_DAILY_COST_USD: float = 5.0
    LLM_MAX_DAILY_TOKENS: int = 0

    # === News / Macro Context ===
    NEWSAPI_API_KEY: str = ""
    TRADING_ECONOMICS_API_KEY: str = ""
    TRADING_ECONOMICS_API_SECRET: str = ""
    BRAVE_SEARCH_API_KEY: str = ""

    # === Database ===
    DATABASE_URL: str = "postgresql+asyncpg://bot:changeme@postgres:5432/trading_bot"
    POSTGRES_PASSWORD: str = "changeme"

    # === Redis ===
    REDIS_URL: str = "redis://:changeme@redis:6379/0"
    REDIS_PASSWORD: str = "changeme"

    # === Telegram ===
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_ADMIN_IDS_RAW: str = ""

    # === Auth ===
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "change-me-before-deploy"
    ADMIN_API_TOKEN: str = "changeme-api-token"
    WEB_SECRET_KEY: str = "changeme-secret-key-change-this-32c"
    CORS_ORIGINS_RAW: str = ""  # Extra CORS origins, comma-separated (e.g. https://yourdomain.com)

    # === Risk Management ===
    MAX_POSITION_SIZE_PCT: float = 0.04
    MAX_DAILY_LOSS_PCT: float = 0.03
    MAX_TRADES_PER_DAY: int = 30
    MAX_OPEN_POSITIONS: int = 4
    COOLDOWN_MINUTES: int = 10
    MIN_CONFIDENCE: float = 0.58
    MIN_BALANCE_USDT: float = 50.0
    MIN_POSITION_SIZE_PCT: float = 0.02
    MAX_RISK_PER_TRADE_PCT: float = 0.008
    TRADING_LEVERAGE: float = 1.0
    AUTO_LEVERAGE_ENABLED: bool = True
    MIN_DYNAMIC_LEVERAGE: float = 1.0
    MAX_DYNAMIC_LEVERAGE: float = 4.0
    SYMBOL_LOSS_STREAK_LIMIT: int = 3
    SYMBOL_COOL_OFF_MINUTES: int = 120
    GLOBAL_LOSS_STREAK_LIMIT: int = 4
    GLOBAL_COOL_OFF_MINUTES: int = 180
    MAX_ENTRY_SPREAD_PCT: float = 0.25
    MAX_ENTRY_ATR_PCT: float = 7.5
    ADX_PERIOD: int = 14
    MIN_ADX: float = 16.0
    STRONG_ADX: float = 25.0
    MIN_EMA_STACK_SPREAD_PCT: float = 0.15
    MIN_BODY_TO_RANGE_RATIO: float = 0.30
    MAX_OPPOSITE_WICK_RATIO: float = 0.50
    MIN_CLOSE_LOCATION_LONG: float = 0.52
    MAX_CLOSE_LOCATION_SHORT: float = 0.48
    SETUP_SCORE_WEIGHT_CONFIDENCE: float = 0.45
    SETUP_SCORE_WEIGHT_TREND_ALIGNMENT: float = 0.15
    SETUP_SCORE_WEIGHT_MARKET_REGIME: float = 0.10
    SETUP_SCORE_WEIGHT_ATR_QUALITY: float = 0.10
    SETUP_SCORE_WEIGHT_SPREAD_QUALITY: float = 0.10
    SETUP_SCORE_WEIGHT_VOLUME_CONFIRMATION: float = 0.05
    SETUP_SCORE_WEIGHT_HTF_ALIGNMENT: float = 0.15
    SETUP_SCORE_WEIGHT_TREND_STRENGTH: float = 0.08
    SETUP_SCORE_WEIGHT_CANDLE_QUALITY: float = 0.07
    SETUP_SCORE_WEIGHT_OPEN_INTEREST: float = 0.05
    SETUP_SCORE_WEIGHT_CROWD_POSITIONING: float = 0.05
    SETUP_SCORE_WEIGHT_PREMIUM_ALIGNMENT: float = 0.02
    SETUP_SCORE_WEIGHT_RECENT_MEMORY_PENALTY: float = 0.05
    MIN_SETUP_SCORE: float = 0.56
    HIGH_SELECTIVITY_MIN_SETUP_SCORE: float = 0.62
    SHORT_SETUP_SCORE_PREMIUM: float = 0.02
    CHASE_ENTRY_ATR_FRACTION: float = 0.45
    CHASE_ENTRY_BB_PCT: float = 0.92
    CHASE_ENTRY_STOCH_THRESHOLD: float = 90.0
    TREND_RUNNER_MIN_SETUP_SCORE: float = 0.74
    TREND_RUNNER_MIN_VOLUME_PCT: float = 15.0
    TREND_RUNNER_SIZE_BOOST: float = 0.12
    TREND_RUNNER_REWARD_TO_RISK: float = 3.2
    TREND_RUNNER_BREAK_EVEN_TRIGGER_R: float = 1.25
    TREND_RUNNER_BREAK_EVEN_OFFSET_R: float = 0.25
    TREND_RUNNER_TRAIL_TRIGGER_R: float = 2.0
    TREND_RUNNER_TRAIL_LOCK_R: float = 1.0

    # === LIVE Mode Risk Profile (stricter overrides applied when mode=LIVE) ===
    LIVE_MIN_CONFIDENCE: float = 0.62
    LIVE_MAX_POSITION_SIZE_PCT: float = 0.03
    LIVE_MAX_DAILY_LOSS_PCT: float = 0.02
    LIVE_MAX_RISK_PER_TRADE_PCT: float = 0.0055
    LIVE_MAX_OPEN_POSITIONS: int = 3
    LIVE_COOLDOWN_MINUTES: int = 15
    LIVE_MIN_SETUP_SCORE: float = 0.58
    LIVE_HIGH_SELECTIVITY_MIN_SETUP_SCORE: float = 0.64
    LIVE_SHORT_SETUP_SCORE_PREMIUM: float = 0.01

    # === ATR Stop Loss / Take Profit ===
    ATR_STOP_MULTIPLIER: float = 1.5
    ATR_TP_MULTIPLIER: float = 3.0
    STOP_LOOKBACK_CANDLES: int = 5
    STOP_STRUCTURE_BUFFER_ATR: float = 0.25
    BREAK_EVEN_TRIGGER_R: float = 1.0
    BREAK_EVEN_OFFSET_R: float = 0.05
    BREAK_EVEN_MIN_HOLD_MINUTES: int = 10

    # === Technical Indicators ===
    RSI_PERIOD: int = 14
    MACD_FAST: int = 12
    MACD_SLOW: int = 26
    MACD_SIGNAL: int = 9
    ATR_PERIOD: int = 14
    EMA_PERIODS_RAW: str = "9,21,50"

    @property
    def TRADING_PAIRS(self) -> list[str]:
        return [p.upper() for p in _parse_list_str(self.TRADING_PAIRS_RAW, str)]

    @property
    def TELEGRAM_ADMIN_IDS(self) -> list[int]:
        if not self.TELEGRAM_ADMIN_IDS_RAW.strip():
            return []
        return _parse_list_str(self.TELEGRAM_ADMIN_IDS_RAW, int)

    @property
    def HTF_TIMEFRAMES(self) -> list[str]:
        if not self.HTF_TIMEFRAMES_RAW.strip():
            return []
        return _parse_list_str(self.HTF_TIMEFRAMES_RAW, str)

    @property
    def EMA_PERIODS(self) -> list[int]:
        return _parse_list_str(self.EMA_PERIODS_RAW, int)

    @property
    def AUTO_PAIR_EXCLUDE(self) -> list[str]:
        if not self.AUTO_PAIR_EXCLUDE_RAW.strip():
            return []
        return [p.upper() for p in _parse_list_str(self.AUTO_PAIR_EXCLUDE_RAW, str)]

    @property
    def AUTO_PAIR_ALLOWLIST(self) -> list[str]:
        if not self.AUTO_PAIR_ALLOWLIST_RAW.strip():
            return []
        return [p.upper() for p in _parse_list_str(self.AUTO_PAIR_ALLOWLIST_RAW, str)]

    @property
    def CORS_ORIGINS(self) -> list[str]:
        base = ["http://localhost:8000", "http://127.0.0.1:8000"]
        if self.CORS_ORIGINS_RAW.strip():
            extra = [o.strip() for o in self.CORS_ORIGINS_RAW.split(",") if o.strip()]
            base.extend(extra)
        return base

    def is_live_mode(self) -> bool:
        return self.TRADING_MODE == TradingMode.LIVE

    def validate_security(self) -> None:
        insecure_pairs = {
            "ADMIN_PASSWORD": "change-me-before-deploy",
            "ADMIN_API_TOKEN": "changeme-api-token",
            "WEB_SECRET_KEY": "changeme-secret-key-change-this-32c",
        }
        for key, placeholder in insecure_pairs.items():
            if getattr(self, key) == placeholder:
                raise ValueError(f"{key} uses an insecure placeholder value.")
        if len(self.WEB_SECRET_KEY) < 32:
            raise ValueError("WEB_SECRET_KEY must be at least 32 characters long.")

    def mask_secrets(self) -> dict:
        data = self.model_dump()
        secret_keys = {
            "BYBIT_API_KEY",
            "BYBIT_API_SECRET",
            "DEEPSEEK_API_KEY",
            "BRAVE_SEARCH_API_KEY",
            "NEWSAPI_API_KEY",
            "TRADING_ECONOMICS_API_KEY",
            "TRADING_ECONOMICS_API_SECRET",
            "TELEGRAM_BOT_TOKEN",
            "ADMIN_PASSWORD",
            "ADMIN_API_TOKEN",
            "WEB_SECRET_KEY",
            "POSTGRES_PASSWORD",
            "REDIS_PASSWORD",
        }
        for key in secret_keys:
            if key in data and data[key]:
                data[key] = "***"
        for key in ("DATABASE_URL", "REDIS_URL"):
            if key in data and data[key]:
                data[key] = _mask_url_secret(data[key])
        return data


@lru_cache
def get_settings() -> Settings:
    return Settings()


def _mask_url_secret(url: str) -> str:
    try:
        parts = urlsplit(url)
    except Exception:
        return "***"

    hostname = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    username = parts.username or ""
    auth = ""
    if username:
        auth = f"{username}:***@"
    elif parts.password:
        auth = ":***@"
    netloc = f"{auth}{hostname}{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
