"""
Analytics API: post-trade analysis broken down by confidence bucket,
market regime, symbol, and side. Uses entry_context stored on trades.
"""
from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import verify_api_token
from app.database import get_db
from app.models.llm_signal import LLMSignal
from app.models.trade import Trade

router = APIRouter(dependencies=[Depends(verify_api_token)])


def _bucket(confidence: float | None) -> str:
    if confidence is None:
        return "unknown"
    if confidence >= 0.85:
        return "0.85+"
    if confidence >= 0.75:
        return "0.75-0.84"
    if confidence >= 0.65:
        return "0.65-0.74"
    return "<0.65"


def _trade_row(t: Trade) -> dict:
    ctx = t.entry_context or {}
    return {
        "id": t.id,
        "symbol": t.symbol,
        "side": t.side,
        "status": t.status,
        "pnl_usd": t.pnl_usd,
        "pnl_pct": t.pnl_pct,
        "confidence": ctx.get("confidence"),
        "market_regime": ctx.get("market_regime"),
        "trend": ctx.get("trend"),
        "atr_pct": ctx.get("atr_pct"),
        "spread_pct": ctx.get("spread_pct"),
        "opened_at": t.opened_at.isoformat() if t.opened_at else None,
        "closed_at": t.closed_at.isoformat() if t.closed_at else None,
    }


@router.get("/analytics/trades")
async def analytics_trades(db: AsyncSession = Depends(get_db)):
    """
    Returns all closed trades with entry context for post-trade analysis.
    """
    result = await db.execute(
        select(Trade).where(Trade.status != "OPEN").order_by(Trade.opened_at.desc())
    )
    trades = result.scalars().all()
    return [_trade_row(t) for t in trades]


@router.get("/analytics/by-confidence")
async def analytics_by_confidence(db: AsyncSession = Depends(get_db)):
    """
    Groups closed trades by confidence bucket and returns win rate + avg PnL.
    """
    result = await db.execute(
        select(Trade).where(Trade.status != "OPEN")
    )
    trades = result.scalars().all()

    buckets: dict[str, dict] = {}
    for t in trades:
        ctx = t.entry_context or {}
        bucket = _bucket(ctx.get("confidence"))
        if bucket not in buckets:
            buckets[bucket] = {"total": 0, "wins": 0, "pnl_usd": 0.0}
        buckets[bucket]["total"] += 1
        pnl = t.pnl_usd or 0.0
        if pnl > 0:
            buckets[bucket]["wins"] += 1
        buckets[bucket]["pnl_usd"] += pnl

    return [
        {
            "confidence_bucket": k,
            "total": v["total"],
            "wins": v["wins"],
            "win_rate_pct": round(v["wins"] / v["total"] * 100, 1) if v["total"] else 0.0,
            "total_pnl_usd": round(v["pnl_usd"], 4),
            "avg_pnl_usd": round(v["pnl_usd"] / v["total"], 4) if v["total"] else 0.0,
        }
        for k, v in sorted(buckets.items())
    ]


@router.get("/analytics/by-regime")
async def analytics_by_regime(db: AsyncSession = Depends(get_db)):
    """
    Groups closed trades by market_regime from entry_context.
    """
    result = await db.execute(
        select(Trade).where(Trade.status != "OPEN")
    )
    trades = result.scalars().all()

    regimes: dict[str, dict] = {}
    for t in trades:
        ctx = t.entry_context or {}
        regime = ctx.get("market_regime") or "unknown"
        if regime not in regimes:
            regimes[regime] = {"total": 0, "wins": 0, "pnl_usd": 0.0}
        regimes[regime]["total"] += 1
        pnl = t.pnl_usd or 0.0
        if pnl > 0:
            regimes[regime]["wins"] += 1
        regimes[regime]["pnl_usd"] += pnl

    return [
        {
            "market_regime": k,
            "total": v["total"],
            "wins": v["wins"],
            "win_rate_pct": round(v["wins"] / v["total"] * 100, 1) if v["total"] else 0.0,
            "total_pnl_usd": round(v["pnl_usd"], 4),
            "avg_pnl_usd": round(v["pnl_usd"] / v["total"], 4) if v["total"] else 0.0,
        }
        for k, v in sorted(regimes.items())
    ]


@router.get("/analytics/by-symbol")
async def analytics_by_symbol(db: AsyncSession = Depends(get_db)):
    """
    Groups closed trades by symbol with win rate and PnL summary.
    """
    result = await db.execute(
        select(
            Trade.symbol,
            func.count(Trade.id).label("total"),
            func.count(Trade.id).filter(Trade.pnl_usd > 0).label("wins"),
            func.sum(Trade.pnl_usd).label("total_pnl"),
            func.avg(Trade.pnl_usd).label("avg_pnl"),
        )
        .where(Trade.status != "OPEN")
        .group_by(Trade.symbol)
        .order_by(func.sum(Trade.pnl_usd).desc())
    )
    rows = result.all()
    return [
        {
            "symbol": r.symbol,
            "total": r.total,
            "wins": r.wins or 0,
            "win_rate_pct": round((r.wins or 0) / r.total * 100, 1) if r.total else 0.0,
            "total_pnl_usd": round(r.total_pnl or 0.0, 4),
            "avg_pnl_usd": round(r.avg_pnl or 0.0, 4),
        }
        for r in rows
    ]


@router.get("/analytics/llm-quality")
async def analytics_llm_quality(db: AsyncSession = Depends(get_db)):
    """
    LLM signal quality: direction distribution, avg confidence, token usage.
    """
    result = await db.execute(
        select(
            LLMSignal.direction,
            func.count(LLMSignal.id).label("total"),
            func.avg(LLMSignal.confidence).label("avg_confidence"),
            func.avg(LLMSignal.prompt_tokens).label("avg_prompt_tokens"),
            func.avg(LLMSignal.completion_tokens).label("avg_completion_tokens"),
            func.avg(LLMSignal.latency_ms).label("avg_latency_ms"),
        )
        .where(LLMSignal.is_valid == True)  # noqa
        .group_by(LLMSignal.direction)
    )
    rows = result.all()

    total_signals = sum(r.total for r in rows)
    return {
        "total_valid_signals": total_signals,
        "by_direction": [
            {
                "direction": r.direction,
                "count": r.total,
                "pct": round(r.total / total_signals * 100, 1) if total_signals else 0.0,
                "avg_confidence": round(r.avg_confidence or 0.0, 3),
                "avg_prompt_tokens": round(r.avg_prompt_tokens or 0.0),
                "avg_completion_tokens": round(r.avg_completion_tokens or 0.0),
                "avg_latency_ms": round(r.avg_latency_ms or 0.0),
            }
            for r in rows
        ],
    }
