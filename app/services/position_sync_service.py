from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.trade import Trade


async def build_position_sync_snapshot(
    db: AsyncSession,
    exchange,
    runtime_settings,
) -> dict:
    open_db_symbols = set(
        (
            await db.execute(
                select(Trade.symbol).where(Trade.status == "OPEN")
            )
        ).scalars().all()
    )
    tracked_symbols = open_db_symbols | set(runtime_settings.TRADING_PAIRS) | set(
        runtime_settings.AUTO_PAIR_ALLOWLIST
    )

    exchange_positions = await exchange.get_all_open_positions_exchange(
        symbols=tracked_symbols,
        use_testnet=runtime_settings.BYBIT_TESTNET,
    )
    exchange_symbols = {
        symbol
        for symbol, positions in exchange_positions.items()
        if any(float(pos.get("size") or 0.0) > 0 for pos in positions)
    }

    missing_in_db = sorted(exchange_symbols - open_db_symbols)
    missing_on_exchange = sorted(open_db_symbols - exchange_symbols)
    return {
        "db_symbols": sorted(open_db_symbols),
        "exchange_symbols": sorted(exchange_symbols),
        "missing_in_db": missing_in_db,
        "missing_on_exchange": missing_on_exchange,
        "is_synced": not missing_in_db and not missing_on_exchange,
    }
