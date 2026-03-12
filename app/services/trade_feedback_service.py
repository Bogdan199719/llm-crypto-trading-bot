from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.trade import Trade
from app.models.trade_feedback import TradeFeedback
from app.utils.logging_config import get_logger

logger = get_logger(__name__)


class TradeFeedbackService:
    @staticmethod
    def _aligned_with_trend(side: str, trend: str | None) -> bool:
        if side == "BUY":
            return trend == "strong_uptrend"
        if side == "SELL":
            return trend == "strong_downtrend"
        return False

    @classmethod
    def classify_trade(cls, trade: Trade) -> tuple[str, float, str, dict]:
        entry_context = trade.entry_context or {}
        pnl_usd = float(trade.pnl_usd or 0.0)
        pnl_pct = float(trade.pnl_pct or 0.0)
        stop_distance_pct = float(entry_context.get("stop_distance_pct") or 0.0)
        spread_pct = float(entry_context.get("spread_pct") or 0.0)
        trade_profile = str(entry_context.get("trade_profile") or "standard")
        trend = str(entry_context.get("trend") or "")
        market_regime = str(entry_context.get("market_regime") or "")
        volume_vs_avg_pct = float(entry_context.get("volume_vs_avg_pct") or 0.0)
        htf_alignment = entry_context.get("htf_alignment") or {}
        conflicting_htf = [
            tf for tf, data in (htf_alignment or {}).items()
            if not cls._aligned_with_trend(trade.side, str((data or {}).get("trend") or ""))
        ]

        details = {
            "pnl_usd": round(pnl_usd, 4),
            "pnl_pct": round(pnl_pct, 4),
            "stop_distance_pct": round(stop_distance_pct, 4),
            "spread_pct": round(spread_pct, 4),
            "trade_profile": trade_profile,
            "trend": trend,
            "market_regime": market_regime,
            "volume_vs_avg_pct": round(volume_vs_avg_pct, 2),
            "conflicting_higher_timeframes": conflicting_htf,
        }

        if trade.status == "TP_HIT":
            return (
                "tp_hit",
                0.9,
                "Сделка дошла до тейк-профита, направление и сопровождение были корректными.",
                details,
            )

        if trade.status == "CLOSED":
            if pnl_usd >= 0:
                return (
                    "managed_win",
                    0.78,
                    "Позиция закрыта управлением в плюсе; сопровождение сработало лучше пассивного удержания.",
                    details,
                )
            return (
                "managed_loss",
                0.68,
                "Позиция закрыта управлением в минусе; сетап деградировал до целевого тейка.",
                details,
            )

        if trade.status == "EXCHANGE_SYNC_CLOSED":
            return (
                "exchange_reconciled",
                0.55,
                "Позиция закрылась на бирже вне локального контура; нужен разбор исполнения и синка.",
                details,
            )

        if trade.status == "SL_HIT":
            if pnl_pct > -0.2 or (0 < stop_distance_pct <= 0.8 and pnl_pct > -0.5):
                return (
                    "noise_stop",
                    0.82,
                    "Сделку выбило по близкому стопу до развития импульса; похоже на рыночный шум или слишком ранний BE.",
                    details,
                )
            if conflicting_htf or not cls._aligned_with_trend(trade.side, trend) or market_regime == "range":
                return (
                    "wrong_direction",
                    0.76,
                    "Стоп указывает на слабое направление входа: тренд/HTF-контекст не подтвердил идею достаточно сильно.",
                    details,
                )
            if volume_vs_avg_pct < 0:
                return (
                    "weak_follow_through",
                    0.7,
                    "Идея была в верную сторону, но импульс не получил продолжения по объему и силе движения.",
                    details,
                )
            return (
                "full_stop",
                0.64,
                "Сделка дошла до полного стопа; вход или сопровождение были недостаточно качественными.",
                details,
            )

        return (
            "other_close",
            0.5,
            "Закрытие классифицировано как нейтральное; нужен ручной разбор.",
            details,
        )

    async def upsert_feedback(self, db: AsyncSession, trade: Trade) -> TradeFeedback | None:
        if trade.closed_at is None or trade.status == "OPEN":
            return None
        result = await db.execute(
            select(TradeFeedback).where(TradeFeedback.trade_id == trade.id)
        )
        row = result.scalar_one_or_none()
        label, confidence, summary, details = self.classify_trade(trade)
        if row is None:
            row = TradeFeedback(
                trade_id=trade.id,
                symbol=trade.symbol,
                side=trade.side,
                status=trade.status,
                outcome_label=label,
                confidence=confidence,
                summary=summary,
                details=details,
            )
            db.add(row)
        else:
            row.symbol = trade.symbol
            row.side = trade.side
            row.status = trade.status
            row.outcome_label = label
            row.confidence = confidence
            row.summary = summary
            row.details = details
        logger.info(
            "trade_feedback_upserted",
            trade_id=trade.id,
            symbol=trade.symbol,
            status=trade.status,
            outcome_label=label,
        )
        return row

    async def backfill_missing_feedback(self, db: AsyncSession, limit: int = 200) -> int:
        result = await db.execute(
            select(Trade)
            .where(Trade.status != "OPEN")
            .order_by(Trade.closed_at.desc())
            .limit(limit)
        )
        trades = result.scalars().all()
        created = 0
        for trade in trades:
            existing = await db.execute(
                select(TradeFeedback.id).where(TradeFeedback.trade_id == trade.id)
            )
            if existing.scalar_one_or_none() is not None:
                continue
            row = await self.upsert_feedback(db, trade)
            if row is not None:
                created += 1
        if created:
            logger.info("trade_feedback_backfilled", created=created)
        return created
