"""Trade-related Telegram handlers."""
from sqlalchemy import desc, func, select
from telegram import Update
from telegram.ext import ContextTypes

from app.database import get_session_factory
from app.models.order import Order
from app.models.position import Position
from app.models.trade import Trade
from app.telegram.auth import admin_only


def _fmt(val, decimals=4):
    if val is None:
        return "N/A"
    return f"{float(val):,.{decimals}f}"


@admin_only
async def cmd_positions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    factory = get_session_factory()
    async with factory() as db:
        positions = (
            await db.execute(
                select(Position).where(Position.is_open == True).order_by(desc(Position.created_at))  # noqa: E712
            )
        ).scalars().all()

    if not positions:
        await (update.message or update.callback_query.message).reply_text("📭 Открытых позиций нет.")
        return

    lines = ["📊 <b>Открытые позиции</b>"]
    for p in positions:
        pnl_icon = "🟢" if p.unrealized_pnl >= 0 else "🔴"
        lines.append(
            f"\n{'🟢' if p.side == 'BUY' else '🔴'} <b>{p.symbol}</b> [{p.side}]\n"
            f"Вход: <code>{_fmt(p.entry_price)}</code>\n"
            f"Текущая цена: <code>{_fmt(p.current_price)}</code>\n"
            f"Объём: <code>{_fmt(p.qty, 6)}</code>\n"
            f"{pnl_icon} PnL: <code>{_fmt(p.unrealized_pnl, 2)} USDT ({_fmt(p.unrealized_pnl_pct, 2)}%)</code>\n"
            f"SL / TP: <code>{_fmt(p.stop_loss)}</code> / <code>{_fmt(p.take_profit)}</code>"
        )

    await (update.message or update.callback_query.message).reply_text("\n".join(lines), parse_mode="HTML")


@admin_only
async def cmd_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    factory = get_session_factory()
    async with factory() as db:
        orders = (await db.execute(select(Order).order_by(desc(Order.created_at)).limit(10))).scalars().all()

    if not orders:
        await (update.message or update.callback_query.message).reply_text("📭 Ордеров пока нет.")
        return

    lines = ["📋 <b>Последние 10 ордеров</b>"]
    for order in orders:
        status_icon = {"FILLED": "✅", "FAILED": "❌", "CANCELLED": "⚫", "PENDING": "⏳"}.get(order.status, "❓")
        lines.append(
            f"\n{status_icon} <b>{order.symbol}</b> [{order.side}] [{order.mode}]\n"
            f"Цена: <code>{_fmt(order.filled_price or order.price)}</code>\n"
            f"Количество: <code>{_fmt(order.filled_qty or order.qty, 6)}</code>\n"
            f"Время: <code>{order.created_at.strftime('%d.%m %H:%M') if order.created_at else 'N/A'}</code>"
        )

    await (update.message or update.callback_query.message).reply_text("\n".join(lines), parse_mode="HTML")


@admin_only
async def cmd_last_trades(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    factory = get_session_factory()
    async with factory() as db:
        trades = (await db.execute(select(Trade).order_by(desc(Trade.opened_at)).limit(5))).scalars().all()

    if not trades:
        await (update.message or update.callback_query.message).reply_text("📭 Сделок пока нет.")
        return

    lines = ["📈 <b>Последние 5 сделок</b>"]
    for trade in trades:
        status_icon = {"OPEN": "🔵", "CLOSED": "⚫", "SL_HIT": "❌", "TP_HIT": "✅"}.get(trade.status, "❓")
        pnl_text = f"<code>{_fmt(trade.pnl_usd, 2)} USDT</code>" if trade.pnl_usd is not None else "<code>ещё открыта</code>"
        lines.append(
            f"\n{status_icon} <b>{trade.symbol}</b> [{trade.side}] [{trade.status}]\n"
            f"Вход: <code>{_fmt(trade.entry_price)}</code>\n"
            f"PnL: {pnl_text}\n"
            f"Открыта: <code>{trade.opened_at.strftime('%d.%m %H:%M') if trade.opened_at else 'N/A'}</code>"
        )

    await (update.message or update.callback_query.message).reply_text("\n".join(lines), parse_mode="HTML")


@admin_only
async def cmd_pnl(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    factory = get_session_factory()
    async with factory() as db:
        stats = (
            await db.execute(
                select(
                    func.count(Trade.id).label("total"),
                    func.sum(Trade.pnl_usd).label("total_pnl"),
                    func.count(Trade.id).filter(Trade.pnl_usd > 0).label("wins"),
                    func.count(Trade.id).filter(Trade.pnl_usd <= 0).label("losses"),
                ).where(Trade.status != "OPEN")
            )
        ).one()
        open_count = (await db.execute(select(func.count(Trade.id)).where(Trade.status == "OPEN"))).scalar() or 0

    total = stats.total or 0
    total_pnl = stats.total_pnl or 0.0
    wins = stats.wins or 0
    losses = stats.losses or 0
    win_rate = (wins / total * 100) if total > 0 else 0.0
    pnl_icon = "🟢" if total_pnl >= 0 else "🔴"

    text = (
        "💹 <b>Сводка по PnL</b>\n\n"
        f"Закрытых сделок: <code>{total}</code>\n"
        f"Открытых сейчас: <code>{open_count}</code>\n"
        f"Win rate: <code>{win_rate:.1f}%</code> ({wins}W / {losses}L)\n\n"
        f"{pnl_icon} Итоговый PnL: <code>{total_pnl:+.2f} USDT</code>"
    )
    await (update.message or update.callback_query.message).reply_text(text, parse_mode="HTML")
