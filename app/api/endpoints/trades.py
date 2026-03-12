from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import verify_api_token
from app.database import get_db
from app.models.order import Order
from app.models.position import Position
from app.models.trade import Trade

router = APIRouter(dependencies=[Depends(verify_api_token)])


@router.get("/trades")
async def list_trades(
    limit: int = Query(20, ge=1, le=100),
    symbol: str | None = None,
    status: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    query = select(Trade).order_by(desc(Trade.opened_at)).limit(limit)
    if symbol:
        query = query.where(Trade.symbol == symbol.upper())
    if status:
        query = query.where(Trade.status == status.upper())
    result = await db.execute(query)
    trades = result.scalars().all()
    return [
        {
            "id": t.id,
            "symbol": t.symbol,
            "side": t.side,
            "status": t.status,
            "entry_price": t.entry_price,
            "exit_price": t.exit_price,
            "qty": t.qty,
            "pnl_usd": t.pnl_usd,
            "pnl_pct": t.pnl_pct,
            "stop_loss": t.stop_loss,
            "take_profit": t.take_profit,
            "opened_at": t.opened_at.isoformat() if t.opened_at else None,
            "closed_at": t.closed_at.isoformat() if t.closed_at else None,
            "mode": t.mode,
        }
        for t in trades
    ]


@router.get("/positions")
async def list_positions(
    open_only: bool = True,
    db: AsyncSession = Depends(get_db),
):
    query = select(Position).order_by(desc(Position.created_at))
    if open_only:
        query = query.where(Position.is_open == True)  # noqa
    result = await db.execute(query)
    positions = result.scalars().all()
    return [
        {
            "id": p.id,
            "symbol": p.symbol,
            "side": p.side,
            "entry_price": p.entry_price,
            "current_price": p.current_price,
            "qty": p.qty,
            "unrealized_pnl": p.unrealized_pnl,
            "unrealized_pnl_pct": p.unrealized_pnl_pct,
            "stop_loss": p.stop_loss,
            "take_profit": p.take_profit,
            "is_open": p.is_open,
            "mode": p.mode,
        }
        for p in positions
    ]


@router.get("/orders")
async def list_orders(
    limit: int = Query(20, ge=1, le=100),
    symbol: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    query = select(Order).order_by(desc(Order.created_at)).limit(limit)
    if symbol:
        query = query.where(Order.symbol == symbol.upper())
    result = await db.execute(query)
    orders = result.scalars().all()
    return [
        {
            "id": o.id,
            "symbol": o.symbol,
            "side": o.side,
            "status": o.status,
            "order_type": o.order_type,
            "qty": o.qty,
            "price": o.price,
            "filled_price": o.filled_price,
            "filled_qty": o.filled_qty,
            "fee_usd": o.fee_usd,
            "mode": o.mode,
            "created_at": o.created_at.isoformat() if o.created_at else None,
        }
        for o in orders
    ]
