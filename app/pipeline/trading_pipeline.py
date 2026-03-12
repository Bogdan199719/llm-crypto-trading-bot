"""
Trading Pipeline: orchestrates the full analysis and execution cycle per symbol.
Flow: market data → indicators → snapshot → LLM → validate → risk → execute → notify
"""
import math
import traceback
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models.alert import Alert
from app.models.bot_state import BotState
from app.models.error_log import ErrorLog
from app.models.llm_signal import LLMSignal
from app.models.market_snapshot import MarketSnapshot
from app.models.system_event import SystemEvent
from app.models.trade_decision import TradeDecision
from app.models.trade import Trade
from app.services.deepseek_service import DeepSeekService
from app.services.exchange_service import ExchangeService
from app.services.execution_engine import ExecutionEngine
from app.services.indicator_service import IndicatorService
from app.services.market_context_service import MarketContextService
from app.services.multi_agent_decision_service import MultiAgentDecisionService
from app.services.news_macro_context_service import NewsMacroContextService
from app.services.notification_service import NotificationService
from app.services.position_manager import PositionManager
from app.services.reflection_memory_service import ReflectionMemoryService
from app.services.risk_manager import RiskManager
from app.services.runtime_settings import get_runtime_settings
from app.services.signal_builder import SignalBuilder
from app.services.shadow_evaluation_service import ShadowEvaluationService
from app.services.validator import Validator
from app.utils.enums import DecisionAction, Direction, TradingMode
from app.utils.exceptions import (
    ExchangeConnectionError,
    LLMConnectionError,
    PipelineLockError,
)
from app.utils.llm_cost import estimate_deepseek_cost_usd
from app.utils.logging_config import get_logger
from app.utils.redis_client import (
    acquire_pipeline_lock,
    release_pipeline_lock,
    set_cooldown,
)

logger = get_logger(__name__)


