"""
Position Manager: monitors open positions for SL/TP hits and updates unrealized PnL.
Runs on a separate 60-second interval via APScheduler.
"""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order
from app.models.position import Position
from app.models.position_review_event import PositionReviewEvent
from app.models.trade import Trade
from app.services.trade_feedback_service import TradeFeedbackService
from app.services.exchange_service import ExchangeService
from app.services.position_review_service import PositionReviewService
from app.utils.enums import OrderStatus, OrderType, TradeStatus, TradingMode
from app.utils.logging_config import get_logger
from app.utils.exceptions import ExecutionError
from app.utils.redis_client import record_trade_close

logger = get_logger(__name__)


class PositionManager:
    def __init__(
        self,
        position_review: PositionReviewService | None = None,
        trade_feedback: TradeFeedbackService | None = None,
    ):
        self._position_review = position_review
        self._trade_feedback = trade_feedback or TradeFeedbackService()

    @staticmethod
    def _safe_float(value: object) -> float | None:
        try:
            if value is None:
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _initial_risk(pos: Position) -> float:
        return abs(float(pos.entry_price or 0.0) - float(pos.stop_loss or 0.0))

    @staticmethod
    def _stop_improvement(pos: Position, candidate_stop: float) -> bool:
        tolerance = max(abs(pos.entry_price) * 1e-6, 1e-8)
        if pos.side == "BUY":
            return candidate_stop > pos.stop_loss + tolerance
        return candidate_stop < pos.stop_loss - tolerance

    @staticmethod
    def _held_minutes(trade: Trade | None) -> int | None:
        if trade is None or trade.opened_at is None:
            return None
        opened_at = trade.opened_at
        if opened_at.tzinfo is None:
            opened_at = opened_at.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - opened_at).total_seconds() // 60))

    @staticmethod
    def _htf_alignment_ratio(entry_context: dict) -> float:
        higher_timeframes = entry_context.get("htf_alignment") or {}
        if not isinstance(higher_timeframes, dict) or not higher_timeframes:
            return 0.0
        aligned = 0
        total = 0
        trend = entry_context.get("trend")
        expected_trend = trend if trend in {"strong_uptrend", "strong_downtrend"} else None
        if expected_trend is None:
            return 0.0
        for data in higher_timeframes.values():
            total += 1
            if (data or {}).get("trend") == expected_trend:
                aligned += 1
        return aligned / total if total else 0.0

    @staticmethod
    def _feedback_count(entry_context: dict, label: str) -> int:
        reflection = entry_context.get("reflection") or {}
        feedback_counts = reflection.get("feedback_counts") or {}
        try:
            return int(feedback_counts.get(label) or 0)
        except (TypeError, ValueError):
            return 0

    def _break_even_profile(self, settings, trade: Trade | None) -> tuple[float, float, int]:
        trigger_r = max(float(settings.BREAK_EVEN_TRIGGER_R), 1.75)
        offset_r = max(float(settings.BREAK_EVEN_OFFSET_R), 0.15)
        min_hold_minutes = max(int(settings.BREAK_EVEN_MIN_HOLD_MINUTES), 20)
        entry_context = (trade.entry_context or {}) if trade is not None else {}
        adx = float(entry_context.get("adx") or 0.0)
        ema_stack_spread_pct = float(entry_context.get("ema_stack_spread_pct") or 0.0)
        volume_vs_avg_pct = float(entry_context.get("volume_vs_avg_pct") or 0.0)
        htf_alignment_ratio = self._htf_alignment_ratio(entry_context)
        stop_distance_pct = float(entry_context.get("stop_distance_pct") or 0.0)
        spread_pct = float(entry_context.get("spread_pct") or 0.0)
        noise_stop_count = self._feedback_count(entry_context, "noise_stop")

        if (
            adx >= 25.0
            and ema_stack_spread_pct >= 0.2
            and htf_alignment_ratio >= 0.5
            and volume_vs_avg_pct >= 10.0
        ):
            trigger_r += 0.15
            offset_r = max(offset_r, 0.18)
            min_hold_minutes = max(min_hold_minutes, 24)

        # Tight intraday stops get clipped by noise too often. Delay BE and lock a bit more profit first.
        if 0 < stop_distance_pct < 0.8:
            trigger_r += 0.55
            offset_r = max(offset_r, 0.2)
            min_hold_minutes += 12

        # Wider spreads need a little more room before moving the stop.
        if spread_pct >= 0.03:
            trigger_r += 0.2
            min_hold_minutes += 5

        if noise_stop_count >= 1:
            trigger_r += 0.2
            min_hold_minutes += 8
        if noise_stop_count >= 2:
            trigger_r += 0.2
            offset_r = max(offset_r, 0.22)
            min_hold_minutes += 7

        return trigger_r, offset_r, min_hold_minutes

    def _break_even_stop(self, pos: Position, price: float, settings, trade: Trade | None = None) -> float | None:
        initial_risk = self._initial_risk(pos)
        if initial_risk <= 0:
            return None
        trigger_r, offset_r, min_hold_minutes = self._break_even_profile(settings, trade)
        held_minutes = self._held_minutes(trade)
        if held_minutes is not None and held_minutes < min_hold_minutes:
            return None

        if pos.side == "BUY":
            move_r = (price - pos.entry_price) / initial_risk
            candidate = pos.entry_price + initial_risk * offset_r
        else:
            move_r = (pos.entry_price - price) / initial_risk
            candidate = pos.entry_price - initial_risk * offset_r

        if move_r < trigger_r:
            return None
        if not self._stop_improvement(pos, candidate):
            return None
        return round(candidate, 8)

    def _trend_runner_stop(self, pos: Position, price: float, settings, trade: Trade | None = None) -> float | None:
        initial_risk = self._initial_risk(pos)
        if initial_risk <= 0:
            return None

        trade_profile = (trade.entry_context or {}) if trade is not None else {}
        stop_distance_pct = 0.0
        spread_pct = 0.0
        break_even_trigger_r = max(float(settings.TREND_RUNNER_BREAK_EVEN_TRIGGER_R), 2.75)
        break_even_offset_r = max(float(settings.TREND_RUNNER_BREAK_EVEN_OFFSET_R), 0.55)
        trail_trigger_r = max(float(settings.TREND_RUNNER_TRAIL_TRIGGER_R), 4.0)
        trail_lock_r = max(float(settings.TREND_RUNNER_TRAIL_LOCK_R), 1.8)
        noise_stop_count = self._feedback_count(trade_profile, "noise_stop")
        if trade_profile:
            stop_distance_pct = float(trade_profile.get("stop_distance_pct") or 0.0)
            spread_pct = float(trade_profile.get("spread_pct") or 0.0)

        if 0 < stop_distance_pct < 0.8:
            break_even_trigger_r += 0.75
            break_even_offset_r = max(break_even_offset_r, 0.65)
            trail_trigger_r += 0.8
            trail_lock_r = max(trail_lock_r, 2.0)
        if spread_pct >= 0.03:
            break_even_trigger_r += 0.2
            trail_trigger_r += 0.2
        if noise_stop_count >= 1:
            break_even_trigger_r += 0.25
            trail_trigger_r += 0.3
        if noise_stop_count >= 2:
            break_even_trigger_r += 0.25
            break_even_offset_r = max(break_even_offset_r, 0.75)
            trail_lock_r = max(trail_lock_r, 2.2)

        if pos.side == "BUY":
            move_r = (price - pos.entry_price) / initial_risk
            break_even_candidate = pos.entry_price + initial_risk * break_even_offset_r
            trail_candidate = pos.entry_price + initial_risk * trail_lock_r
        else:
            move_r = (pos.entry_price - price) / initial_risk
            break_even_candidate = pos.entry_price - initial_risk * break_even_offset_r
            trail_candidate = pos.entry_price - initial_risk * trail_lock_r

        if move_r >= trail_trigger_r and self._stop_improvement(pos, trail_candidate):
            return round(trail_candidate, 8)
        if move_r >= break_even_trigger_r and self._stop_improvement(pos, break_even_candidate):
            return round(break_even_candidate, 8)
        return None

    def _managed_stop(self, pos: Position, price: float, settings, trade: Trade | None) -> float | None:
        entry_context = (trade.entry_context or {}) if trade is not None else {}
        if entry_context.get("trade_profile") == "trend_runner":
            return self._trend_runner_stop(pos, price, settings=settings, trade=trade)
        return self._break_even_stop(pos, price, settings=settings, trade=trade)

    @staticmethod
    def _review_stop_is_valid(pos: Position, price: float, candidate_stop: float) -> bool:
        tolerance = max(abs(pos.entry_price) * 1e-6, 1e-8)
        if pos.side == "BUY":
            return pos.stop_loss + tolerance < candidate_stop < price - tolerance
        return price + tolerance < candidate_stop < pos.stop_loss - tolerance

    @staticmethod
    def _style_thresholds(style: str) -> dict[str, float]:
        if style == "AGGRESSIVE":
            return {
                "move_stop_confidence": 0.74,
                "reduce_confidence": 0.78,
                "close_confidence": 0.84,
                "min_reduce_r": 1.6,
                "min_close_minutes": 10.0,
            }
        if style == "CONSERVATIVE":
            return {
                "move_stop_confidence": 0.6,
                "reduce_confidence": 0.64,
                "close_confidence": 0.68,
                "min_reduce_r": 0.8,
                "min_close_minutes": 5.0,
            }
        return {
            "move_stop_confidence": 0.68,
            "reduce_confidence": 0.7,
            "close_confidence": 0.72,
            "min_reduce_r": 1.0,
            "min_close_minutes": 5.0,
        }

    async def _record_review_event(
        self,
        db: AsyncSession,
        pos: Position,
        trade: Trade,
        parsed: dict,
        move_r: float,
        held_minutes: int,
        applied: bool = False,
        applied_action: str | None = None,
    ) -> None:
        event = PositionReviewEvent(
            trade_id=trade.id,
            position_id=pos.id,
            symbol=pos.symbol,
            side=pos.side,
            management_style=str(parsed.get("management_style") or "BALANCED"),
            action=str(parsed.get("action") or "HOLD"),
            confidence=float(parsed.get("confidence") or 0.0),
            reasoning=parsed.get("reasoning"),
            suggested_stop_loss=self._safe_float(parsed.get("suggested_stop_loss")),
            reduce_fraction=self._safe_float(parsed.get("reduce_fraction")),
            move_r=round(move_r, 4),
            held_minutes=held_minutes,
            applied=applied,
            applied_action=applied_action,
            snapshot={
                "current_price": round(float(pos.current_price or 0.0), 8),
                "stop_loss": round(float(pos.stop_loss or 0.0), 8),
                "take_profit": round(float(pos.take_profit or 0.0), 8),
                "qty": round(float(pos.qty or 0.0), 8),
                "unrealized_pnl_usd": round(float(pos.unrealized_pnl or 0.0), 4),
                "unrealized_pnl_pct": round(float(pos.unrealized_pnl_pct or 0.0), 4),
            },
        )
        db.add(event)

    async def _maybe_apply_position_review(
        self,
        pos: Position,
        price: float,
        db: AsyncSession,
        settings,
        trade: Trade | None,
        exchange: ExchangeService,
        use_testnet: bool | None = None,
    ) -> dict | None:
        if self._position_review is None or trade is None:
            return None

        held_minutes = self._held_minutes(trade) or 0
        initial_risk = self._initial_risk(pos)
        move_r = 0.0
        if initial_risk > 0:
            if pos.side == "BUY":
                move_r = (price - pos.entry_price) / initial_risk
            else:
                move_r = (pos.entry_price - price) / initial_risk

        # Skip micro-management of fresh, flat positions.
        if held_minutes < 5 and abs(move_r) < 0.75:
            return None

        entry_context = trade.entry_context or {}
        payload = {
            "position": {
                "symbol": pos.symbol,
                "side": pos.side,
                "entry_price": round(float(pos.entry_price or 0.0), 8),
                "current_price": round(float(price or 0.0), 8),
                "stop_loss": round(float(pos.stop_loss or 0.0), 8),
                "take_profit": round(float(pos.take_profit or 0.0), 8),
                "qty": round(float(pos.qty or 0.0), 8),
                "unrealized_pnl_usd": round(float(pos.unrealized_pnl or 0.0), 4),
                "unrealized_pnl_pct": round(float(pos.unrealized_pnl_pct or 0.0), 4),
                "held_minutes": held_minutes,
                "move_r": round(move_r, 4),
            },
            "entry_context": entry_context,
        }
        try:
            review = await self._position_review.review(payload)
        except Exception as e:
            logger.warning(
                "position_review_failed",
                symbol=pos.symbol,
                side=pos.side,
                error=str(e),
            )
            return None

        parsed = review.get("parsed") or {}
        await self._record_review_event(
            db=db,
            pos=pos,
            trade=trade,
            parsed=parsed,
            move_r=move_r,
            held_minutes=held_minutes,
            applied=False,
        )
        action = parsed.get("action")
        management_style = str(parsed.get("management_style") or "BALANCED").upper()
        confidence = float(parsed.get("confidence") or 0.0)
        reasoning = parsed.get("reasoning") or ""
        thresholds = self._style_thresholds(management_style)
        trade_profile = str(entry_context.get("trade_profile") or "standard").lower()
        review_move_stop_min_r = 2.0 if trade_profile != "trend_runner" else 3.0
        review_move_stop_min_hold = 15 if trade_profile != "trend_runner" else 25
        if self._feedback_count(entry_context, "noise_stop") >= 2:
            review_move_stop_min_r += 0.4
            review_move_stop_min_hold += 5

        if (
            action == "MOVE_STOP"
            and confidence >= thresholds["move_stop_confidence"]
            and move_r >= review_move_stop_min_r
            and held_minutes >= review_move_stop_min_hold
        ):
            suggested_stop = self._safe_float(parsed.get("suggested_stop_loss"))
            if suggested_stop is not None and self._review_stop_is_valid(pos, price, suggested_stop):
                if pos.mode == TradingMode.LIVE.value:
                    try:
                        await exchange.set_trading_stop(
                            symbol=pos.symbol,
                            take_profit=pos.take_profit,
                            stop_loss=suggested_stop,
                            side=pos.side,
                            use_testnet=use_testnet,
                        )
                    except Exception as e:
                        logger.warning(
                            "position_review_stop_update_failed",
                            symbol=pos.symbol,
                            side=pos.side,
                            stop_loss=suggested_stop,
                            error=str(e),
                        )
                        return None
                old_stop = pos.stop_loss
                pos.stop_loss = round(suggested_stop, 8)
                trade.stop_loss = round(suggested_stop, 8)
                logger.info(
                    "position_review_stop_moved",
                    symbol=pos.symbol,
                    side=pos.side,
                    management_style=management_style,
                    old_stop_loss=old_stop,
                    new_stop_loss=pos.stop_loss,
                    confidence=confidence,
                    reasoning=reasoning,
                )
                await self._record_review_event(
                    db=db,
                    pos=pos,
                    trade=trade,
                    parsed=parsed,
                    move_r=move_r,
                    held_minutes=held_minutes,
                    applied=True,
                    applied_action="MOVE_STOP",
                )
                return {"action": "MOVE_STOP", "reasoning": reasoning, "management_style": management_style}

        if action == "REDUCE" and confidence >= thresholds["reduce_confidence"] and move_r >= thresholds["min_reduce_r"] and pos.qty > 0:
            reduce_fraction = self._safe_float(parsed.get("reduce_fraction")) or 0.25
            reduce_fraction = min(max(reduce_fraction, 0.1), 0.5)
            reduce_qty = round(pos.qty * reduce_fraction, 8)
            if 0 < reduce_qty < pos.qty:
                logger.info(
                    "position_review_reduce_triggered",
                    symbol=pos.symbol,
                    side=pos.side,
                    management_style=management_style,
                    confidence=confidence,
                    reduce_fraction=reduce_fraction,
                    reasoning=reasoning,
                )
                await self._record_review_event(
                    db=db,
                    pos=pos,
                    trade=trade,
                    parsed=parsed,
                    move_r=move_r,
                    held_minutes=held_minutes,
                    applied=True,
                    applied_action="REDUCE",
                )
                return {
                    "action": "REDUCE",
                    "reasoning": reasoning,
                    "management_style": management_style,
                    "reduce_fraction": reduce_fraction,
                    "reduce_qty": reduce_qty,
                }

        if action == "CLOSE" and confidence >= thresholds["close_confidence"] and held_minutes >= thresholds["min_close_minutes"]:
            logger.info(
                "position_review_close_triggered",
                symbol=pos.symbol,
                side=pos.side,
                management_style=management_style,
                confidence=confidence,
                reasoning=reasoning,
            )
            await self._record_review_event(
                db=db,
                pos=pos,
                trade=trade,
                parsed=parsed,
                move_r=move_r,
                held_minutes=held_minutes,
                applied=True,
                applied_action="CLOSE",
            )
            return {"action": "CLOSE", "reasoning": reasoning, "management_style": management_style}

        return None

    async def _reduce_position(
        self,
        db: AsyncSession,
        pos: Position,
        reduce_qty: float,
        exit_price: float,
        reason: str,
        exchange: ExchangeService,
        use_testnet: bool | None = None,
    ) -> dict:
        trade = await db.get(Trade, pos.trade_id)
        if trade is None:
            raise ExecutionError(f"Trade {pos.trade_id} not found for position reduce")
        if reduce_qty <= 0 or reduce_qty >= pos.qty:
            raise ExecutionError(f"Invalid reduce qty {reduce_qty} for position qty {pos.qty}")

        actual_exit_price = exit_price
        filled_qty = reduce_qty
        raw_response = {"simulated": True, "partial_reduce": True}

        if pos.mode == TradingMode.LIVE.value:
            response = await exchange.close_position_market(
                symbol=pos.symbol,
                side=pos.side,
                qty=reduce_qty,
                use_testnet=use_testnet,
            )
            raw_response = response.get("result", {})
            actual_exit_price = float(raw_response.get("avgPrice") or exit_price)
            filled_qty = float(raw_response.get("qty") or reduce_qty)

        entry_order = await db.get(Order, trade.entry_order_id)
        if entry_order is None:
            raise ExecutionError(f"Entry order {trade.entry_order_id} not found for trade reduce")

        exit_order = Order(
            decision_id=entry_order.decision_id,
            exchange_order_id=raw_response.get("orderId", ""),
            symbol=pos.symbol,
            side="SELL" if pos.side == "BUY" else "BUY",
            order_type=OrderType.MARKET.value,
            status=OrderStatus.FILLED.value,
            qty=reduce_qty,
            price=exit_price,
            filled_price=actual_exit_price,
            filled_qty=filled_qty,
            fee_usd=(actual_exit_price * filled_qty) * 0.0006 if pos.mode != TradingMode.DRY_RUN.value else 0.0,
            mode=pos.mode,
            raw_response=raw_response,
        )
        db.add(exit_order)
        await db.flush()

        if pos.side == "BUY":
            realized_pnl = (actual_exit_price - pos.entry_price) * filled_qty
        else:
            realized_pnl = (pos.entry_price - actual_exit_price) * filled_qty

        remaining_qty = round(max(float(pos.qty) - filled_qty, 0.0), 8)
        pos.qty = remaining_qty
        pos.current_price = actual_exit_price
        if remaining_qty > 0:
            if pos.side == "BUY":
                unrealized_pnl = (actual_exit_price - pos.entry_price) * remaining_qty
            else:
                unrealized_pnl = (pos.entry_price - actual_exit_price) * remaining_qty
            pos.unrealized_pnl = round(unrealized_pnl, 4)
            pos.unrealized_pnl_pct = round(
                unrealized_pnl / (pos.entry_price * remaining_qty) * 100
                if pos.entry_price > 0 and remaining_qty > 0 else 0.0,
                4,
            )
        else:
            pos.unrealized_pnl = 0.0
            pos.unrealized_pnl_pct = 0.0

        trade.remaining_qty = round(max(float(trade.remaining_qty or trade.qty) - filled_qty, 0.0), 8)
        trade.realized_pnl_usd = round(float(trade.realized_pnl_usd or 0.0) + realized_pnl, 4)
        trade.partial_exit_count = int(trade.partial_exit_count or 0) + 1
        trade.pnl_usd = trade.realized_pnl_usd

        logger.info(
            "position_partially_reduced",
            symbol=pos.symbol,
            side=pos.side,
            reduced_qty=filled_qty,
            remaining_qty=remaining_qty,
            realized_pnl=round(realized_pnl, 4),
            reason=reason,
        )
        return {
            "event_type": "REDUCE",
            "symbol": pos.symbol,
            "side": pos.side,
            "reason": reason,
            "entry_price": pos.entry_price,
            "exit_price": actual_exit_price,
            "reduced_qty": filled_qty,
            "remaining_qty": remaining_qty,
            "pnl_usd": round(realized_pnl, 4),
            "trade_id": pos.trade_id,
        }

    async def _maybe_move_stop_to_break_even(
        self,
        pos: Position,
        price: float,
        settings,
        trade: Trade | None,
        exchange: ExchangeService,
        use_testnet: bool | None = None,
    ) -> bool:
        candidate_stop = self._managed_stop(pos, price, settings=settings, trade=trade)
        if candidate_stop is None:
            return False

        if pos.mode == TradingMode.LIVE.value:
            try:
                await exchange.set_trading_stop(
                    symbol=pos.symbol,
                    take_profit=pos.take_profit,
                    stop_loss=candidate_stop,
                    side=pos.side,
                    use_testnet=use_testnet,
                )
            except Exception as e:
                logger.warning(
                    "break_even_exchange_stop_update_failed",
                    symbol=pos.symbol,
                    side=pos.side,
                    stop_loss=candidate_stop,
                    error=str(e),
                )
                return False

        old_stop = pos.stop_loss
        pos.stop_loss = candidate_stop
        if trade is not None:
            trade.stop_loss = candidate_stop
        logger.info(
            "stop_moved_to_break_even",
            symbol=pos.symbol,
            side=pos.side,
            old_stop_loss=old_stop,
            new_stop_loss=candidate_stop,
            current_price=price,
        )
        return True

    @staticmethod
    def _infer_exchange_close_reason(pos: Position, exit_price: float, default_reason: str) -> str:
        tolerance = max(exit_price * 0.001, 1e-6)
        if pos.side == "BUY":
            if pos.take_profit and exit_price >= pos.take_profit - tolerance:
                return TradeStatus.TP_HIT.value
            if pos.stop_loss and exit_price <= pos.stop_loss + tolerance:
                return TradeStatus.SL_HIT.value
        else:
            if pos.take_profit and exit_price <= pos.take_profit + tolerance:
                return TradeStatus.TP_HIT.value
            if pos.stop_loss and exit_price >= pos.stop_loss - tolerance:
                return TradeStatus.SL_HIT.value
        return default_reason

    async def update_positions(
        self,
        db: AsyncSession,
        current_prices: dict[str, float],
        settings,
        exchange: ExchangeService,
        use_testnet: bool | None = None,
    ) -> list[dict]:
        """
        Update unrealized PnL for all open positions.
        Returns list of positions that hit SL or TP.
        """
        result = await db.execute(
            select(Position).where(Position.is_open == True)  # noqa: E712
        )
        positions = result.scalars().all()

        triggered = []

        for pos in positions:
            try:
                price = current_prices.get(pos.symbol)
                if price is None:
                    continue

                pos.current_price = price

                # Calculate unrealized PnL
                if pos.side == "BUY":
                    pnl = (price - pos.entry_price) * pos.qty
                else:  # SELL (short)
                    pnl = (pos.entry_price - price) * pos.qty

                pos.unrealized_pnl = round(pnl, 4)
                pos.unrealized_pnl_pct = round(
                    pnl / (pos.entry_price * pos.qty) * 100
                    if pos.entry_price > 0 and pos.qty > 0 else 0.0,
                    4,
                )

                trade = await db.get(Trade, pos.trade_id)
                review_action = await self._maybe_apply_position_review(
                    pos,
                    price,
                    db,
                    settings,
                    trade=trade,
                    exchange=exchange,
                    use_testnet=use_testnet,
                )
                if review_action and review_action.get("action") == "CLOSE":
                    actual_exit_price = await self._close_position(
                        db,
                        pos,
                        price,
                        TradeStatus.CLOSED.value,
                        exchange=exchange,
                        use_testnet=use_testnet,
                    )
                    actual_pnl = float(trade.pnl_usd or pos.unrealized_pnl or 0.0)
                    actual_pnl_pct = float(trade.pnl_pct or pos.unrealized_pnl_pct or 0.0)
                    streak_info = await record_trade_close(
                        symbol=pos.symbol,
                        is_loss=actual_pnl < 0,
                        symbol_loss_streak_limit=settings.SYMBOL_LOSS_STREAK_LIMIT,
                        symbol_cool_off_minutes=settings.SYMBOL_COOL_OFF_MINUTES,
                        global_loss_streak_limit=settings.GLOBAL_LOSS_STREAK_LIMIT,
                        global_cool_off_minutes=settings.GLOBAL_COOL_OFF_MINUTES,
                    )
                    triggered.append({
                        "event_type": "CLOSE",
                        "symbol": pos.symbol,
                        "side": pos.side,
                        "reason": f"LLM_REVIEW_CLOSE: {review_action.get('reasoning', '')[:120]}",
                        "entry_price": pos.entry_price,
                        "exit_price": actual_exit_price,
                        "pnl_usd": actual_pnl,
                        "pnl_pct": actual_pnl_pct,
                        "qty": pos.qty,
                        "trade_id": pos.trade_id,
                        "streak_info": streak_info,
                    })
                    continue
                if review_action and review_action.get("action") == "REDUCE":
                    reduce_event = await self._reduce_position(
                        db,
                        pos,
                        reduce_qty=float(review_action.get("reduce_qty") or 0.0),
                        exit_price=price,
                        reason=f"LLM_REVIEW_REDUCE: {review_action.get('reasoning', '')[:120]}",
                        exchange=exchange,
                        use_testnet=use_testnet,
                    )
                    triggered.append(reduce_event)
                    continue

                await self._maybe_move_stop_to_break_even(
                    pos,
                    price,
                    settings,
                    trade=trade,
                    exchange=exchange,
                    use_testnet=use_testnet,
                )

                # Check SL/TP
                sl_hit = self._check_sl(pos, price)
                tp_hit = self._check_tp(pos, price)

                if sl_hit or tp_hit:
                    close_reason = TradeStatus.SL_HIT if sl_hit else TradeStatus.TP_HIT
                    actual_exit_price = await self._close_position(
                        db,
                        pos,
                        price,
                        close_reason.value,
                        exchange=exchange,
                        use_testnet=use_testnet,
                    )
                    actual_pnl = float(trade.pnl_usd or pos.unrealized_pnl or 0.0)
                    actual_pnl_pct = float(trade.pnl_pct or pos.unrealized_pnl_pct or 0.0)
                    streak_info = await record_trade_close(
                        symbol=pos.symbol,
                        is_loss=actual_pnl < 0,
                        symbol_loss_streak_limit=settings.SYMBOL_LOSS_STREAK_LIMIT,
                        symbol_cool_off_minutes=settings.SYMBOL_COOL_OFF_MINUTES,
                        global_loss_streak_limit=settings.GLOBAL_LOSS_STREAK_LIMIT,
                        global_cool_off_minutes=settings.GLOBAL_COOL_OFF_MINUTES,
                    )
                    triggered.append({
                        "event_type": "CLOSE",
                        "symbol": pos.symbol,
                        "side": pos.side,
                        "reason": close_reason.value,
                        "entry_price": pos.entry_price,
                        "exit_price": actual_exit_price,
                        "pnl_usd": actual_pnl,
                        "pnl_pct": actual_pnl_pct,
                        "qty": pos.qty,
                        "trade_id": pos.trade_id,
                        "streak_info": streak_info,
                    })
                    logger.info(
                        "position_closed",
                        symbol=pos.symbol,
                        reason=close_reason.value,
                        entry=pos.entry_price,
                        exit=actual_exit_price,
                        pnl=actual_pnl,
                    )
            except Exception as e:
                logger.exception(
                    "position_update_failed",
                    symbol=pos.symbol,
                    trade_id=pos.trade_id,
                    error=str(e),
                )
                continue

        await db.commit()
        return triggered

    def _check_sl(self, pos: Position, price: float) -> bool:
        if pos.side == "BUY":
            return price <= pos.stop_loss
        else:
            return price >= pos.stop_loss

    def _check_tp(self, pos: Position, price: float) -> bool:
        if pos.side == "BUY":
            return price >= pos.take_profit
        else:
            return price <= pos.take_profit

    async def _close_position(
        self,
        db: AsyncSession,
        pos: Position,
        exit_price: float,
        reason: str,
        exchange: ExchangeService,
        use_testnet: bool | None = None,
    ) -> float:
        """Close the tracked position, and send an exchange close in LIVE mode."""
        trade = await db.get(Trade, pos.trade_id)
        if trade is None:
            raise ExecutionError(f"Trade {pos.trade_id} not found for position close")

        actual_exit_price = exit_price
        exit_order_id: int | None = None

        if pos.mode == TradingMode.LIVE.value:
            try:
                response = await exchange.close_position_market(
                    symbol=pos.symbol,
                    side=pos.side,
                    qty=pos.qty,
                    use_testnet=use_testnet,
                )
            except Exception as e:
                if not exchange.is_position_absent_error(e):
                    raise
                logger.warning(
                    "close_position_skipped_exchange_position_missing",
                    symbol=pos.symbol,
                    side=pos.side,
                    qty=pos.qty,
                    reason=reason,
                    error=str(e),
                )
            else:
                result = response.get("result", {})
                actual_exit_price = float(result.get("avgPrice") or exit_price)
                filled_qty = float(result.get("qty") or pos.qty)

                entry_order = await db.get(Order, trade.entry_order_id)
                if entry_order is None:
                    raise ExecutionError(f"Entry order {trade.entry_order_id} not found for trade close")
                exit_order = Order(
                    decision_id=entry_order.decision_id,
                    exchange_order_id=result.get("orderId", ""),
                    symbol=pos.symbol,
                    side="SELL" if pos.side == "BUY" else "BUY",
                    order_type=OrderType.MARKET.value,
                    status=OrderStatus.FILLED.value,
                    qty=pos.qty,
                    price=exit_price,
                    filled_price=actual_exit_price,
                    filled_qty=filled_qty,
                    fee_usd=(actual_exit_price * filled_qty) * 0.0006,
                    mode=pos.mode,
                    raw_response=result,
                )
                db.add(exit_order)
                await db.flush()
                exit_order_id = exit_order.id

        pos.is_open = False
        pos.current_price = actual_exit_price
        if pos.side == "BUY":
            pnl = (actual_exit_price - pos.entry_price) * pos.qty
        else:
            pnl = (pos.entry_price - actual_exit_price) * pos.qty
        pnl_pct = pnl / (pos.entry_price * pos.qty) * 100 if pos.entry_price > 0 and pos.qty > 0 else 0.0
        pos.unrealized_pnl = round(pnl, 4)
        pos.unrealized_pnl_pct = round(pnl_pct, 4)

        if trade:
            remaining_qty = float(trade.remaining_qty or trade.qty or pos.qty)
            if trade.side == "BUY":
                pnl = (actual_exit_price - trade.entry_price) * remaining_qty
            else:
                pnl = (trade.entry_price - actual_exit_price) * remaining_qty

            total_pnl = float(trade.realized_pnl_usd or 0.0) + pnl
            pnl_pct = (
                total_pnl / (trade.entry_price * trade.qty) * 100
                if trade.entry_price > 0 and trade.qty > 0 else 0.0
            )

            trade.exit_price = actual_exit_price
            if exit_order_id is not None:
                trade.exit_order_id = exit_order_id
            trade.remaining_qty = 0.0
            trade.pnl_usd = round(total_pnl, 4)
            trade.pnl_pct = round(pnl_pct, 4)
            trade.status = reason
            trade.closed_at = datetime.now(timezone.utc)
            await self._trade_feedback.upsert_feedback(db, trade)

        return actual_exit_price

    async def get_open_positions(
        self, db: AsyncSession, symbol: str | None = None
    ) -> list[Position]:
        """Return all open positions, optionally filtered by symbol."""
        query = select(Position).where(Position.is_open == True)  # noqa: E712
        if symbol:
            query = query.where(Position.symbol == symbol)
        result = await db.execute(query)
        return list(result.scalars().all())

    async def count_open_positions(self, db: AsyncSession) -> int:
        positions = await self.get_open_positions(db)
        return len(positions)

    async def reconcile_missing_exchange_position(
        self,
        db: AsyncSession,
        symbol: str,
        exit_price: float,
        reason: str = TradeStatus.CLOSED.value,
        settings=None,
    ) -> dict | None:
        positions = await self.get_open_positions(db, symbol=symbol)
        if not positions:
            return None

        pos = positions[0]
        trade = await db.get(Trade, pos.trade_id)
        if trade is None:
            raise ExecutionError(f"Trade {pos.trade_id} not found for position reconciliation")
        effective_reason = self._infer_exchange_close_reason(pos, exit_price, reason)

        pos.is_open = False
        pos.current_price = exit_price
        if pos.side == "BUY":
            pnl = (exit_price - pos.entry_price) * pos.qty
        else:
            pnl = (pos.entry_price - exit_price) * pos.qty
        pnl_pct = pnl / (pos.entry_price * pos.qty) * 100 if pos.entry_price > 0 and pos.qty > 0 else 0.0
        pos.unrealized_pnl = round(pnl, 4)
        pos.unrealized_pnl_pct = round(pnl_pct, 4)

        total_pnl = float(trade.realized_pnl_usd or 0.0) + pnl
        total_pnl_pct = (
            total_pnl / (trade.entry_price * trade.qty) * 100
            if trade.entry_price > 0 and trade.qty > 0 else 0.0
        )
        trade.exit_price = exit_price
        trade.remaining_qty = 0.0
        trade.pnl_usd = round(total_pnl, 4)
        trade.pnl_pct = round(total_pnl_pct, 4)
        trade.status = effective_reason
        trade.closed_at = datetime.now(timezone.utc)
        await self._trade_feedback.upsert_feedback(db, trade)

        is_loss = (trade.pnl_usd or 0.0) < 0
        streak_info = await record_trade_close(
            symbol=symbol,
            is_loss=is_loss,
            symbol_loss_streak_limit=settings.SYMBOL_LOSS_STREAK_LIMIT if settings else 3,
            symbol_cool_off_minutes=settings.SYMBOL_COOL_OFF_MINUTES if settings else 120,
            global_loss_streak_limit=settings.GLOBAL_LOSS_STREAK_LIMIT if settings else 4,
            global_cool_off_minutes=settings.GLOBAL_COOL_OFF_MINUTES if settings else 180,
        )
        logger.warning(
            "position_reconciled_from_exchange",
            symbol=symbol,
            exit_price=exit_price,
            reason=effective_reason,
            pnl_usd=trade.pnl_usd,
            pnl_pct=trade.pnl_pct,
        )
        return {
            "symbol": pos.symbol,
            "side": pos.side,
            "reason": effective_reason,
            "entry_price": pos.entry_price,
            "exit_price": exit_price,
            "pnl_usd": trade.pnl_usd,
            "pnl_pct": trade.pnl_pct,
            "qty": pos.qty,
            "trade_id": pos.trade_id,
            "streak_info": streak_info,
        }
