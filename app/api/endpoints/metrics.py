from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import verify_api_token
from app.database import get_db
from app.models.position import Position
from app.models.trade import Trade

router = APIRouter(dependencies=[Depends(verify_api_token)])


@router.get("/metrics")
async def get_metrics(db: AsyncSession = Depends(get_db)):
    # Closed trades aggregates
    closed = await db.execute(
        select(
            func.count(Trade.id).label("total"),
            func.sum(Trade.pnl_usd).label("total_pnl"),
            func.count(Trade.id).filter(Trade.pnl_usd > 0).label("wins"),
            func.count(Trade.id).filter(Trade.pnl_usd <= 0).label("losses"),
            func.avg(Trade.pnl_usd).label("avg_pnl"),
            func.max(Trade.pnl_usd).label("best_trade"),
            func.min(Trade.pnl_usd).label("worst_trade"),
        ).where(Trade.status != "OPEN")
    )
    stats = closed.one()

    # Open positions
    open_pos = await db.execute(
        select(func.count(Position.id)).where(Position.is_open == True)  # noqa
    )
    open_count = open_pos.scalar() or 0

    # Unrealized PnL
    unrealized = await db.execute(
        select(func.sum(Position.unrealized_pnl)).where(Position.is_open == True)  # noqa
    )
    unrealized_pnl = unrealized.scalar() or 0.0

    total = stats.total or 0
    wins = stats.wins or 0
    win_rate = (wins / total * 100) if total > 0 else 0.0

    return {
        "closed_trades": total,
        "open_positions": open_count,
        "win_rate_pct": round(win_rate, 2),
        "total_pnl_usd": round(stats.total_pnl or 0.0, 4),
        "unrealized_pnl_usd": round(unrealized_pnl, 4),
        "avg_pnl_usd": round(stats.avg_pnl or 0.0, 4),
        "best_trade_usd": round(stats.best_trade or 0.0, 4),
        "worst_trade_usd": round(stats.worst_trade or 0.0, 4),
    }
