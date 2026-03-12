from datetime import datetime, timezone
from typing import Optional

import redis.asyncio as aioredis

from app.utils.logging_config import get_logger

logger = get_logger(__name__)

_redis_client: Optional[aioredis.Redis] = None


async def init_redis(redis_url: str) -> aioredis.Redis:
    global _redis_client
    _redis_client = aioredis.from_url(redis_url, decode_responses=True)
    await _redis_client.ping()
    logger.info("redis_connected", url=redis_url.split("@")[-1])
    return _redis_client


async def close_redis() -> None:
    global _redis_client
    if _redis_client:
        await _redis_client.aclose()
        _redis_client = None


def get_redis() -> aioredis.Redis:
    if _redis_client is None:
        raise RuntimeError("Redis client not initialized")
    return _redis_client


# --- Cooldown helpers ---

COOLDOWN_KEY = "cooldown:{symbol}"


async def set_cooldown(symbol: str, minutes: int) -> None:
    """Set a cooldown TTL for a symbol after a trade."""
    key = COOLDOWN_KEY.format(symbol=symbol)
    value = datetime.now(timezone.utc).isoformat()
    await get_redis().setex(key, minutes * 60, value)
    logger.debug("cooldown_set", symbol=symbol, minutes=minutes)


async def get_cooldown_remaining(symbol: str) -> int:
    """Return remaining cooldown seconds, or 0 if no cooldown."""
    key = COOLDOWN_KEY.format(symbol=symbol)
    ttl = await get_redis().ttl(key)
    return max(0, ttl)


async def is_in_cooldown(symbol: str) -> bool:
    """Return True if symbol is still in cooldown period."""
    return await get_cooldown_remaining(symbol) > 0


# --- Pipeline lock helpers (prevent concurrent runs per symbol) ---

LOCK_KEY = "pipeline_lock:{symbol}"
LOCK_TTL = 300  # 5 minutes max lock duration


async def acquire_pipeline_lock(symbol: str) -> bool:
    """Acquire an exclusive lock for the trading pipeline. Returns True if acquired."""
    key = LOCK_KEY.format(symbol=symbol)
    result = await get_redis().set(key, "1", nx=True, ex=LOCK_TTL)
    return result is True


async def release_pipeline_lock(symbol: str) -> None:
    """Release the pipeline lock for a symbol."""
    key = LOCK_KEY.format(symbol=symbol)
    await get_redis().delete(key)


# --- Loss streak / cool-off helpers ---

SYMBOL_LOSS_STREAK_KEY = "loss_streak:symbol:{symbol}"
GLOBAL_LOSS_STREAK_KEY = "loss_streak:global"
SYMBOL_COOL_OFF_KEY = "cool_off:symbol:{symbol}"
GLOBAL_COOL_OFF_KEY = "cool_off:global"


async def record_trade_close(
    symbol: str,
    is_loss: bool,
    symbol_loss_streak_limit: int,
    symbol_cool_off_minutes: int,
    global_loss_streak_limit: int,
    global_cool_off_minutes: int,
) -> dict:
    redis = get_redis()
    symbol_streak_key = SYMBOL_LOSS_STREAK_KEY.format(symbol=symbol)

    if is_loss:
        symbol_streak = int(await redis.incr(symbol_streak_key))
        global_streak = int(await redis.incr(GLOBAL_LOSS_STREAK_KEY))
    else:
        await redis.set(symbol_streak_key, 0)
        await redis.set(GLOBAL_LOSS_STREAK_KEY, 0)
        symbol_streak = 0
        global_streak = 0

    symbol_cool_off_triggered = False
    global_cool_off_triggered = False

    if is_loss and symbol_streak >= symbol_loss_streak_limit:
        await redis.setex(
            SYMBOL_COOL_OFF_KEY.format(symbol=symbol),
            symbol_cool_off_minutes * 60,
            str(symbol_streak),
        )
        symbol_cool_off_triggered = True

    if is_loss and global_streak >= global_loss_streak_limit:
        await redis.setex(
            GLOBAL_COOL_OFF_KEY,
            global_cool_off_minutes * 60,
            str(global_streak),
        )
        global_cool_off_triggered = True

    logger.info(
        "trade_close_recorded",
        symbol=symbol,
        is_loss=is_loss,
        symbol_streak=symbol_streak,
        global_streak=global_streak,
        symbol_cool_off_triggered=symbol_cool_off_triggered,
        global_cool_off_triggered=global_cool_off_triggered,
    )

    return {
        "symbol_streak": symbol_streak,
        "global_streak": global_streak,
        "symbol_cool_off_triggered": symbol_cool_off_triggered,
        "global_cool_off_triggered": global_cool_off_triggered,
    }


async def get_symbol_cool_off_remaining(symbol: str) -> int:
    ttl = await get_redis().ttl(SYMBOL_COOL_OFF_KEY.format(symbol=symbol))
    return max(0, ttl)


async def get_global_cool_off_remaining() -> int:
    ttl = await get_redis().ttl(GLOBAL_COOL_OFF_KEY)
    return max(0, ttl)


async def is_symbol_in_cool_off(symbol: str) -> bool:
    return await get_symbol_cool_off_remaining(symbol) > 0


async def is_global_in_cool_off() -> bool:
    return await get_global_cool_off_remaining() > 0


# --- Health check ---

async def redis_ping() -> bool:
    try:
        await get_redis().ping()
        return True
    except Exception:
        return False


# --- Authentication rate limiting ---

AUTH_ATTEMPT_KEY = "auth_attempts:{scope}:{fingerprint}"


async def record_auth_failure(scope: str, fingerprint: str, ttl_seconds: int) -> int:
    key = AUTH_ATTEMPT_KEY.format(scope=scope, fingerprint=fingerprint)
    redis = get_redis()
    count = await redis.incr(key)
    if count == 1:
        await redis.expire(key, ttl_seconds)
    return int(count)


async def get_auth_failure_count(scope: str, fingerprint: str) -> int:
    key = AUTH_ATTEMPT_KEY.format(scope=scope, fingerprint=fingerprint)
    value = await get_redis().get(key)
    return int(value or 0)


async def clear_auth_failures(scope: str, fingerprint: str) -> None:
    key = AUTH_ATTEMPT_KEY.format(scope=scope, fingerprint=fingerprint)
    await get_redis().delete(key)