class TradingPipeline:
    def __init__(
        self,
        settings: Settings,
        session_factory: async_sessionmaker,
        exchange: ExchangeService,
        indicator_svc: IndicatorService,
        signal_builder: SignalBuilder,
        deepseek: DeepSeekService,
        multi_agent: MultiAgentDecisionService | None,
        validator: Validator,
        risk_manager: RiskManager,
        execution_engine: ExecutionEngine,
        position_manager: PositionManager,
        notification: NotificationService,
        market_context: MarketContextService | None = None,
        news_macro_context: NewsMacroContextService | None = None,
        reflection_memory: ReflectionMemoryService | None = None,
    ):
        self._settings = settings
        self._session_factory = session_factory
        self._exchange = exchange
        self._indicators = indicator_svc
        self._signal_builder = signal_builder
        self._deepseek = deepseek
        self._multi_agent = multi_agent
        self._validator = validator
        self._risk_manager = risk_manager
        self._execution = execution_engine
        self._position_manager = position_manager
        self._notification = notification
        self._market_context = market_context
        self._news_macro_context = news_macro_context
        self._reflection_memory = reflection_memory
        # Track which daily limits have already triggered a notification (reset each day)
        self._daily_limit_notified: set[str] = set()
        self._position_sync_notified: set[tuple[str, ...]] = set()
        self._llm_budget_notified_day: str | None = None

    @staticmethod
    def _multi_agent_allows_second_opinion(llm_raw_result: dict) -> bool:
        raw = llm_raw_result.get("raw") or {}
        critic = raw.get("critic") or {}
        if not isinstance(critic, dict):
            return True
        return not MultiAgentDecisionService._critic_blocks_trade(critic)

    async def run_for_symbol(self, symbol: str) -> None:
        """
        Main trading cycle for a single symbol.
        Protected by a Redis lock to prevent concurrent runs.
        """
        # Acquire lock to prevent overlapping pipeline runs for same symbol
        lock_acquired = await acquire_pipeline_lock(symbol)
        if not lock_acquired:
            logger.warning("pipeline_already_running", symbol=symbol)
            return

        try:
            await self._run(symbol)
        finally:
            await release_pipeline_lock(symbol)

    async def _run(self, symbol: str) -> None:
        """Inner pipeline logic. Errors here are caught, logged, and alerted."""
        async with self._session_factory() as db:
            try:
                await self._execute_pipeline(symbol, db)
                await db.commit()
            except ExchangeConnectionError as e:
                await db.rollback()
                logger.error("exchange_connection_error", symbol=symbol, error=str(e))
                await self._log_error(db, "exchange", type(e).__name__, str(e), symbol, traceback.format_exc())
                await db.commit()
                await self._notification.notify_exchange_down()
                # Activate safe mode on exchange failure
                await self._activate_safe_mode(db)
            except LLMConnectionError as e:
                await db.rollback()
                logger.error("llm_connection_error", symbol=symbol, error=str(e))
                await self._log_error(db, "llm", type(e).__name__, str(e), symbol, traceback.format_exc())
                await db.commit()
                await self._notification.notify_llm_error(str(e))
            except Exception as e:
                await db.rollback()
                logger.exception("pipeline_error", symbol=symbol, error=str(e))
                await self._log_error(db, "pipeline", type(e).__name__, str(e), symbol, traceback.format_exc())
                await db.commit()
                await self._notification.notify_error("pipeline", f"[{symbol}] {str(e)[:300]}")

    async def _execute_pipeline(self, symbol: str, db: AsyncSession) -> None:
        """The actual pipeline steps. Any exception propagates up to _run()."""
        logger.info("pipeline_start", symbol=symbol)
        runtime_settings = await get_runtime_settings(db)

        # ── 1. Read BotState ──
        bot_state = await db.get(BotState, 1)
        if bot_state is None:
            logger.error("bot_state_missing")
            return

        # Update heartbeat and last run
        bot_state.last_heartbeat = datetime.now(timezone.utc)
        bot_state.last_pipeline_run = datetime.now(timezone.utc)

        # Don't proceed if paused
        if bot_state.is_paused:
            logger.info("pipeline_skipped_paused", symbol=symbol)
            return

        # ── 2. Fetch market data ──
        ohlcv_df = await self._exchange.fetch_ohlcv(
            symbol,
            timeframe=runtime_settings.CANDLE_TIMEFRAME,
            limit=runtime_settings.CANDLE_LIMIT,
            use_testnet=runtime_settings.BYBIT_TESTNET,
        )
        if len(ohlcv_df) < 2:
            logger.warning("pipeline_skipped_not_enough_candles", symbol=symbol, candles=len(ohlcv_df))
            return

        analysis_df = ohlcv_df.iloc[:-1].copy()
        current_candle_time = analysis_df.index[-1].to_pydatetime()
        if runtime_settings.LLM_ONLY_ON_NEW_CANDLE:
            latest_snapshot = (
                await db.execute(
                    select(MarketSnapshot)
                    .where(MarketSnapshot.symbol == symbol)
                    .order_by(MarketSnapshot.candle_time.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest_snapshot and latest_snapshot.candle_time == current_candle_time:
                logger.info(
                    "pipeline_skipped_same_candle",
                    symbol=symbol,
                    candle_time=current_candle_time.isoformat(),
                )
                return

        ticker = await self._exchange.fetch_ticker(
            symbol, use_testnet=runtime_settings.BYBIT_TESTNET
        )

        # ── 3. Calculate indicators ──
        indicators = self._indicators.calculate(analysis_df, runtime_settings)
        higher_timeframe_context: dict[str, dict] = {}
        for timeframe in runtime_settings.HTF_TIMEFRAMES:
            htf_df = await self._exchange.fetch_ohlcv(
                symbol,
                timeframe=timeframe,
                limit=runtime_settings.CANDLE_LIMIT,
                use_testnet=runtime_settings.BYBIT_TESTNET,
            )
            if len(htf_df) < 2:
                continue
            htf_indicators = self._indicators.calculate(htf_df.iloc[:-1].copy(), runtime_settings)
            higher_timeframe_context[timeframe] = {
                "trend": self._indicators.get_trend_description(htf_indicators),
                "rsi": htf_indicators.get("rsi"),
                "rsi_zone": (
                    "overbought" if (htf_indicators.get("rsi") is not None and htf_indicators.get("rsi") >= 70)
                    else "oversold" if (htf_indicators.get("rsi") is not None and htf_indicators.get("rsi") <= 30)
                    else "neutral"
                ),
                "macd_hist": htf_indicators.get("macd_hist"),
                "atr_pct": htf_indicators.get("atr_pct"),
            }

        # ── 4. Get balance and open positions ──
        balance = await self._exchange.get_balance(
            mode=bot_state.mode,
            dry_run_balance=runtime_settings.DRY_RUN_BALANCE,
            use_testnet=runtime_settings.BYBIT_TESTNET,
        )
        balance_usdt = balance.get("USDT", runtime_settings.DRY_RUN_BALANCE)
        open_positions = await self._position_manager.get_open_positions(db)
        open_positions_count = len(open_positions)
        active_positions = [
            {
                "symbol": pos.symbol,
                "side": pos.side,
                "entry_price": round(float(pos.entry_price or 0.0), 8),
                "current_price": round(float(pos.current_price or 0.0), 8),
                "unrealized_pnl": round(float(pos.unrealized_pnl or 0.0), 4),
                "unrealized_pnl_pct": round(float(pos.unrealized_pnl_pct or 0.0), 4),
            }
            for pos in open_positions[:5]
        ]
        current_symbol_position = None
        symbol_position = next((pos for pos in open_positions if pos.symbol == symbol), None)
        symbol_position_open = symbol_position is not None
        if symbol_position is not None:
            trade = await db.get(Trade, symbol_position.trade_id)
            held_minutes = None
            if trade and trade.opened_at:
                held_minutes = max(
                    0,
                    int((datetime.now(timezone.utc) - trade.opened_at.replace(tzinfo=timezone.utc)).total_seconds() // 60),
                )
            stop_distance_pct = None
            tp_distance_pct = None
            current_price_val = float(symbol_position.current_price or ticker.get("last") or 0.0)
            if current_price_val > 0 and symbol_position.stop_loss:
                stop_distance_pct = round(abs(current_price_val - float(symbol_position.stop_loss)) / current_price_val * 100, 4)
            if current_price_val > 0 and symbol_position.take_profit:
                tp_distance_pct = round(abs(float(symbol_position.take_profit) - current_price_val) / current_price_val * 100, 4)
            current_symbol_position = {
                "symbol": symbol_position.symbol,
                "side": symbol_position.side,
                "entry_price": round(float(symbol_position.entry_price or 0.0), 8),
                "current_price": round(current_price_val, 8),
                "stop_loss": round(float(symbol_position.stop_loss or 0.0), 8),
                "take_profit": round(float(symbol_position.take_profit or 0.0), 8),
                "unrealized_pnl": round(float(symbol_position.unrealized_pnl or 0.0), 4),
                "unrealized_pnl_pct": round(float(symbol_position.unrealized_pnl_pct or 0.0), 4),
                "held_minutes": held_minutes,
                "distance_to_stop_pct": stop_distance_pct,
                "distance_to_take_profit_pct": tp_distance_pct,
            }
        lot_info = await self._exchange.get_symbol_lot_info(
            symbol,
            use_testnet=runtime_settings.BYBIT_TESTNET,
        )
        derivatives_context = (
            await self._market_context.get_derivatives_context(symbol)
            if self._market_context else {}
        )
        news_macro_context = (
            await self._news_macro_context.build_context(symbol)
            if self._news_macro_context else {}
        )
        reflection_context = (
            await self._reflection_memory.build_context(db, symbol)
            if self._reflection_memory else {}
        )
        if bot_state.mode != TradingMode.DRY_RUN.value:
            max_position_pct = (
                runtime_settings.LIVE_MAX_POSITION_SIZE_PCT
                if bot_state.mode == TradingMode.LIVE.value
                else runtime_settings.MAX_POSITION_SIZE_PCT
            )
            max_leverage = (
                runtime_settings.MAX_DYNAMIC_LEVERAGE
                if runtime_settings.AUTO_LEVERAGE_ENABLED
                else runtime_settings.TRADING_LEVERAGE
            )
            min_executable_notional = max(
                float(lot_info.get("min_notional") or 0.0),
                float(lot_info.get("min_qty") or 0.0) * float(ticker.get("last") or 0.0),
            )
            max_possible_notional = balance_usdt * max_position_pct * max(1.0, float(max_leverage))
            if min_executable_notional > 0 and max_possible_notional < min_executable_notional:
                logger.info(
                    "pipeline_skipped_untradable_symbol",
                    symbol=symbol,
                    balance_usdt=round(balance_usdt, 4),
                    min_executable_notional=round(min_executable_notional, 4),
                    max_possible_notional=round(max_possible_notional, 4),
                    max_position_pct=max_position_pct,
                    max_leverage=max_leverage,
                )
                return

        # ── 5. Build snapshot ──
        snapshot = self._signal_builder.build_snapshot(
            symbol=symbol,
            ohlcv_df=analysis_df,
            indicators=indicators,
            ticker=ticker,
            active_positions=active_positions,
            current_symbol_position=current_symbol_position,
            higher_timeframe_context=higher_timeframe_context,
            derivatives_context=derivatives_context,
            news_macro_context=news_macro_context,
            reflection_context=reflection_context,
            open_positions_count=open_positions_count,
            daily_trade_count=bot_state.daily_trade_count,
            balance_usdt=balance_usdt,
            mode=bot_state.mode,
        )

        # ── 6. Save MarketSnapshot to DB ──
        last_candle = analysis_df.iloc[-1]
        market_snap = MarketSnapshot(
            symbol=symbol,
            timeframe=runtime_settings.CANDLE_TIMEFRAME,
            candle_time=current_candle_time,
            open=float(last_candle["open"]),
            high=float(last_candle["high"]),
            low=float(last_candle["low"]),
            close=float(last_candle["close"]),
            volume=float(last_candle["volume"]),
            current_price=ticker["last"],
            bid=ticker.get("bid"),
            ask=ticker.get("ask"),
            rsi=indicators.get("rsi"),
            ema_9=indicators.get("ema_9"),
            ema_21=indicators.get("ema_21"),
            ema_50=indicators.get("ema_50"),
            macd=indicators.get("macd"),
            macd_signal=indicators.get("macd_signal"),
            macd_hist=indicators.get("macd_hist"),
            atr=indicators.get("atr"),
            volume_change_pct=indicators.get("volume_change_pct"),
            raw_data={
                "indicators": indicators,
                "ticker": ticker,
                "news_macro": news_macro_context,
                "higher_timeframes": higher_timeframe_context,
            },
        )
        db.add(market_snap)
        await db.flush()

        llm_budget_status = await self._check_llm_budget(db, runtime_settings)
        if not llm_budget_status["allowed"]:
            message = (
                "LLM budget reached: "
                f"{llm_budget_status['tokens_used']} tokens / "
                f"${llm_budget_status['cost_used']:.4f} in last 24h"
            )
            logger.warning(
                "llm_budget_reached",
                symbol=symbol,
                tokens_used=llm_budget_status["tokens_used"],
                cost_used=llm_budget_status["cost_used"],
                max_daily_tokens=runtime_settings.LLM_MAX_DAILY_TOKENS,
                max_daily_cost_usd=runtime_settings.LLM_MAX_DAILY_COST_USD,
            )
            current_day = datetime.now(timezone.utc).date().isoformat()
            if self._llm_budget_notified_day != current_day:
                self._llm_budget_notified_day = current_day
                await self._notification.notify_error(
                    "llm_budget",
                    (
                        "Дневной лимит LLM исчерпан. "
                        f"Использовано {llm_budget_status['tokens_used']} токенов и "
                        f"${llm_budget_status['cost_used']:.4f} за последние 24 часа."
                    ),
                )
            return

        # ── 7. DeepSeek LLM analysis ──
        if self._multi_agent is not None:
            try:
                llm_raw_result = await self._multi_agent.analyze(snapshot)
                multi_agent_parsed = llm_raw_result.get("parsed") or {}
                if (
                    multi_agent_parsed.get("direction") == Direction.HOLD.value
                    and self._multi_agent_allows_second_opinion(llm_raw_result)
                ):
                    single_agent_result = await self._deepseek.analyze(snapshot)
                    single_agent_parsed = single_agent_result.get("parsed") or {}
                    if single_agent_parsed.get("direction") in {
                        Direction.BUY.value,
                        Direction.SELL.value,
                    }:
                        logger.info(
                            "multi_agent_second_opinion_promoted",
                            symbol=symbol,
                            multi_agent_direction=multi_agent_parsed.get("direction"),
                            multi_agent_confidence=multi_agent_parsed.get("confidence"),
                            single_agent_direction=single_agent_parsed.get("direction"),
                            single_agent_confidence=single_agent_parsed.get("confidence"),
                        )
                        llm_raw_result = {
                            **single_agent_result,
                            "raw": {
                                "mode": "single_agent_second_opinion",
                                "multi_agent": llm_raw_result.get("raw"),
                                "single_agent": single_agent_result.get("raw"),
                            },
                        }
            except Exception:
                logger.warning("multi_agent_fallback_single_agent", symbol=symbol, exc_info=True)
                llm_raw_result = await self._deepseek.analyze(snapshot)
        else:
            llm_raw_result = await self._deepseek.analyze(snapshot)

        # ── 8. Validate LLM response ──
        is_valid, validation_error, normalized = self._validator.validate(
            llm_raw_result, runtime_settings
        )
        normalized = self._apply_hold_override(normalized)

        # ── 9. Save LLMSignal to DB ──
        llm_signal = LLMSignal(
            snapshot_id=market_snap.id,
            symbol=symbol,
            direction=normalized["direction"],
            confidence=normalized.get("confidence"),
            reasoning=normalized.get("reasoning"),
            key_factors=normalized.get("key_factors"),
            raw_response={"parsed": llm_raw_result.get("parsed"), "raw": llm_raw_result.get("raw")},
            prompt_tokens=llm_raw_result.get("prompt_tokens"),
            completion_tokens=llm_raw_result.get("completion_tokens"),
            latency_ms=llm_raw_result.get("latency_ms"),
            is_valid=is_valid,
            validation_error=validation_error,
        )
        db.add(llm_signal)
        await db.flush()

        if not is_valid:
            await self._notification.notify_error(
                "validator", f"[{symbol}] Invalid LLM response: {validation_error}"
            )

        # ── 10. Risk evaluation ──
        risk_eval = await self._risk_manager.evaluate(
            signal={**normalized, "symbol": symbol},
            bot_state=bot_state,
            open_positions_count=open_positions_count,
            balance_usdt=balance_usdt,
            settings=runtime_settings,
            current_price=ticker["last"],
            atr=indicators.get("atr"),
            market_context={
                "trend": snapshot["indicators"].get("trend"),
                "rsi": snapshot["indicators"].get("rsi"),
                "rsi_zone": snapshot["indicators"].get("rsi_zone"),
                "atr_pct": snapshot["indicators"].get("atr_pct"),
                "spread_pct": snapshot["price"].get("spread_pct"),
                "market_regime": snapshot["indicators"].get("market_regime"),
                "volume_vs_avg_pct": snapshot["indicators"].get("volume_vs_avg_pct"),
                "macd_hist": snapshot["indicators"].get("macd_hist"),
                "higher_timeframes": snapshot.get("higher_timeframes", {}),
                "derivatives": snapshot.get("derivatives", {}),
                "news_macro": snapshot.get("news_macro", {}),
                "reflection": snapshot.get("reflection", {}),
                "recent_candles": snapshot.get("recent_candles", []),
                "symbol_position_open": symbol_position_open,
                "active_positions": active_positions,
                "ema_9": snapshot["indicators"].get("ema_9"),
                "bb_pct": snapshot["indicators"].get("bb_pct"),
                "stochrsi_k": snapshot["indicators"].get("stochrsi_k"),
                "stochrsi_d": snapshot["indicators"].get("stochrsi_d"),
                "adx": snapshot["indicators"].get("adx"),
                "ema_stack_spread_pct": snapshot["indicators"].get("ema_stack_spread_pct"),
                "body_to_range_ratio": snapshot["indicators"].get("body_to_range_ratio"),
                "close_location": snapshot["indicators"].get("close_location"),
                "upper_wick_ratio": snapshot["indicators"].get("upper_wick_ratio"),
                "lower_wick_ratio": snapshot["indicators"].get("lower_wick_ratio"),
                "session_vwap": snapshot["indicators"].get("session_vwap"),
                "vwap_distance_pct": snapshot["indicators"].get("vwap_distance_pct"),
                "bb_squeeze": snapshot["indicators"].get("bb_squeeze"),
            },
        )

        # ── 11. Save TradeDecision to DB ──
        decision = TradeDecision(
            signal_id=llm_signal.id,
            symbol=symbol,
            action=DecisionAction.EXECUTE.value if risk_eval.approved else DecisionAction.REJECT.value,
            reject_reason=risk_eval.reject_reason,
            side=risk_eval.side,
            entry_price=risk_eval.entry_price,
            stop_loss=risk_eval.stop_loss,
            take_profit=risk_eval.take_profit,
            position_size_usd=risk_eval.position_size_usd,
            position_size_base=risk_eval.position_size_base,
            risk_checks=risk_eval.checks,
        )
        db.add(decision)
        await db.flush()
        for row in ShadowEvaluationService.build_rows(
            snapshot_id=market_snap.id,
            signal_id=llm_signal.id,
            symbol=symbol,
            mode=bot_state.mode,
            normalized_signal=normalized,
            decision=decision,
        ):
            db.add(row)

        # ── 11b. Fire one-shot daily limit notifications ──
        if not risk_eval.approved:
            for check_name in ("daily_trades", "daily_loss"):
                check = risk_eval.checks.get(check_name, {})
                if not check.get("passed") and check_name not in self._daily_limit_notified:
                    self._daily_limit_notified.add(check_name)
                    await self._notification.notify_daily_limit_reached(
                        limit_type=check_name,
                        value=check.get("reason", "limit reached"),
                    )

        # ── 12. Notify signal ──
        await self._notification.notify_signal(
            symbol=symbol,
            direction=normalized["direction"],
            confidence=normalized.get("confidence", 0.0),
            reasoning=normalized.get("reasoning", ""),
        )

        # ── 13. Execute trade if approved ──
        if risk_eval.approved:
            # Validate position size against exchange minimum lot size and precision
            raw_qty = risk_eval.position_size_base or 0.0
            qty_step = lot_info["qty_step"]
            min_qty = lot_info["min_qty"]
            min_notional = lot_info.get("min_notional", 0.0)

            # Round qty to exchange precision (floor to avoid exceeding risk budget)
            if qty_step > 0:
                raw_qty = math.floor(raw_qty / qty_step) * qty_step
                raw_qty = round(raw_qty, 8)
                risk_eval.position_size_base = raw_qty
                decision.position_size_base = raw_qty
                if risk_eval.entry_price and raw_qty > 0:
                    adjusted_notional = raw_qty * risk_eval.entry_price
                    risk_eval.position_size_usd = round(adjusted_notional, 2)
                    decision.position_size_usd = round(adjusted_notional, 2)

            if min_qty > 0 and raw_qty < min_qty:
                reject_reason = f"Position size {raw_qty:.6f} below exchange minimum {min_qty}"
                decision.action = DecisionAction.REJECT.value
                decision.reject_reason = reject_reason
                risk_eval.reject_reason = reject_reason
                risk_eval.checks["exchange_min_lot"] = {
                    "passed": False,
                    "reason": reject_reason,
                    "min_qty": min_qty,
                    "qty_step": qty_step,
                    "value": raw_qty,
                }
                decision.risk_checks = risk_eval.checks
                logger.warning(
                    "position_below_min_lot",
                    symbol=symbol,
                    qty=raw_qty,
                    min_qty=min_qty,
                    qty_step=qty_step,
                )
                logger.info(
                    "pipeline_complete",
                    symbol=symbol,
                    direction=normalized["direction"],
                    confidence=normalized.get("confidence"),
                    action=decision.action,
                    reason=reject_reason,
                    failed_checks=[f"exchange_min_lot({reject_reason})"],
                )
                await self._notification.notify_risk_blocked(symbol, reject_reason)
                return

            order_notional = raw_qty * (risk_eval.entry_price or 0.0)
            if min_notional > 0 and order_notional < min_notional:
                entry_price = risk_eval.entry_price or 0.0
                required_qty = raw_qty
                if entry_price > 0 and qty_step > 0:
                    required_qty = math.ceil((min_notional / entry_price) / qty_step) * qty_step
                    required_qty = round(required_qty, 8)
                adjusted_notional = required_qty * entry_price
                capital_limits = risk_eval.checks.get("capital_allocation", {})
                max_notional_by_margin = float(capital_limits.get("max_notional_by_margin_usd") or 0.0)
                max_notional_by_risk = float(capital_limits.get("max_notional_by_risk_usd") or 0.0)
                selected_capital_pct = float(capital_limits.get("value") or 0.0)
                effective_max_position_pct = (
                    runtime_settings.LIVE_MAX_POSITION_SIZE_PCT
                    if bot_state.mode == TradingMode.LIVE.value
                    else runtime_settings.MAX_POSITION_SIZE_PCT
                )
                max_notional_by_effective_max = max_notional_by_margin
                if selected_capital_pct > 0:
                    max_notional_by_effective_max = max(
                        max_notional_by_margin,
                        max_notional_by_margin * (effective_max_position_pct / selected_capital_pct),
                    )
                min_notional_tolerance = 1.07
                effective_max_with_tolerance = max_notional_by_effective_max * min_notional_tolerance
                can_raise_to_minimum = (
                    required_qty >= min_qty
                    and adjusted_notional >= min_notional
                    and (
                        max_notional_by_effective_max <= 0
                        or adjusted_notional <= effective_max_with_tolerance
                    )
                    and (max_notional_by_risk <= 0 or adjusted_notional <= max_notional_by_risk)
                )

                if can_raise_to_minimum:
                    adjusted_margin_used = adjusted_notional / (risk_eval.leverage or 1.0)
                    risk_eval.position_size_base = required_qty
                    risk_eval.position_size_usd = round(adjusted_notional, 2)
                    risk_eval.margin_used_usd = round(adjusted_margin_used, 2)
                    decision.position_size_base = required_qty
                    decision.position_size_usd = round(adjusted_notional, 2)
                    risk_eval.checks["exchange_min_notional"] = {
                        "passed": True,
                        "reason": f"Raised order notional to exchange minimum ${min_notional:.4f}",
                        "min_notional": min_notional,
                        "original_value": round(order_notional, 6),
                        "adjusted_value": round(adjusted_notional, 6),
                        "tolerance_multiplier": min_notional_tolerance,
                    }
                    risk_eval.checks["capital_allocation"]["margin_used_usd"] = round(adjusted_margin_used, 2)
                    risk_eval.checks["capital_allocation"]["notional_usd"] = round(adjusted_notional, 2)
                    decision.risk_checks = risk_eval.checks
                    logger.info(
                        "position_raised_to_min_notional",
                        symbol=symbol,
                        original_notional=round(order_notional, 6),
                        adjusted_notional=round(adjusted_notional, 6),
                        required_qty=required_qty,
                        min_notional=min_notional,
                    )
                else:
                    reject_reason = f"Order notional ${order_notional:.4f} below exchange minimum ${min_notional:.4f}"
                    decision.action = DecisionAction.REJECT.value
                    decision.reject_reason = reject_reason
                    risk_eval.reject_reason = reject_reason
                    risk_eval.checks["exchange_min_notional"] = {
                        "passed": False,
                        "reason": reject_reason,
                        "min_notional": min_notional,
                        "value": round(order_notional, 6),
                    }
                    decision.risk_checks = risk_eval.checks
                    logger.warning(
                        "position_below_min_notional",
                        symbol=symbol,
                        order_notional=round(order_notional, 6),
                        min_notional=min_notional,
                        max_notional_by_margin=max_notional_by_margin,
                        max_notional_by_effective_max=max_notional_by_effective_max,
                        effective_max_with_tolerance=effective_max_with_tolerance,
                        max_notional_by_risk=max_notional_by_risk,
                    )
                    logger.info(
                        "pipeline_complete",
                        symbol=symbol,
                        direction=normalized["direction"],
                        confidence=normalized.get("confidence"),
                        action=decision.action,
                        reason=reject_reason,
                        failed_checks=[f"exchange_min_notional({reject_reason})"],
                    )
                    await self._notification.notify_risk_blocked(symbol, reject_reason)
                    return

            mode = TradingMode(bot_state.mode)
            entry_context = {
                "confidence": normalized.get("confidence"),
                "trend": snapshot["indicators"].get("trend"),
                "market_regime": snapshot["indicators"].get("market_regime"),
                "atr_pct": snapshot["indicators"].get("atr_pct"),
                "adx": snapshot["indicators"].get("adx"),
                "spread_pct": snapshot["price"].get("spread_pct"),
                "setup_score": ((risk_eval.checks.get("setup_score") or {}).get("value")),
                "trade_profile": ((risk_eval.checks.get("trade_profile") or {}).get("value")),
                "reward_to_risk": ((risk_eval.checks.get("risk_budget") or {}).get("reward_to_risk")),
                "stop_distance_pct": ((risk_eval.checks.get("risk_budget") or {}).get("stop_distance_pct")),
                "htf_alignment": snapshot.get("higher_timeframes", {}),
                "rsi": snapshot["indicators"].get("rsi"),
                "volume_vs_avg_pct": snapshot["indicators"].get("volume_vs_avg_pct"),
                "ema_stack_spread_pct": snapshot["indicators"].get("ema_stack_spread_pct"),
                "reflection": snapshot.get("reflection", {}),
                "trade_plan": (risk_eval.checks.get("llm_trade_plan") or {}),
            }
            order = await self._execution.execute(
                decision,
                mode,
                self._exchange,
                db,
                use_testnet=runtime_settings.BYBIT_TESTNET,
                leverage=risk_eval.leverage or runtime_settings.TRADING_LEVERAGE,
                entry_context=entry_context,
            )

            # Notify about opened trade
            await self._notification.notify_trade_opened(decision, order)

            # Set cooldown on symbol
            await set_cooldown(symbol, risk_eval.cooldown_minutes or runtime_settings.COOLDOWN_MINUTES)

            # Increment daily counter
            bot_state.daily_trade_count += 1
        else:
            # Only notify risk block if it wasn't just a HOLD signal
            if normalized["direction"] != "HOLD":
                await self._notification.notify_risk_blocked(symbol, risk_eval.reject_reason or "unknown")

        # Summarise all failed checks for easier debugging
        failed_checks = [
            f"{name}({info['reason']})"
            for name, info in risk_eval.checks.items()
            if not info.get("passed", True)
        ]
        logger.info(
            "pipeline_complete",
            symbol=symbol,
            direction=normalized["direction"],
            confidence=normalized.get("confidence"),
            action=decision.action,
            reason=risk_eval.reject_reason,
            failed_checks=failed_checks or None,
        )

    async def _check_llm_budget(self, db: AsyncSession, settings: Settings) -> dict[str, int | float | bool]:
        token_cap = int(settings.LLM_MAX_DAILY_TOKENS or 0)
        cost_cap = float(settings.LLM_MAX_DAILY_COST_USD or 0.0)
        if token_cap <= 0 and cost_cap <= 0:
            return {
                "allowed": True,
                "tokens_used": 0,
                "cost_used": 0.0,
            }

        result = await db.execute(
            select(
                func.coalesce(func.sum(LLMSignal.prompt_tokens), 0),
                func.coalesce(func.sum(LLMSignal.completion_tokens), 0),
            ).where(LLMSignal.created_at >= datetime.now(timezone.utc) - timedelta(hours=24))
        )
        prompt_tokens, completion_tokens = result.one()
        prompt_tokens = int(prompt_tokens or 0)
        completion_tokens = int(completion_tokens or 0)
        total_tokens = prompt_tokens + completion_tokens
        cost_used = estimate_deepseek_cost_usd(prompt_tokens, completion_tokens)

        token_ok = token_cap <= 0 or total_tokens < token_cap
        cost_ok = cost_cap <= 0 or cost_used < cost_cap
        return {
            "allowed": token_ok and cost_ok,
            "tokens_used": total_tokens,
            "cost_used": cost_used,
        }

    def _apply_hold_override(self, normalized: dict) -> dict:
        """LLM HOLD decisions are respected as-is. No indicator-based override."""
        return normalized

    async def check_sl_tp(self) -> None:
        """
        SL/TP monitoring job: runs every 60 seconds.
        Fetches current prices for all symbols with open positions and checks triggers.
        """
        async with self._session_factory() as db:
            try:
                runtime_settings = await get_runtime_settings(db)
                try:
                    await self._check_position_sync(db, notify=False)
                except Exception as e:
                    logger.warning("position_sync_precheck_failed", error=str(e))
                open_positions = await self._position_manager.get_open_positions(db)
                tracked_symbols = sorted({pos.symbol for pos in open_positions})

                if not tracked_symbols:
                    return

                # Get current prices only for symbols with actual open positions
                current_prices = {}
                for symbol in tracked_symbols:
                    try:
                        ticker = await self._exchange.fetch_ticker(
                            symbol, use_testnet=runtime_settings.BYBIT_TESTNET
                        )
                        current_prices[symbol] = ticker["last"]
                    except Exception as e:
                        logger.warning("price_fetch_failed_sltp", symbol=symbol, error=str(e))

                try:
                    triggered = await self._position_manager.update_positions(
                        db,
                        current_prices,
                        runtime_settings,
                        exchange=self._exchange,
                        use_testnet=runtime_settings.BYBIT_TESTNET,
                    )
                except Exception as e:
                    logger.exception("position_update_cycle_failed", error=str(e))
                    await db.rollback()
                    return

                if triggered:
                    bot_state = await db.get(BotState, 1)
                for event in triggered:
                    try:
                        if event.get("event_type") == "REDUCE":
                            await self._notification.notify_trade_reduced(
                                symbol=event["symbol"],
                                side=event["side"],
                                entry=event["entry_price"],
                                exit_price=event["exit_price"],
                                reduced_qty=event.get("reduced_qty", 0.0),
                                remaining_qty=event.get("remaining_qty", 0.0),
                                realized_pnl_usd=event["pnl_usd"],
                                reason=event["reason"],
                            )
                        else:
                            if triggered and bot_state and (event.get("pnl_usd") or 0.0) < 0:
                                bot_state.daily_loss_usd = round(
                                    (bot_state.daily_loss_usd or 0.0) + abs(event["pnl_usd"]), 4
                                )
                            await self._notification.notify_trade_closed(
                                symbol=event["symbol"],
                                side=event["side"],
                                entry=event["entry_price"],
                                exit_price=event["exit_price"],
                                pnl_usd=event["pnl_usd"],
                                pnl_pct=event.get("pnl_pct", 0.0),
                                reason=event["reason"],
                                streak_info=event.get("streak_info"),
                            )
                    except Exception as e:
                        logger.warning(
                            "trade_close_notification_failed",
                            symbol=event.get("symbol"),
                            reason=event.get("reason"),
                            error=str(e),
                        )

                try:
                    await self._check_position_sync(db, notify=True)
                except Exception as e:
                    logger.warning("position_sync_postcheck_failed", error=str(e))
                await db.commit()
            except Exception as e:
                logger.exception("sltp_monitor_error", error=str(e))

    async def heartbeat(self) -> None:
        """Update last_heartbeat in BotState every 5 minutes."""
        async with self._session_factory() as db:
            bot_state = await db.get(BotState, 1)
            if bot_state:
                bot_state.last_heartbeat = datetime.now(timezone.utc)
                await self._check_position_sync(db)
                await db.commit()

    async def _check_position_sync(self, db: AsyncSession, notify: bool = True) -> None:
        runtime_settings = await get_runtime_settings(db)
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
        exchange_positions = await self._exchange.get_all_open_positions_exchange(
            symbols=tracked_symbols,
            use_testnet=runtime_settings.BYBIT_TESTNET,
        )
        if tracked_symbols and not exchange_positions and open_db_symbols:
            open_symbol_snapshot = await self._exchange.get_all_open_positions_exchange(
                symbols=open_db_symbols,
                use_testnet=runtime_settings.BYBIT_TESTNET,
            )
            if open_symbol_snapshot:
                exchange_positions = open_symbol_snapshot
            else:
                logger.warning(
                    "position_sync_snapshot_unavailable",
                    tracked_symbols=sorted(tracked_symbols),
                    db_symbols=sorted(open_db_symbols),
                )
                return
        exchange_symbols = {
            symbol
            for symbol, positions in exchange_positions.items()
            if any(
                float(pos.get("size") or 0.0) > 0 and str(pos.get("side") or "").upper() in {"BUY", "SELL"}
                for pos in positions
            )
        }

        missing_in_db = sorted(exchange_symbols - open_db_symbols)
        missing_on_exchange = sorted(open_db_symbols - exchange_symbols)
        mismatch_key = tuple(missing_in_db + ["|"] + missing_on_exchange)

        if missing_in_db or missing_on_exchange:
            if notify:
                logger.error(
                    "position_sync_mismatch",
                    db_symbols=sorted(open_db_symbols),
                    exchange_symbols=sorted(exchange_symbols),
                    missing_in_db=missing_in_db,
                    missing_on_exchange=missing_on_exchange,
                )
                if mismatch_key not in self._position_sync_notified:
                    self._position_sync_notified.add(mismatch_key)
                    await self._notification.notify_position_sync_issue(
                        db_symbols=sorted(open_db_symbols),
                        exchange_symbols=sorted(exchange_symbols),
                        missing_in_db=missing_in_db,
                        missing_on_exchange=missing_on_exchange,
                    )
        for symbol in missing_on_exchange:
            try:
                ticker = await self._exchange.fetch_ticker(
                    symbol,
                    use_testnet=runtime_settings.BYBIT_TESTNET,
                )
                event = await self._position_manager.reconcile_missing_exchange_position(
                    db,
                    symbol=symbol,
                    exit_price=float(ticker.get("last") or 0.0),
                    reason="EXCHANGE_SYNC_CLOSED",
                    settings=runtime_settings,
                )
                if event:
                    await self._notification.notify_trade_closed(
                        symbol=event["symbol"],
                        side=event["side"],
                        entry=event["entry_price"],
                        exit_price=event["exit_price"],
                        pnl_usd=event["pnl_usd"],
                        pnl_pct=event.get("pnl_pct", 0.0),
                        reason=event["reason"],
                        streak_info=event.get("streak_info"),
                    )
            except Exception as e:
                logger.exception("position_sync_reconcile_failed", symbol=symbol, error=str(e))
        if not missing_in_db and not missing_on_exchange:
            self._position_sync_notified.clear()

    async def daily_reset(self) -> None:
        """Reset daily counters at midnight UTC."""
        self._daily_limit_notified.clear()
        async with self._session_factory() as db:
            bot_state = await db.get(BotState, 1)
            if bot_state:
                bot_state.daily_trade_count = 0
                bot_state.daily_loss_usd = 0.0
                bot_state.daily_reset_at = datetime.now(timezone.utc)
                await db.commit()
                logger.info("daily_reset_done")

    async def db_cleanup(self) -> None:
        """
        Nightly retention job: delete old rows from high-volume tables.
        Keeps market_snapshots for 30 days, llm_signals for 60 days,
        error_logs/alerts/system_events for 90 days.
        """
        cutoffs = {
            MarketSnapshot: 30,
            LLMSignal: 60,
            ErrorLog: 90,
            Alert: 90,
            SystemEvent: 90,
        }
        async with self._session_factory() as db:
            try:
                now = datetime.now(timezone.utc)
                total_deleted = 0
                for model, days in cutoffs.items():
                    cutoff = now - timedelta(days=days)
                    result = await db.execute(
                        delete(model).where(model.created_at < cutoff)
                    )
                    deleted = result.rowcount
                    total_deleted += deleted
                    if deleted:
                        logger.info(
                            "db_cleanup_table",
                            table=model.__tablename__,
                            deleted=deleted,
                            cutoff_days=days,
                        )
                await db.commit()
                logger.info("db_cleanup_done", total_deleted=total_deleted)
            except Exception as e:
                await db.rollback()
                logger.exception("db_cleanup_error", error=str(e))

    async def _activate_safe_mode(self, db: AsyncSession) -> None:
        """Activate safe mode on critical failures (e.g., exchange down)."""
        bot_state = await db.get(BotState, 1)
        if bot_state and not bot_state.is_safe_mode:
            bot_state.is_safe_mode = True
            await db.commit()
            await self._notification.notify_safe_mode(activated=True)

    async def _log_error(
        self, db: AsyncSession, component: str, error_type: str,
        message: str, symbol: str | None, tb: str | None
    ) -> None:
        """Save error to DB error_logs table."""
        try:
            err = ErrorLog(
                component=component,
                error_type=error_type,
                message=message[:2000],
                symbol=symbol,
                traceback=tb[:5000] if tb else None,
            )
            db.add(err)
        except Exception:
            logger.exception("failed_to_log_error")
