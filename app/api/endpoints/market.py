from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import verify_api_token
from app.database import get_db
from app.models.llm_signal import LLMSignal
from app.models.market_snapshot import MarketSnapshot

router = APIRouter(dependencies=[Depends(verify_api_token)])


@router.get("/signals")
async def list_signals(
    limit: int = Query(20, ge=1, le=100),
    symbol: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    query = select(LLMSignal).order_by(desc(LLMSignal.created_at)).limit(limit)
    if symbol:
        query = query.where(LLMSignal.symbol == symbol.upper())
    result = await db.execute(query)
    signals = result.scalars().all()
    return [
        {
            "id": s.id,
            "symbol": s.symbol,
            "direction": s.direction,
            "confidence": s.confidence,
            "reasoning": s.reasoning,
            "is_valid": s.is_valid,
            "latency_ms": s.latency_ms,
            "created_at": s.created_at.isoformat() if s.created_at else None,
        }
        for s in signals
    ]


@router.get("/snapshots")
async def list_snapshots(
    limit: int = Query(10, ge=1, le=50),
    symbol: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    query = select(MarketSnapshot).order_by(desc(MarketSnapshot.created_at)).limit(limit)
    if symbol:
        query = query.where(MarketSnapshot.symbol == symbol.upper())
    result = await db.execute(query)
    snaps = result.scalars().all()
    return [
        {
            "id": s.id,
            "symbol": s.symbol,
            "current_price": s.current_price,
            "rsi": s.rsi,
            "ema_9": s.ema_9,
            "ema_21": s.ema_21,
            "ema_50": s.ema_50,
            "atr": s.atr,
            "volume_change_pct": s.volume_change_pct,
            "created_at": s.created_at.isoformat() if s.created_at else None,
        }
        for s in snaps
    ]
