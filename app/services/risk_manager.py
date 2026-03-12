"""
Risk Manager: the final safety gate before any trade execution.
All capital protection logic lives here.
SL/TP and position sizing are computed here — NOT delegated to the LLM.
"""
import math
from dataclasses import dataclass

from app.config import Settings
from app.models.bot_state import BotState
from app.utils.enums import Direction, TradingMode
from app.utils.logging_config import get_logger
from app.utils.redis_client import (
    get_global_cool_off_remaining,
    get_symbol_cool_off_remaining,
    is_global_in_cool_off,
    is_in_cooldown,
    is_symbol_in_cool_off,
)

logger = get_logger(__name__)


@dataclass
class RiskCheckResult:
    name: str
    passed: bool
    reason: str


@dataclass
class RiskEvaluation:
    approved: bool
    reject_reason: str | None
    checks: dict[str, dict]  # {check_name: {passed, reason}}
    cooldown_minutes: int | None = None
    side: str | None = None
    entry_price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    position_size_usd: float | None = None
    position_size_base: float | None = None
    leverage: float | None = None
    margin_used_usd: float | None = None
    risk_amount_usd: float | None = None


class RiskManager:
    @staticmethod
    def _safe_float(value: object) -> float | None:
        try:
            if value is None:
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _add_quality_component(components: list[tuple[str, float]], label: str, value: float) -> None:
        if abs(value) > 1e-9:
            components.append((label, round(value, 4)))

    @staticmethod
    def _portfolio_selectivity_threshold(
        base_min_confidence: float,
        open_positions_count: int,
        max_open_positions: int,
    ) -> float:
        if max_open_positions <= 1:
            return round(base_min_confidence + 0.03, 2)
        if open_positions_count >= max_open_positions:
            return round(base_min_confidence + 0.03, 2)
        if open_positions_count == max_open_positions - 1:
            return round(base_min_confidence + 0.03, 2)
        return round(base_min_confidence, 2)

    @staticmethod
    def _setup_score_threshold(
        settings: Settings,
        mode: str,
        open_positions_count: int,
        max_open_positions: int,
    ) -> float:
        is_live = mode == TradingMode.LIVE.value
        base_threshold = float(settings.LIVE_MIN_SETUP_SCORE if is_live else settings.MIN_SETUP_SCORE)
        high_selectivity_threshold = float(
            settings.LIVE_HIGH_SELECTIVITY_MIN_SETUP_SCORE
            if is_live else settings.HIGH_SELECTIVITY_MIN_SETUP_SCORE
        )
        if max_open_positions <= 1:
            return high_selectivity_threshold
        if open_positions_count >= max_open_positions:
            return high_selectivity_threshold
        if open_positions_count == max_open_positions - 1:
            return high_selectivity_threshold
        return base_threshold

    def _compute_stop_distance(
        self,
        settings: Settings,
        direction: str,
        price: float,
        atr: float,
        context: dict,
    ) -> tuple[float, dict[str, float | int | str]]:
        atr_stop_distance = atr * settings.ATR_STOP_MULTIPLIER
        structure_stop_distance = 0.0
        recent_candles = context.get("recent_candles") or []
        lookback = max(1, int(settings.STOP_LOOKBACK_CANDLES))
        buffer_atr = max(0.0, atr * float(settings.STOP_STRUCTURE_BUFFER_ATR))

        lows: list[float] = []
        highs: list[float] = []
        for candle in recent_candles[-lookback:]:
            low = self._safe_float((candle or {}).get("low"))
            high = self._safe_float((candle or {}).get("high"))
            if low is not None:
                lows.append(low)
            if high is not None:
                highs.append(high)

        structure_source = "atr_only"
        if direction == Direction.BUY.value and lows:
            structure_level = min(lows) - buffer_atr
            structure_stop_distance = max(price - structure_level, 0.0)
            if structure_stop_distance > 0:
                structure_source = "swing_low"
        elif direction == Direction.SELL.value and highs:
            structure_level = max(highs) + buffer_atr
            structure_stop_distance = max(structure_level - price, 0.0)
            if structure_stop_distance > 0:
                structure_source = "swing_high"

        final_distance = max(atr_stop_distance, structure_stop_distance)
        return final_distance, {
            "atr_stop_distance": round(atr_stop_distance, 6),
            "structure_stop_distance": round(structure_stop_distance, 6),
            "lookback_candles": lookback,
            "structure_source": structure_source,
            "buffer_atr": round(buffer_atr, 6),
        }

    def _resolve_llm_trade_plan(
        self,
        signal: dict,
        direction: str,
        price: float,
        atr: float,
        settings: Settings,
        context: dict,
        trade_profile: str,
        default_stop_loss: float,
        default_take_profit: float,
    ) -> tuple[float, float, dict]:
        plan = signal.get("trade_plan")
        if not isinstance(plan, dict):
            return default_stop_loss, default_take_profit, {
                "passed": False,
                "reason": "LLM trade plan missing; using rule-based SL/TP",
                "source": "rule_based",
                "planned_entry_type": "MARKET",
                "execution_entry_type": "MARKET",
            }

        entry_type = str(plan.get("entry_type") or "MARKET").upper()
        suggested_stop = self._safe_float(plan.get("stop_loss"))
        suggested_take_profit = self._safe_float(plan.get("take_profit"))
        suggested_entry = self._safe_float(plan.get("entry_price")) or price
        spread_pct = float(context.get("spread_pct") or 0.0)
        min_rr = 2.2 if trade_profile == "trend_runner" else 1.8
        min_stop_distance = max(atr * 0.6, price * max(spread_pct / 100.0 * 4.0, 0.0015))
        max_stop_distance = max(atr * 3.5, price * 0.06)

        if suggested_stop is None or suggested_take_profit is None:
            return default_stop_loss, default_take_profit, {
                "passed": False,
                "reason": "LLM trade plan incomplete; using rule-based SL/TP",
                "source": "rule_based",
                "planned_entry_type": entry_type,
                "execution_entry_type": "MARKET",
            }

        if direction == Direction.BUY.value:
            geometry_ok = suggested_stop < suggested_entry < suggested_take_profit
            risk_distance = suggested_entry - suggested_stop
            reward_distance = suggested_take_profit - suggested_entry
        else:
            geometry_ok = suggested_take_profit < suggested_entry < suggested_stop
            risk_distance = suggested_stop - suggested_entry
            reward_distance = suggested_entry - suggested_take_profit

        if not geometry_ok or risk_distance <= 0 or reward_distance <= 0:
            return default_stop_loss, default_take_profit, {
                "passed": False,
                "reason": "LLM trade plan geometry invalid; using rule-based SL/TP",
                "source": "rule_based",
                "planned_entry_type": entry_type,
                "execution_entry_type": "MARKET",
            }

        reward_to_risk = reward_distance / risk_distance if risk_distance > 0 else 0.0
        if risk_distance < min_stop_distance or risk_distance > max_stop_distance or reward_to_risk < min_rr:
            return default_stop_loss, default_take_profit, {
                "passed": False,
                "reason": (
                    f"LLM trade plan outside risk bounds (risk={risk_distance:.6f}, rr={reward_to_risk:.2f}); "
                    "using rule-based SL/TP"
                ),
                "source": "rule_based",
                "planned_entry_type": entry_type,
                "execution_entry_type": "MARKET",
                "min_reward_to_risk": round(min_rr, 2),
            }

        execution_entry_type = "MARKET"
        reason = "LLM trade plan accepted for SL/TP"
        if entry_type == "LIMIT":
            reason = "LLM suggested LIMIT entry stored, but execution remains MARKET in live-safe mode"

        return suggested_stop, suggested_take_profit, {
            "passed": True,
            "reason": reason,
            "source": "llm_trade_plan",
            "planned_entry_type": entry_type,
            "execution_entry_type": execution_entry_type,
            "suggested_entry_price": round(suggested_entry, 8),
            "reward_to_risk": round(reward_to_risk, 4),
            "risk_distance": round(risk_distance, 8),
            "take_profit_distance": round(reward_distance, 8),
        }

    def _late_entry_ok(
        self,
        settings: Settings,
        direction: str,
        context: dict,
        atr: float | None,
        current_price: float | None,
    ) -> tuple[bool, str]:
        price = float(current_price or 0.0)
        ema_9 = self._safe_float(context.get("ema_9"))
        bb_pct = self._safe_float(context.get("bb_pct"))
        stoch_k = self._safe_float(context.get("stochrsi_k"))
        stoch_d = self._safe_float(context.get("stochrsi_d"))
        vwap_distance_pct = self._safe_float(context.get("vwap_distance_pct"))
        trend = str(context.get("trend") or "")
        safe_atr = float(atr or 0.0)

        if price <= 0 or ema_9 is None or safe_atr <= 0:
            return True, "OK"

        extension_atr = abs(price - ema_9) / safe_atr
        chase_atr_limit = float(settings.CHASE_ENTRY_ATR_FRACTION)
        bb_limit = float(settings.CHASE_ENTRY_BB_PCT)
        stoch_limit = float(settings.CHASE_ENTRY_STOCH_THRESHOLD)
        continuation_ok = self._strong_continuation_setup(direction, context)

        if continuation_ok:
            chase_atr_limit += 0.15
            bb_limit = min(bb_limit + 0.04, 0.98)
            stoch_limit = min(stoch_limit + 5.0, 95.0)

        if (
            direction == Direction.BUY.value
            and vwap_distance_pct is not None
            and vwap_distance_pct >= 1.2
            and not continuation_ok
        ):
            return False, "Late BUY entry blocked: price is too stretched above session VWAP"

        if (
            direction == Direction.SELL.value
            and vwap_distance_pct is not None
            and vwap_distance_pct <= -1.2
            and not continuation_ok
        ):
            return False, "Late SELL entry blocked: price is too stretched below session VWAP"

        if (
            direction == Direction.BUY.value
            and trend == "strong_uptrend"
            and price > ema_9
            and extension_atr >= chase_atr_limit
            and bb_pct is not None and bb_pct >= bb_limit
            and stoch_k is not None and stoch_k >= stoch_limit
            and stoch_d is not None and stoch_d >= stoch_limit
        ):
            return False, (
                "Late BUY entry blocked: price is too extended above EMA9 with overheated BB/StochRSI"
            )

        if (
            direction == Direction.SELL.value
            and trend == "strong_downtrend"
            and price < ema_9
            and extension_atr >= chase_atr_limit
            and bb_pct is not None and bb_pct <= (1.0 - bb_limit)
            and stoch_k is not None and stoch_k <= (100.0 - stoch_limit)
            and stoch_d is not None and stoch_d <= (100.0 - stoch_limit)
        ):
            return False, (
                "Late SELL entry blocked: price is too extended below EMA9 with overheated BB/StochRSI"
            )

        return True, "OK"

    def _vwap_execution_quality(
        self,
        direction: str,
        context: dict,
    ) -> tuple[float, str]:
        if direction not in {Direction.BUY.value, Direction.SELL.value}:
            return 0.0, "neutral"

        vwap_distance_pct = self._safe_float(context.get("vwap_distance_pct"))
        bb_squeeze = context.get("bb_squeeze")
        volume_vs_avg_pct = self._safe_float(context.get("volume_vs_avg_pct"))
        trend = str(context.get("trend") or "")
        if vwap_distance_pct is None:
            return 0.0, "neutral"

        if direction == Direction.BUY.value and trend == "strong_uptrend":
            if -0.25 <= vwap_distance_pct <= 0.45:
                return 1.0, "trend_pullback_or_reclaim"
            if bb_squeeze and 0.0 <= vwap_distance_pct <= 0.9 and (volume_vs_avg_pct or 0.0) >= 10:
                return 0.6, "squeeze_breakout"
            if vwap_distance_pct > 1.1:
                return -0.7, "overextended_from_vwap"
        if direction == Direction.SELL.value and trend == "strong_downtrend":
            if -0.45 <= vwap_distance_pct <= 0.25:
                return 1.0, "trend_pullback_or_reject"
            if bb_squeeze and -0.9 <= vwap_distance_pct <= 0.0 and (volume_vs_avg_pct or 0.0) >= 10:
                return 0.6, "squeeze_breakout"
            if vwap_distance_pct < -1.1:
                return -0.7, "overextended_from_vwap"
        if abs(vwap_distance_pct) <= 0.2:
            return 0.35, "near_vwap"
        return 0.0, "neutral"

    def _strong_continuation_setup(self, direction: str, context: dict) -> bool:
        trend = str(context.get("trend") or "")
        market_regime = str(context.get("market_regime") or "")
        volume_vs_avg_pct = self._safe_float(context.get("volume_vs_avg_pct"))
        macd_hist = self._safe_float(context.get("macd_hist"))
        rsi = self._safe_float(context.get("rsi"))
        higher_timeframes = context.get("higher_timeframes") or {}

        if direction == Direction.BUY.value:
            if trend != "strong_uptrend" or market_regime != "trend":
                return False
            if macd_hist is not None and macd_hist <= 0:
                return False
            if rsi is not None and rsi > 78:
                return False
            if volume_vs_avg_pct is not None and volume_vs_avg_pct < 10:
                return False
            conflicting = [
                timeframe for timeframe, data in higher_timeframes.items()
                if (data or {}).get("trend") == "strong_downtrend"
            ]
            return len(conflicting) < len(higher_timeframes or {}) if higher_timeframes else True

        if direction == Direction.SELL.value:
            if trend != "strong_downtrend" or market_regime != "trend":
                return False
            if macd_hist is not None and macd_hist >= 0:
                return False
            if rsi is not None and rsi < 22:
                return False
            if volume_vs_avg_pct is not None and volume_vs_avg_pct < 10:
                return False
            conflicting = [
                timeframe for timeframe, data in higher_timeframes.items()
                if (data or {}).get("trend") == "strong_uptrend"
            ]
            return len(conflicting) < len(higher_timeframes or {}) if higher_timeframes else True

        return False

    def _effective_limits(self, settings: Settings, mode: str) -> dict:
        """Return risk limits, applying stricter LIVE overrides when in LIVE mode."""
        is_live = mode == TradingMode.LIVE.value
        return {
            "min_confidence": settings.LIVE_MIN_CONFIDENCE if is_live else settings.MIN_CONFIDENCE,
            "max_position_size_pct": settings.LIVE_MAX_POSITION_SIZE_PCT if is_live else settings.MAX_POSITION_SIZE_PCT,
            "max_daily_loss_pct": settings.LIVE_MAX_DAILY_LOSS_PCT if is_live else settings.MAX_DAILY_LOSS_PCT,
            "max_risk_per_trade_pct": settings.LIVE_MAX_RISK_PER_TRADE_PCT if is_live else settings.MAX_RISK_PER_TRADE_PCT,
            "max_open_positions": settings.LIVE_MAX_OPEN_POSITIONS if is_live else settings.MAX_OPEN_POSITIONS,
            "cooldown_minutes": settings.LIVE_COOLDOWN_MINUTES if is_live else settings.COOLDOWN_MINUTES,
        }

    def _trade_profile(
        self,
        settings: Settings,
        direction: str,
        quality_score: float,
        context: dict,
    ) -> tuple[str, str]:
        if direction not in {Direction.BUY.value, Direction.SELL.value}:
            return "standard", "No directional setup"

        trend = context.get("trend")
        market_regime = context.get("market_regime")
        volume_vs_avg_pct = self._safe_float(context.get("volume_vs_avg_pct"))
        higher_timeframes = context.get("higher_timeframes") or {}

        trend_aligned = (
            (direction == Direction.BUY.value and trend == "strong_uptrend")
            or (direction == Direction.SELL.value and trend == "strong_downtrend")
        )
        aligned_count = 0
        total_count = 0
        for data in higher_timeframes.values():
            total_count += 1
            htf_trend = (data or {}).get("trend")
            if direction == Direction.BUY.value and htf_trend == "strong_uptrend":
                aligned_count += 1
            elif direction == Direction.SELL.value and htf_trend == "strong_downtrend":
                aligned_count += 1
        htf_alignment_ratio = aligned_count / total_count if total_count else 0.0

        if (
            trend_aligned
            and market_regime == "trend"
            and quality_score >= float(settings.TREND_RUNNER_MIN_SETUP_SCORE)
            and (volume_vs_avg_pct is None or volume_vs_avg_pct >= float(settings.TREND_RUNNER_MIN_VOLUME_PCT))
            and htf_alignment_ratio >= 0.5
        ):
            return "trend_runner", "A+ trend setup: aligned trend, regime, volume, and HTF structure"
        return "standard", "Standard execution profile"

    def _trend_strength_ok(
        self,
        settings: Settings,
        direction: str,
        context: dict,
    ) -> tuple[bool, str]:
        if direction not in {Direction.BUY.value, Direction.SELL.value}:
            return True, "OK"

        adx = self._safe_float(context.get("adx"))
        ema_stack_spread_pct = self._safe_float(context.get("ema_stack_spread_pct"))
        trend = str(context.get("trend") or "")
        min_adx = float(settings.MIN_ADX)
        min_ema_spread = float(settings.MIN_EMA_STACK_SPREAD_PCT)
        trend_aligned = (
            (direction == Direction.BUY.value and trend == "strong_uptrend")
            or (direction == Direction.SELL.value and trend == "strong_downtrend")
        )

        adx_ok = adx is None or adx >= min_adx
        spread_ok = ema_stack_spread_pct is None or ema_stack_spread_pct >= min_ema_spread
        if trend_aligned and (adx_ok or spread_ok):
            return True, "OK"
        if not trend_aligned and adx is not None and adx >= float(settings.STRONG_ADX) and spread_ok:
            return True, "OK"

        return False, (
            "Trend structure too weak/noisy for entry: "
            f"ADX={adx if adx is not None else 'n/a'}, "
            f"EMA spread={ema_stack_spread_pct if ema_stack_spread_pct is not None else 'n/a'}%"
        )

    def _entry_candle_quality_ok(
        self,
        settings: Settings,
        direction: str,
        context: dict,
    ) -> tuple[bool, str]:
        if direction not in {Direction.BUY.value, Direction.SELL.value}:
            return True, "OK"

        body_ratio = self._safe_float(context.get("body_to_range_ratio"))
        close_location = self._safe_float(context.get("close_location"))
        upper_wick_ratio = self._safe_float(context.get("upper_wick_ratio"))
        lower_wick_ratio = self._safe_float(context.get("lower_wick_ratio"))
        min_body = float(settings.MIN_BODY_TO_RANGE_RATIO)
        max_opp_wick = float(settings.MAX_OPPOSITE_WICK_RATIO)
        min_long_close = float(settings.MIN_CLOSE_LOCATION_LONG)
        max_short_close = float(settings.MAX_CLOSE_LOCATION_SHORT)

        if direction == Direction.BUY.value:
            weak_body = body_ratio is not None and body_ratio < min_body
            weak_close = close_location is not None and close_location < min_long_close
            heavy_wick = upper_wick_ratio is not None and upper_wick_ratio > max_opp_wick
            if (weak_body and weak_close) or (heavy_wick and weak_close):
                return False, (
                    "BUY candle quality is weak: "
                    f"body/range={body_ratio if body_ratio is not None else 'n/a'}, "
                    f"close_location={close_location if close_location is not None else 'n/a'}, "
                    f"upper_wick={upper_wick_ratio if upper_wick_ratio is not None else 'n/a'}"
                )

        if direction == Direction.SELL.value:
            weak_body = body_ratio is not None and body_ratio < min_body
            weak_close = close_location is not None and close_location > max_short_close
            heavy_wick = lower_wick_ratio is not None and lower_wick_ratio > max_opp_wick
            if (weak_body and weak_close) or (heavy_wick and weak_close):
                return False, (
                    "SELL candle quality is weak: "
                    f"body/range={body_ratio if body_ratio is not None else 'n/a'}, "
                    f"close_location={close_location if close_location is not None else 'n/a'}, "
                    f"lower_wick={lower_wick_ratio if lower_wick_ratio is not None else 'n/a'}"
                )

        return True, "OK"

    def _microstructure_ok(
        self,
        direction: str,
        context: dict,
    ) -> tuple[bool, str]:
        if direction not in {Direction.BUY.value, Direction.SELL.value}:
            return True, "OK"

        derivatives = context.get("derivatives") or {}
        orderbook_imbalance = self._safe_float(derivatives.get("orderbook_imbalance_top5"))
        taker_flow_imbalance = self._safe_float(derivatives.get("taker_flow_imbalance"))
        orderbook_spread_bps = self._safe_float(derivatives.get("orderbook_spread_bps"))

        if orderbook_imbalance is None or taker_flow_imbalance is None:
            return True, "OK"

        if direction == Direction.BUY.value:
            opposing = orderbook_imbalance <= -0.20 and taker_flow_imbalance <= -0.15
        else:
            opposing = orderbook_imbalance >= 0.20 and taker_flow_imbalance >= 0.15

        if opposing:
            return False, (
                "Microstructure opposes entry: "
                f"orderbook_imbalance={orderbook_imbalance:.3f}, "
                f"taker_flow_imbalance={taker_flow_imbalance:.3f}, "
                f"orderbook_spread_bps={orderbook_spread_bps if orderbook_spread_bps is not None else 'n/a'}"
            )

        return True, "OK"

    def _primary_htf_alignment_ok(
        self,
        direction: str,
        context: dict,
        confidence: float,
    ) -> tuple[bool, str]:
        if direction not in {Direction.BUY.value, Direction.SELL.value}:
            return True, "OK"

        h1 = (context.get("higher_timeframes") or {}).get("1h") or {}
        h1_trend = str(h1.get("trend") or "")
        if direction == Direction.BUY.value and h1_trend == "strong_downtrend" and confidence < 0.68:
            return False, "Primary 1h trend strongly opposes BUY setup"
        if direction == Direction.SELL.value and h1_trend == "strong_uptrend" and confidence < 0.68:
            return False, "Primary 1h trend strongly opposes SELL setup"
        return True, "OK"

    def _exhausted_trend_entry_ok(
        self,
        direction: str,
        context: dict,
        confidence: float,
    ) -> tuple[bool, str]:
        if direction not in {Direction.BUY.value, Direction.SELL.value}:
            return True, "OK"

        local_rsi = self._safe_float(context.get("rsi"))
        volume_vs_avg_pct = self._safe_float(context.get("volume_vs_avg_pct"))
        h1 = (context.get("higher_timeframes") or {}).get("1h") or {}
        h1_rsi = self._safe_float(h1.get("rsi"))
        h1_trend = str(h1.get("trend") or "")

        if volume_vs_avg_pct is None:
            volume_vs_avg_pct = 0.0

        if (
            direction == Direction.BUY.value
            and h1_trend == "strong_uptrend"
            and h1_rsi is not None and h1_rsi >= 66
            and local_rsi is not None and local_rsi >= 60
            and volume_vs_avg_pct < 40
            and confidence <= 0.66
        ):
            return False, (
                "Late BUY continuation in already-heated trend: "
                f"1h RSI={h1_rsi:.2f}, local RSI={local_rsi:.2f}, volume_vs_avg={volume_vs_avg_pct:.2f}%"
            )

        if (
            direction == Direction.SELL.value
            and h1_trend == "strong_downtrend"
            and h1_rsi is not None and h1_rsi <= 34
            and local_rsi is not None and local_rsi <= 40
            and volume_vs_avg_pct < 40
            and confidence <= 0.66
        ):
            return False, (
                "Late SELL continuation in already-heated trend: "
                f"1h RSI={h1_rsi:.2f}, local RSI={local_rsi:.2f}, volume_vs_avg={volume_vs_avg_pct:.2f}%"
            )

        return True, "OK"

    def _side_memory_ok(
        self,
        direction: str,
        context: dict,
        confidence: float,
    ) -> tuple[bool, str]:
        if direction not in {Direction.BUY.value, Direction.SELL.value}:
            return True, "OK"

        reflection = context.get("reflection") or {}
        recent_loss_streak = int(reflection.get("recent_loss_streak") or 0)
        if direction == Direction.BUY.value:
            side_losses = int(reflection.get("buy_losses") or 0)
            side_wins = int(reflection.get("buy_wins") or 0)
        else:
            side_losses = int(reflection.get("sell_losses") or 0)
            side_wins = int(reflection.get("sell_wins") or 0)

        if side_losses >= 2 and side_wins == 0 and confidence <= 0.66:
            return False, f"Recent {direction} history for symbol is negative ({side_wins} wins / {side_losses} losses)"
        if recent_loss_streak >= 3 and confidence <= 0.68:
            return False, f"Recent symbol loss streak is too high ({recent_loss_streak})"
        return True, "OK"

    def _follow_through_quality_ok(
        self,
        settings: Settings,
        direction: str,
        context: dict,
        confidence: float,
    ) -> tuple[bool, str]:
        if direction not in {Direction.BUY.value, Direction.SELL.value}:
            return True, "OK"

        volume_vs_avg_pct = self._safe_float(context.get("volume_vs_avg_pct"))
        adx = self._safe_float(context.get("adx"))
        trend = str(context.get("trend") or "")
        higher_timeframes = context.get("higher_timeframes") or {}
        has_opposing_or_unconfirmed_htf = False

        for data in higher_timeframes.values():
            htf_trend = str((data or {}).get("trend") or "")
            if direction == Direction.BUY.value and htf_trend not in {"strong_uptrend", "potential_reversal_up"}:
                has_opposing_or_unconfirmed_htf = True
                break
            if direction == Direction.SELL.value and htf_trend not in {"strong_downtrend", "potential_reversal_down"}:
                has_opposing_or_unconfirmed_htf = True
                break

        trend_following = (
            (direction == Direction.BUY.value and trend == "strong_uptrend")
            or (direction == Direction.SELL.value and trend == "strong_downtrend")
        )
        weak_volume = volume_vs_avg_pct is not None and volume_vs_avg_pct <= -15.0
        weak_trend_strength = adx is None or adx < float(settings.STRONG_ADX)

        if trend_following and weak_volume and weak_trend_strength and confidence < 0.70:
            if has_opposing_or_unconfirmed_htf:
                return False, (
                    "Weak follow-through: below-average volume, only moderate trend strength, "
                    "and higher timeframes do not fully confirm continuation"
                )
            return False, (
                "Weak follow-through: below-average volume with only moderate trend strength "
                "is too fragile for continuation entry"
            )

        return True, "OK"

    async def evaluate(
        self,
        signal: dict,
        bot_state: BotState,
        open_positions_count: int,
        balance_usdt: float,
        settings: Settings,
        current_price: float | None = None,
        atr: float | None = None,
        market_context: dict | None = None,
    ) -> RiskEvaluation:
        """
        Run all risk checks in sequence. Returns RiskEvaluation with:
        - approved: True only if ALL checks pass
        - checks: audit trail of every check result
        - trade parameters if approved
        """
        direction = signal.get("direction", Direction.HOLD.value)
        context = market_context or {}
        checks: list[RiskCheckResult] = []
        limits = self._effective_limits(settings, bot_state.mode)

        # ── 1. Bot not paused ──
        checks.append(RiskCheckResult(
            name="not_paused",
            passed=not bot_state.is_paused,
            reason="Bot is paused" if bot_state.is_paused else "OK",
        ))

        # ── 2. Not in safe mode (safe mode only allows HOLD) ──
        safe_mode_blocked = bot_state.is_safe_mode and direction != Direction.HOLD.value
        checks.append(RiskCheckResult(
            name="safe_mode",
            passed=not safe_mode_blocked,
            reason="Safe mode active — only HOLD allowed" if safe_mode_blocked else "OK",
        ))

        # ── 3. Direction must be actionable (not HOLD) ──
        checks.append(RiskCheckResult(
            name="actionable_signal",
            passed=direction != Direction.HOLD.value,
            reason="OK" if direction != Direction.HOLD.value else "Signal is HOLD — no trade needed",
        ))

        direction_allowed = (
            (direction != Direction.BUY.value or settings.ALLOW_LONGS)
            and (direction != Direction.SELL.value or settings.ALLOW_SHORTS)
        )
        checks.append(RiskCheckResult(
            name="direction_enabled",
            passed=direction_allowed,
            reason=(
                f"Direction {direction} disabled by runtime settings"
                if not direction_allowed else "OK"
            ),
        ))

        # ── 4. Confidence threshold (re-checked with effective limit — LIVE may be stricter) ──
        confidence_val = float(signal.get("confidence") or 0.0)
        min_confidence = limits["min_confidence"]
        confidence_ok = direction == Direction.HOLD.value or confidence_val >= min_confidence
        checks.append(RiskCheckResult(
            name="min_confidence",
            passed=confidence_ok,
            reason=(
                f"Confidence {confidence_val:.2f} below effective threshold {min_confidence:.2f}"
                if not confidence_ok else "OK"
            ),
        ))

        # ── 5a. Daily trade count limit ──
        daily_ok = bot_state.daily_trade_count < settings.MAX_TRADES_PER_DAY
        checks.append(RiskCheckResult(
            name="daily_trades",
            passed=daily_ok,
            reason=(
                f"Daily limit reached ({bot_state.daily_trade_count}/{settings.MAX_TRADES_PER_DAY})"
                if not daily_ok else "OK"
            ),
        ))

        # ── 5. Daily loss limit ──
        max_daily_loss = balance_usdt * limits["max_daily_loss_pct"]
        daily_loss_ok = bot_state.daily_loss_usd < max_daily_loss
        checks.append(RiskCheckResult(
            name="daily_loss",
            passed=daily_loss_ok,
            reason=(
                f"Daily loss limit reached (${bot_state.daily_loss_usd:.2f} / ${max_daily_loss:.2f})"
                if not daily_loss_ok else "OK"
            ),
        ))

        # ── 6. Max open positions ──
        max_open = limits["max_open_positions"]
        positions_ok = open_positions_count < max_open
        checks.append(RiskCheckResult(
            name="max_positions",
            passed=positions_ok,
            reason=(
                f"Max open positions reached ({open_positions_count}/{max_open})"
                if not positions_ok else "OK"
            ),
        ))

        # ── 7. Minimum balance ──
        balance_ok = balance_usdt >= settings.MIN_BALANCE_USDT
        checks.append(RiskCheckResult(
            name="min_balance",
            passed=balance_ok,
            reason=(
                f"Balance ${balance_usdt:.2f} below minimum ${settings.MIN_BALANCE_USDT:.2f}"
                if not balance_ok else "OK"
            ),
        ))

        # ── 8. Symbol whitelist ──
        symbol = signal.get("symbol", "")
        whitelist_ok = symbol in settings.TRADING_PAIRS
        checks.append(RiskCheckResult(
            name="whitelist",
            passed=whitelist_ok,
            reason=f"Symbol {symbol} not in whitelist" if not whitelist_ok else "OK",
        ))

        # ── 8b. Do not pyramid into the same symbol ──
        symbol_position_open = bool(context.get("symbol_position_open"))
        checks.append(RiskCheckResult(
            name="symbol_position_limit",
            passed=not symbol_position_open,
            reason=f"Open position already exists for {symbol}" if symbol_position_open else "OK",
        ))

        # ── 9. Cooldown check (via Redis TTL) ──
        in_cooldown = await is_in_cooldown(symbol)
        checks.append(RiskCheckResult(
            name="cooldown",
            passed=not in_cooldown,
            reason=f"Cooldown active for {symbol}" if in_cooldown else "OK",
        ))

        # ── 10. Symbol cool-off after losing streak ──
        symbol_in_cool_off = await is_symbol_in_cool_off(symbol)
        symbol_cool_off_remaining = await get_symbol_cool_off_remaining(symbol) if symbol_in_cool_off else 0
        checks.append(RiskCheckResult(
            name="symbol_cool_off",
            passed=not symbol_in_cool_off,
            reason=(
                f"Symbol cool-off active for {symbol} ({symbol_cool_off_remaining}s remaining)"
                if symbol_in_cool_off else "OK"
            ),
        ))

        # ── 11. Global cool-off after losing streak ──
        global_in_cool_off = await is_global_in_cool_off()
        global_cool_off_remaining = await get_global_cool_off_remaining() if global_in_cool_off else 0
        checks.append(RiskCheckResult(
            name="global_cool_off",
            passed=not global_in_cool_off,
            reason=(
                f"Global cool-off active ({global_cool_off_remaining}s remaining)"
                if global_in_cool_off else "OK"
            ),
        ))

        # ── 12. Indicator sanity ──
        # Block only if ATR is completely missing — other indicators (trend, RSI) have fallbacks.
        trend = context.get("trend")
        rsi_zone = context.get("rsi_zone")
        indicator_ready = not context or atr not in (None, 0)
        checks.append(RiskCheckResult(
            name="indicator_ready",
            passed=indicator_ready,
            reason="ATR unavailable — indicators not yet calculated" if not indicator_ready else "OK",
        ))

        # ── 13. Trend alignment sanity ──
        trend_alignment_ok = not (
            (direction == Direction.BUY.value and trend == "strong_downtrend")
            or (direction == Direction.SELL.value and trend == "strong_uptrend")
        )
        checks.append(RiskCheckResult(
            name="trend_alignment",
            passed=trend_alignment_ok,
            reason=f"Signal {direction} conflicts with trend {trend}" if not trend_alignment_ok else "OK",
        ))

        # ── 14. RSI extreme sanity ──
        continuation_ok = self._strong_continuation_setup(direction, context)
        rsi_extreme_ok = not (
            ((direction == Direction.BUY.value and rsi_zone == "overbought") and not continuation_ok)
            or ((direction == Direction.SELL.value and rsi_zone == "oversold") and not continuation_ok)
        )
        checks.append(RiskCheckResult(
            name="rsi_sanity",
            passed=rsi_extreme_ok,
            reason=(
                f"Signal {direction} conflicts with RSI zone {rsi_zone}"
                if not rsi_extreme_ok else "OK"
            ),
        ))

        # ── 15. Spread quality filter ──
        spread_pct = context.get("spread_pct")
        spread_ok = spread_pct is None or spread_pct <= settings.MAX_ENTRY_SPREAD_PCT
        checks.append(RiskCheckResult(
            name="spread_quality",
            passed=spread_ok,
            reason=(
                f"Spread {spread_pct:.4f}% above limit {settings.MAX_ENTRY_SPREAD_PCT:.4f}%"
                if not spread_ok else "OK"
            ),
        ))

        microstructure_ok, microstructure_reason = self._microstructure_ok(
            direction=direction,
            context=context,
        )
        checks.append(RiskCheckResult(
            name="microstructure_alignment",
            passed=microstructure_ok,
            reason=microstructure_reason,
        ))

        primary_htf_ok, primary_htf_reason = self._primary_htf_alignment_ok(
            direction=direction,
            context=context,
            confidence=confidence_val,
        )
        checks.append(RiskCheckResult(
            name="primary_htf_alignment",
            passed=primary_htf_ok,
            reason=primary_htf_reason,
        ))

        exhausted_ok, exhausted_reason = self._exhausted_trend_entry_ok(
            direction=direction,
            context=context,
            confidence=confidence_val,
        )
        checks.append(RiskCheckResult(
            name="exhausted_trend_entry",
            passed=exhausted_ok,
            reason=exhausted_reason,
        ))

        side_memory_ok, side_memory_reason = self._side_memory_ok(
            direction=direction,
            context=context,
            confidence=confidence_val,
        )
        checks.append(RiskCheckResult(
            name="side_memory_alignment",
            passed=side_memory_ok,
            reason=side_memory_reason,
        ))

        follow_through_ok, follow_through_reason = self._follow_through_quality_ok(
            settings=settings,
            direction=direction,
            context=context,
            confidence=confidence_val,
        )
        checks.append(RiskCheckResult(
            name="follow_through_quality",
            passed=follow_through_ok,
            reason=follow_through_reason,
        ))

        # ── 16. Higher timeframe alignment ──
        # Block only when ALL higher timeframes show a conflicting strong trend.
        # One HTF disagreeing is acceptable — crypto often has multi-timeframe divergence.
        higher_timeframes = context.get("higher_timeframes") or {}
        htf_alignment_ok = True
        conflicting_timeframes: list[str] = []
        if direction in {Direction.BUY.value, Direction.SELL.value} and higher_timeframes:
            total_htf = len(higher_timeframes)
            for timeframe, data in higher_timeframes.items():
                htf_trend = (data or {}).get("trend")
                if direction == Direction.BUY.value and htf_trend == "strong_downtrend":
                    conflicting_timeframes.append(timeframe)
                if direction == Direction.SELL.value and htf_trend == "strong_uptrend":
                    conflicting_timeframes.append(timeframe)
            # Require ALL timeframes to be conflicting before blocking
            if len(conflicting_timeframes) >= total_htf:
                htf_alignment_ok = False
        checks.append(RiskCheckResult(
            name="htf_alignment",
            passed=htf_alignment_ok,
            reason=(
                f"Signal {direction} conflicts with ALL higher timeframe trends ({', '.join(conflicting_timeframes)})"
                if not htf_alignment_ok else "OK"
            ),
        ))

        # ── 17. Volatility quality filter ──
        atr_pct = context.get("atr_pct")
        atr_ok = atr_pct is None or atr_pct <= settings.MAX_ENTRY_ATR_PCT
        checks.append(RiskCheckResult(
            name="volatility_quality",
            passed=atr_ok,
            reason=(
                f"ATR {atr_pct:.4f}% above limit {settings.MAX_ENTRY_ATR_PCT:.4f}%"
                if not atr_ok else "OK"
            ),
        ))
        trend_strength_ok, trend_strength_reason = self._trend_strength_ok(
            settings=settings,
            direction=direction,
            context=context,
        )
        checks.append(RiskCheckResult(
            name="trend_strength",
            passed=trend_strength_ok,
            reason=trend_strength_reason,
        ))
        entry_candle_ok, entry_candle_reason = self._entry_candle_quality_ok(
            settings=settings,
            direction=direction,
            context=context,
        )
        checks.append(RiskCheckResult(
            name="entry_candle_quality",
            passed=entry_candle_ok,
            reason=entry_candle_reason,
        ))

        quality_score, quality_components = self._compute_quality_score(
            settings=settings,
            confidence=confidence_val,
            direction=direction,
            context=context,
        )
        setup_score_threshold = self._setup_score_threshold(
            settings=settings,
            mode=bot_state.mode,
            open_positions_count=open_positions_count,
            max_open_positions=max_open,
        )
        if direction == Direction.SELL.value:
            setup_score_threshold = min(
                1.0,
                setup_score_threshold + float(
                    settings.LIVE_SHORT_SETUP_SCORE_PREMIUM
                    if bot_state.mode == TradingMode.LIVE.value
                    else settings.SHORT_SETUP_SCORE_PREMIUM
                ),
            )
        setup_score_ok = direction == Direction.HOLD.value or quality_score >= setup_score_threshold
        checks.append(RiskCheckResult(
            name="setup_score",
            passed=setup_score_ok,
            reason=(
                f"Setup score {quality_score:.2f} below threshold {setup_score_threshold:.2f}"
                if not setup_score_ok else "OK"
            ),
        ))
        selectivity_threshold = self._portfolio_selectivity_threshold(
            base_min_confidence=min_confidence,
            open_positions_count=open_positions_count,
            max_open_positions=max_open,
        )
        selectivity_ok = direction == Direction.HOLD.value or confidence_val >= selectivity_threshold
        checks.append(RiskCheckResult(
            name="portfolio_selectivity",
            passed=selectivity_ok,
            reason=(
                f"Portfolio selectivity raised threshold to {selectivity_threshold:.2f}; signal confidence is {confidence_val:.2f}"
                if not selectivity_ok else "OK"
            ),
        ))
        late_entry_ok, late_entry_reason = self._late_entry_ok(
            settings=settings,
            direction=direction,
            context=context,
            atr=atr,
            current_price=current_price,
        )
        checks.append(RiskCheckResult(
            name="late_entry_filter",
            passed=late_entry_ok,
            reason=late_entry_reason,
        ))
        trade_profile, trade_profile_reason = self._trade_profile(
            settings=settings,
            direction=direction,
            quality_score=quality_score,
            context=context,
        )
        sizing_score = quality_score
        if trade_profile == "trend_runner":
            sizing_score = min(1.0, quality_score + float(settings.TREND_RUNNER_SIZE_BOOST))
        leverage = self._select_leverage(settings, sizing_score)
        capital_pct = self._select_capital_pct(settings, sizing_score, limits)
        checks.append(RiskCheckResult(
            name="dynamic_leverage",
            passed=True,
            reason=f"Dynamic leverage selected: {leverage:.2f}x (sizing score {sizing_score:.2f})",
        ))
        checks.append(RiskCheckResult(
            name="capital_allocation",
            passed=True,
            reason=f"Capital allocation selected: {capital_pct * 100:.2f}% of balance",
        ))
        checks.append(RiskCheckResult(
            name="trade_profile",
            passed=True,
            reason=trade_profile_reason,
        ))

        # ── Build audit dict ──
        checks_dict = {c.name: {"passed": c.passed, "reason": c.reason} for c in checks}
        checks_dict["setup_score"]["value"] = round(quality_score, 4)
        checks_dict["setup_score"]["threshold"] = round(setup_score_threshold, 4)
        checks_dict["setup_score"]["components"] = [
            {"label": label, "value": value} for label, value in quality_components
        ]
        checks_dict["dynamic_leverage"]["value"] = round(leverage, 2)
        checks_dict["capital_allocation"]["value"] = round(capital_pct, 6)
        checks_dict["trade_profile"]["value"] = trade_profile
        checks_dict["trade_profile"]["sizing_score"] = round(sizing_score, 4)

        # ── Find first failure ──
        first_failure = next((c for c in checks if not c.passed), None)

        if first_failure:
            logger.info(
                "risk_check_failed",
                symbol=symbol,
                check=first_failure.name,
                reason=first_failure.reason,
            )
            return RiskEvaluation(
                approved=False,
                reject_reason=first_failure.reason,
                checks=checks_dict,
                cooldown_minutes=limits["cooldown_minutes"],
            )

        # ── All checks passed: compute trade parameters ──
        price = current_price or 0.0
        safe_atr = atr if (atr and atr > 0) else price * 0.002  # Fallback: 0.2% of price

        stop_distance, stop_meta = self._compute_stop_distance(
            settings=settings,
            direction=direction,
            price=price,
            atr=safe_atr,
            context=context,
        )
        base_reward_to_risk = (
            float(settings.ATR_TP_MULTIPLIER) / float(settings.ATR_STOP_MULTIPLIER)
            if float(settings.ATR_STOP_MULTIPLIER) > 0 else 2.0
        )
        reward_to_risk = (
            max(base_reward_to_risk, float(settings.TREND_RUNNER_REWARD_TO_RISK))
            if trade_profile == "trend_runner"
            else base_reward_to_risk
        )

        if direction == Direction.BUY.value:
            stop_loss = price - stop_distance
            take_profit = price + stop_distance * reward_to_risk
            side = "BUY"
        else:  # SELL
            stop_loss = price + stop_distance
            take_profit = price - stop_distance * reward_to_risk
            side = "SELL"

        stop_loss, take_profit, trade_plan_meta = self._resolve_llm_trade_plan(
            signal=signal,
            direction=direction,
            price=price,
            atr=safe_atr,
            settings=settings,
            context=context,
            trade_profile=trade_profile,
            default_stop_loss=stop_loss,
            default_take_profit=take_profit,
        )

        # Position sizing is constrained by both margin allocation and risk to stop-loss.
        available_margin_usd = max(balance_usdt - settings.MIN_BALANCE_USDT, 0.0)
        target_margin_usd = balance_usdt * capital_pct
        margin_cap_usd = min(target_margin_usd, available_margin_usd)
        max_notional_by_margin = margin_cap_usd * leverage

        stop_distance = abs(price - stop_loss)
        stop_distance_pct = (stop_distance / price) if price > 0 else 0.0
        risk_multiplier = 0.5 + 0.5 * quality_score
        risk_budget_usd = balance_usdt * limits["max_risk_per_trade_pct"] * risk_multiplier
        max_notional_by_risk = (
            risk_budget_usd / stop_distance_pct
            if stop_distance_pct > 0 else 0.0
        )

        position_size_usd = min(max_notional_by_margin, max_notional_by_risk)
        margin_used_usd = position_size_usd / leverage if leverage > 0 else 0.0
        position_size_base = position_size_usd / price if price > 0 else 0.0

        checks_dict["risk_budget"] = {
            "passed": position_size_usd > 0,
            "reason": (
                f"Risk budget selected: ${risk_budget_usd:.2f} with stop distance {stop_distance_pct * 100:.2f}%"
                if position_size_usd > 0 else "Risk budget produced zero position size"
            ),
            "value": round(risk_budget_usd, 2),
            "stop_distance_pct": round(stop_distance_pct * 100, 4),
            "reward_to_risk": round(reward_to_risk, 4),
            "trade_profile": trade_profile,
            **stop_meta,
        }
        checks_dict["llm_trade_plan"] = trade_plan_meta

        if position_size_usd <= 0 or margin_used_usd <= 0:
            logger.info(
                "risk_check_failed",
                symbol=symbol,
                check="risk_budget",
                reason="Risk budget produced zero position size",
            )
            return RiskEvaluation(
                approved=False,
                reject_reason="Risk budget produced zero position size",
                checks=checks_dict,
            )

        logger.info(
            "risk_approved",
            symbol=symbol,
            direction=direction,
            price=price,
            leverage=round(leverage, 2),
            risk_budget_usd=round(risk_budget_usd, 2),
            stop_loss=round(stop_loss, 4),
            take_profit=round(take_profit, 4),
            position_size_usd=round(position_size_usd, 2),
            margin_used_usd=round(margin_used_usd, 2),
            trade_plan_source=trade_plan_meta.get("source"),
        )

        checks_dict["dynamic_leverage"]["value"] = round(leverage, 2)
        checks_dict["capital_allocation"]["value"] = round(capital_pct, 6)
        checks_dict["capital_allocation"]["margin_used_usd"] = round(margin_used_usd, 2)
        checks_dict["capital_allocation"]["notional_usd"] = round(position_size_usd, 2)
        checks_dict["capital_allocation"]["max_notional_by_margin_usd"] = round(max_notional_by_margin, 2)
        checks_dict["capital_allocation"]["max_notional_by_risk_usd"] = round(max_notional_by_risk, 2)

        return RiskEvaluation(
            approved=True,
            reject_reason=None,
            checks=checks_dict,
            cooldown_minutes=limits["cooldown_minutes"],
            side=side,
            entry_price=price,
            stop_loss=round(stop_loss, 4),
            take_profit=round(take_profit, 4),
            position_size_usd=round(position_size_usd, 2),
            position_size_base=round(position_size_base, 8),
            leverage=round(leverage, 2),
            margin_used_usd=round(margin_used_usd, 2),
            risk_amount_usd=round(risk_budget_usd, 2),
        )

    def _compute_quality_score(
        self,
        settings: Settings,
        confidence: float,
        direction: str,
        context: dict,
    ) -> tuple[float, list[tuple[str, float]]]:
        score = 0.0
        components: list[tuple[str, float]] = []
        weight_confidence = float(settings.SETUP_SCORE_WEIGHT_CONFIDENCE)
        weight_trend = float(settings.SETUP_SCORE_WEIGHT_TREND_ALIGNMENT)
        weight_regime = float(settings.SETUP_SCORE_WEIGHT_MARKET_REGIME)
        weight_atr = float(settings.SETUP_SCORE_WEIGHT_ATR_QUALITY)
        weight_spread = float(settings.SETUP_SCORE_WEIGHT_SPREAD_QUALITY)
        weight_volume = float(settings.SETUP_SCORE_WEIGHT_VOLUME_CONFIRMATION)
        weight_htf = float(settings.SETUP_SCORE_WEIGHT_HTF_ALIGNMENT)
        weight_trend_strength = float(settings.SETUP_SCORE_WEIGHT_TREND_STRENGTH)
        weight_candle_quality = float(settings.SETUP_SCORE_WEIGHT_CANDLE_QUALITY)
        weight_oi = float(settings.SETUP_SCORE_WEIGHT_OPEN_INTEREST)
        weight_crowd = float(settings.SETUP_SCORE_WEIGHT_CROWD_POSITIONING)
        weight_premium = float(settings.SETUP_SCORE_WEIGHT_PREMIUM_ALIGNMENT)
        weight_memory_penalty = float(settings.SETUP_SCORE_WEIGHT_RECENT_MEMORY_PENALTY)
        micro_weight = min(weight_volume, weight_spread) * 0.8

        # Confidence is the main driver.
        if confidence > 0:
            confidence_component = min(max((confidence - 0.60) / 0.40, 0.0), 1.0) * weight_confidence
            score += confidence_component
            self._add_quality_component(components, "confidence", confidence_component)

        trend = context.get("trend")
        if direction == Direction.BUY.value and trend == "strong_uptrend":
            score += weight_trend
            self._add_quality_component(components, "trend_alignment", weight_trend)
        elif direction == Direction.SELL.value and trend == "strong_downtrend":
            score += weight_trend
            self._add_quality_component(components, "trend_alignment", weight_trend)

        if context.get("market_regime") == "trend":
            score += weight_regime
            self._add_quality_component(components, "market_regime", weight_regime)

        atr_pct = context.get("atr_pct")
        if atr_pct is not None:
            if atr_pct <= 3.0:
                score += weight_atr
                self._add_quality_component(components, "atr_quality", weight_atr)
            elif atr_pct <= 6.0:
                atr_component = weight_atr * 0.5
                score += atr_component
                self._add_quality_component(components, "atr_quality", atr_component)

        spread_pct = context.get("spread_pct")
        if spread_pct is not None:
            if spread_pct <= 0.05:
                score += weight_spread
                self._add_quality_component(components, "spread_quality", weight_spread)
            elif spread_pct <= 0.10:
                spread_component = weight_spread * 0.5
                score += spread_component
                self._add_quality_component(components, "spread_quality", spread_component)

        volume_vs_avg_pct = context.get("volume_vs_avg_pct")
        if volume_vs_avg_pct is not None:
            if volume_vs_avg_pct >= 25:
                score += weight_volume
                self._add_quality_component(components, "volume_confirmation", weight_volume)
            elif volume_vs_avg_pct >= 0:
                volume_component = weight_volume * 0.4
                score += volume_component
                self._add_quality_component(components, "volume_confirmation", volume_component)

        higher_timeframes = context.get("higher_timeframes") or {}
        aligned_count = 0
        total_count = 0
        for data in higher_timeframes.values():
            total_count += 1
            htf_trend = (data or {}).get("trend")
            if direction == Direction.BUY.value and htf_trend == "strong_uptrend":
                aligned_count += 1
            elif direction == Direction.SELL.value and htf_trend == "strong_downtrend":
                aligned_count += 1
            # "ranging" is neutral — no bonus for either direction
        if total_count:
            htf_component = (aligned_count / total_count) * weight_htf
            score += htf_component
            self._add_quality_component(components, "htf_alignment", htf_component)

        adx = self._safe_float(context.get("adx"))
        ema_stack_spread_pct = self._safe_float(context.get("ema_stack_spread_pct"))
        if adx is not None:
            if adx >= float(settings.STRONG_ADX):
                score += weight_trend_strength
                self._add_quality_component(components, "trend_strength", weight_trend_strength)
            elif adx >= float(settings.MIN_ADX):
                trend_strength_component = weight_trend_strength * 0.6
                score += trend_strength_component
                self._add_quality_component(components, "trend_strength", trend_strength_component)
            elif ema_stack_spread_pct is not None and ema_stack_spread_pct < float(settings.MIN_EMA_STACK_SPREAD_PCT):
                trend_strength_component = -weight_trend_strength * 0.8
                score += trend_strength_component
                self._add_quality_component(components, "trend_strength", trend_strength_component)

        body_ratio = self._safe_float(context.get("body_to_range_ratio"))
        close_location = self._safe_float(context.get("close_location"))
        upper_wick_ratio = self._safe_float(context.get("upper_wick_ratio"))
        lower_wick_ratio = self._safe_float(context.get("lower_wick_ratio"))
        candle_quality_component = 0.0
        if direction == Direction.BUY.value:
            if body_ratio is not None:
                candle_quality_component += weight_candle_quality * min(max((body_ratio - 0.3) / 0.5, 0.0), 1.0)
            if close_location is not None:
                candle_quality_component += weight_candle_quality * 0.6 * min(max((close_location - 0.5) / 0.5, 0.0), 1.0)
            if upper_wick_ratio is not None and upper_wick_ratio > float(settings.MAX_OPPOSITE_WICK_RATIO):
                candle_quality_component -= weight_candle_quality * 0.5
        elif direction == Direction.SELL.value:
            if body_ratio is not None:
                candle_quality_component += weight_candle_quality * min(max((body_ratio - 0.3) / 0.5, 0.0), 1.0)
            if close_location is not None:
                candle_quality_component += weight_candle_quality * 0.6 * min(max((0.5 - close_location) / 0.5, 0.0), 1.0)
            if lower_wick_ratio is not None and lower_wick_ratio > float(settings.MAX_OPPOSITE_WICK_RATIO):
                candle_quality_component -= weight_candle_quality * 0.5
        if abs(candle_quality_component) > 1e-9:
            score += candle_quality_component
            self._add_quality_component(components, "candle_quality", candle_quality_component)

        vwap_quality, vwap_label = self._vwap_execution_quality(direction=direction, context=context)
        if abs(vwap_quality) > 1e-9:
            vwap_component = weight_spread * vwap_quality
            score += vwap_component
            self._add_quality_component(components, f"vwap_execution:{vwap_label}", vwap_component)

        derivatives = context.get("derivatives") or {}
        orderbook_imbalance = self._safe_float(derivatives.get("orderbook_imbalance_top5"))
        taker_flow_imbalance = self._safe_float(derivatives.get("taker_flow_imbalance"))
        if orderbook_imbalance is not None and taker_flow_imbalance is not None:
            micro_component = 0.0
            if direction == Direction.BUY.value:
                micro_component += micro_weight * max(min(orderbook_imbalance, 1.0), -1.0)
                micro_component += micro_weight * max(min(taker_flow_imbalance, 1.0), -1.0)
            elif direction == Direction.SELL.value:
                micro_component -= micro_weight * max(min(orderbook_imbalance, 1.0), -1.0)
                micro_component -= micro_weight * max(min(taker_flow_imbalance, 1.0), -1.0)
            micro_component = max(min(micro_component, micro_weight), -micro_weight)
            score += micro_component
            self._add_quality_component(components, "microstructure", micro_component)

        oi_change_5m_pct = derivatives.get("oi_change_5m_pct")
        try:
            oi_change_5m_pct = float(oi_change_5m_pct) if oi_change_5m_pct is not None else None
        except (TypeError, ValueError):
            oi_change_5m_pct = None
        if oi_change_5m_pct is not None:
            if oi_change_5m_pct >= 0.5:
                score += weight_oi
                self._add_quality_component(components, "open_interest", weight_oi)
            elif oi_change_5m_pct <= -0.5:
                oi_component = -weight_oi * 0.8
                score += oi_component
                self._add_quality_component(components, "open_interest", oi_component)

        crowd_buy_ratio = derivatives.get("crowd_buy_ratio")
        try:
            crowd_buy_ratio = float(crowd_buy_ratio) if crowd_buy_ratio is not None else None
        except (TypeError, ValueError):
            crowd_buy_ratio = None
        if crowd_buy_ratio is not None:
            if direction == Direction.BUY.value and crowd_buy_ratio >= 0.72:
                score -= weight_crowd
                self._add_quality_component(components, "crowd_positioning", -weight_crowd)
            elif direction == Direction.SELL.value and crowd_buy_ratio <= 0.28:
                score -= weight_crowd
                self._add_quality_component(components, "crowd_positioning", -weight_crowd)
            else:
                crowd_component = weight_crowd * 0.4
                score += crowd_component
                self._add_quality_component(components, "crowd_positioning", crowd_component)

        premium_vs_mark_pct = derivatives.get("premium_vs_mark_pct")
        try:
            premium_vs_mark_pct = float(premium_vs_mark_pct) if premium_vs_mark_pct is not None else None
        except (TypeError, ValueError):
            premium_vs_mark_pct = None
        if premium_vs_mark_pct is not None:
            if direction == Direction.BUY.value and premium_vs_mark_pct > 0:
                score += weight_premium
                self._add_quality_component(components, "premium_alignment", weight_premium)
            elif direction == Direction.SELL.value and premium_vs_mark_pct < 0:
                score += weight_premium
                self._add_quality_component(components, "premium_alignment", weight_premium)
            else:
                score -= weight_premium
                self._add_quality_component(components, "premium_alignment", -weight_premium)

        reflection = context.get("reflection") or {}
        recent_losses = int(reflection.get("losses") or 0)
        recent_total = int(reflection.get("total") or 0)
        if recent_total >= 3 and recent_losses >= 2:
            score -= weight_memory_penalty
            self._add_quality_component(components, "recent_trade_memory", -weight_memory_penalty)
        recent_loss_streak = int(reflection.get("recent_loss_streak") or 0)
        if recent_loss_streak >= 2:
            side_penalty = min(weight_memory_penalty, weight_memory_penalty * 0.5 * recent_loss_streak)
            score -= side_penalty
            self._add_quality_component(components, "recent_trade_memory", -side_penalty)
        if direction == Direction.BUY.value:
            side_losses = int(reflection.get("buy_losses") or 0)
            side_wins = int(reflection.get("buy_wins") or 0)
        else:
            side_losses = int(reflection.get("sell_losses") or 0)
            side_wins = int(reflection.get("sell_wins") or 0)
        if side_losses >= 2 and side_wins == 0:
            side_history_penalty = min(weight_memory_penalty, weight_memory_penalty * 0.75)
            score -= side_history_penalty
            self._add_quality_component(components, "recent_trade_memory", -side_history_penalty)

        feedback_counts = reflection.get("feedback_counts") or {}
        try:
            noise_stop_count = int(feedback_counts.get("noise_stop") or 0)
        except (TypeError, ValueError):
            noise_stop_count = 0
        try:
            wrong_direction_count = int(feedback_counts.get("wrong_direction") or 0)
        except (TypeError, ValueError):
            wrong_direction_count = 0

        if noise_stop_count >= 2:
            noise_penalty = min(weight_memory_penalty * 1.1, weight_memory_penalty + 0.03)
            score -= noise_penalty
            self._add_quality_component(components, "feedback_noise_stop", -noise_penalty)
        if wrong_direction_count >= 2:
            direction_penalty = min(weight_memory_penalty * 1.2, weight_memory_penalty + 0.04)
            score -= direction_penalty
            self._add_quality_component(components, "feedback_wrong_direction", -direction_penalty)

        return round(min(max(score, 0.0), 1.0), 4), components

    def _select_leverage(self, settings: Settings, quality_score: float) -> float:
        if not settings.AUTO_LEVERAGE_ENABLED:
            return float(max(1, round(float(settings.TRADING_LEVERAGE))))

        min_leverage = max(1.0, float(settings.MIN_DYNAMIC_LEVERAGE))
        max_leverage = max(min_leverage, float(settings.MAX_DYNAMIC_LEVERAGE))
        leverage = min_leverage + (max_leverage - min_leverage) * quality_score
        return float(int(math.floor(leverage + 0.5)))

    def _select_capital_pct(self, settings: Settings, quality_score: float, limits: dict | None = None) -> float:
        min_pct = float(settings.MIN_POSITION_SIZE_PCT)
        effective_max = (limits or {}).get("max_position_size_pct", settings.MAX_POSITION_SIZE_PCT)
        max_pct = max(min_pct, float(effective_max))
        capital_pct = min_pct + (max_pct - min_pct) * quality_score
        return round(capital_pct, 6)
