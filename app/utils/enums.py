from enum import Enum


class TradingMode(str, Enum):
    DRY_RUN = "DRY_RUN"
    PAPER = "PAPER"
    LIVE = "LIVE"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class Direction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class TradeStatus(str, Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"
    SL_HIT = "SL_HIT"
    TP_HIT = "TP_HIT"


class DecisionAction(str, Enum):
    EXECUTE = "EXECUTE"
    REJECT = "REJECT"


class AlertSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class EventType(str, Enum):
    BOT_STARTED = "BOT_STARTED"
    BOT_STOPPED = "BOT_STOPPED"
    LOGIN_FAILED = "LOGIN_FAILED"
    API_AUTH_FAILED = "API_AUTH_FAILED"
    MODE_CHANGED = "MODE_CHANGED"
    PAUSED = "PAUSED"
    RESUMED = "RESUMED"
    SAFE_MODE_ENABLED = "SAFE_MODE_ENABLED"
    SAFE_MODE_DISABLED = "SAFE_MODE_DISABLED"
    LIVE_ENABLED = "LIVE_ENABLED"
    LIVE_DISABLED = "LIVE_DISABLED"
    DAILY_RESET = "DAILY_RESET"
    CONFIG_RELOADED = "CONFIG_RELOADED"
