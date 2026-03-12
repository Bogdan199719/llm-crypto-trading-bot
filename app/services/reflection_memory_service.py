"""
Builds a lightweight reflection memory block from recent trades.
This is not online learning; it is compact trade-history context for the LLM.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.trade import Trade
from app.models.trade_feedback import TradeFeedback


class ReflectionMemoryService:
    async def build_context(self, db: AsyncSession, symbol: str, limit: int = 8) -> dict:
        result = await db.execute(
            select(Trade)
            .where(Trade.symbol == symbol)
            .order_by(Trade.opened_at.desc())
            .limit(limit)
        )
        trades = result.scalars().all()
        if not trades:
            return {"recent_trades": [], "summary": "Нет истории сделок по символу."}

        rows: list[dict] = []
        wins = 0
        losses = 0
        buy_wins = 0
        buy_losses = 0
        sell_wins = 0
        sell_losses = 0
        recent_loss_streak = 0
        for trade in trades:
            pnl = float(trade.pnl_usd or 0.0)
            is_win = trade.status == "TP_HIT" or pnl > 0
            is_loss = trade.status == "SL_HIT" or pnl < 0
            if trade.status == "TP_HIT" or pnl > 0:
                wins += 1
            elif trade.status == "SL_HIT" or pnl < 0:
                losses += 1
            if trade.side == "BUY":
                if is_win:
                    buy_wins += 1
                elif is_loss:
                    buy_losses += 1
            elif trade.side == "SELL":
                if is_win:
                    sell_wins += 1
                elif is_loss:
                    sell_losses += 1

            if is_loss and recent_loss_streak == len(rows):
                recent_loss_streak += 1
            rows.append(
                {
                    "side": trade.side,
                    "status": trade.status,
                    "entry_price": trade.entry_price,
                    "exit_price": trade.exit_price,
                    "pnl_usd": round(pnl, 4),
                    "opened_at": trade.opened_at.isoformat() if trade.opened_at else None,
                }
            )

        feedback_result = await db.execute(
            select(TradeFeedback)
            .where(TradeFeedback.symbol == symbol)
            .order_by(TradeFeedback.created_at.desc())
            .limit(limit)
        )
        feedback_rows = feedback_result.scalars().all()
        feedback_counts: dict[str, int] = {}
        feedback_examples: list[dict] = []
        for feedback in feedback_rows:
            feedback_counts[feedback.outcome_label] = feedback_counts.get(feedback.outcome_label, 0) + 1
            if len(feedback_examples) < 3:
                feedback_examples.append(
                    {
                        "label": feedback.outcome_label,
                        "summary": feedback.summary,
                        "status": feedback.status,
                    }
                )
        feedback_summary = (
            ", ".join(f"{label}={count}" for label, count in sorted(feedback_counts.items()))
            if feedback_counts else "Нет накопленного feedback по символу."
        )

        summary = f"Последние сделки: wins={wins}, losses={losses}, total={len(rows)}"
        return {
            "recent_trades": rows,
            "summary": summary,
            "wins": wins,
            "losses": losses,
            "total": len(rows),
            "buy_wins": buy_wins,
            "buy_losses": buy_losses,
            "sell_wins": sell_wins,
            "sell_losses": sell_losses,
            "recent_loss_streak": recent_loss_streak,
            "feedback_summary": feedback_summary,
            "feedback_counts": feedback_counts,
            "feedback_examples": feedback_examples,
        }
