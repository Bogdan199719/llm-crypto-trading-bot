"""
Multi-agent LLM orchestration.
This keeps the current trading bot structure but separates market interpretation into roles.
"""
from __future__ import annotations

from app.services.deepseek_service import DeepSeekService
from app.utils.enums import Direction
from app.utils.logging_config import get_logger

logger = get_logger(__name__)

HARD_BLOCK_FLAGS = {
    "late_entry",
    "parabolic_extension",
    "htf_conflict",
    "direct_htf_conflict",
    "severe_liquidity_risk",
    "insufficient_liquidity",
    "execution_risk",
    "event_risk",
    "macro_event_risk",
    "broken_momentum",
    "reversal_against_entry",
}

REGIME_PROMPT = """You are a crypto market regime analyst.
Respond with valid JSON only:
{
  "regime": "trend_up" | "trend_down" | "range" | "high_volatility" | "unclear",
  "bias": "bullish" | "bearish" | "neutral",
  "confidence": <0.0-1.0>,
  "reasoning": "<short Russian text>"
}
Focus on higher timeframes, derivatives context, volatility regime, crowd positioning, and macro/news event risk."""

ENTRY_PROMPT = """You are an entry timing trader.
Respond with valid JSON only:
{
  "direction": "BUY" | "SELL" | "HOLD",
  "confidence": <0.0-1.0>,
  "reasoning": "<short Russian text>",
  "key_factors": ["<factor>", "<factor>", "<factor>"]
}
Focus on local trigger quality, timing, momentum, session VWAP interaction, Bollinger squeeze/expansion, derivatives confirmation, orderbook/trade-flow pressure, news conflict, and execution quality.
Use HOLD when the setup is genuinely mixed or structurally weak, not merely because one confirmation is missing.
BUY requires a 5m setup aligned with the 15m trend plus at least 2 confirming signals from: ADX trend strength, RSI not overbought (<72), MACD positive or crossing up, volume confirming, StochRSI K above D, bullish interaction with session VWAP, Bollinger squeeze expansion, and a candle closing in the upper part of its range without a very large upper wick.
SELL requires a 5m setup aligned with the 15m trend plus at least 2 confirming signals from: ADX trend strength, RSI not oversold (>28), MACD negative or crossing down, volume confirming, StochRSI K below D, bearish interaction with session VWAP, Bollinger squeeze expansion, and a candle closing in the lower part of its range without a very large lower wick.
Avoid entries in chop/compression: weak ADX, tightly compressed EMA stack, long opposite wick, or low body-to-range candle.
If trend is unclear or 4+ important signals conflict, use HOLD. Do NOT force a trade against clear structural conflict.
BUY and SELL are equally valid — do not bias toward BUY. If the local trend is down, consider SELL.
Two setups are especially valid: trend pullback/reclaim around session VWAP and breakout from squeeze with volume plus derivatives support.
confidence >= 0.70: clear confluence across 4+ aligned indicators
confidence 0.60-0.69: acceptable trend-following setup with at least 2 aligned confirmations
confidence < 0.60: weak setup — use HOLD instead"""

CRITIC_PROMPT = """You are a strict trade critic.
Respond with valid JSON only:
{
  "allow_trade": true | false,
  "risk_flags": ["<flag>", "<flag>"],
  "reasoning": "<short Russian text>",
  "confidence_penalty": <0.0-0.3>
}
Use allow_trade=false only for genuinely dangerous setups: clear higher-timeframe conflict, late/parabolic entry, weak-trend noisy candle, severe liquidity or execution problem, event-risk spike, or broken momentum.
Do not reject an otherwise acceptable trend-following setup just because crowding is moderate, confluence is imperfect, premium is slightly negative, or derivatives confirmation is weak.
For moderate concerns, keep allow_trade=true and use risk_flags plus confidence_penalty instead."""

CORE_PROMPT = """You are the final decision core of a crypto trading system.
Respond with valid JSON only:
{
  "direction": "BUY" | "SELL" | "HOLD",
  "confidence": <0.0-1.0>,
  "reasoning": "<short Russian text, max 300 chars>",
  "key_factors": ["<factor>", "<factor>", "<factor>"],
  "trade_plan": {
    "entry_type": "MARKET" | "LIMIT",
    "entry_price": <number or null>,
    "stop_loss": <number or null>,
    "take_profit": <number or null>,
    "time_in_force": "GTC" | "IOC" | "POST_ONLY",
    "cancel_if_not_filled_minutes": <integer or null>
  }
}
You receive regime analysis, entry timing, critic output, market snapshot, and reflection memory.
Prefer decisive but disciplined trades.
If critic blocks the setup, choose HOLD.
If entry already found an aligned actionable setup and critic did not hard-block it, preserve that directional thesis instead of collapsing to HOLD."""


class MultiAgentDecisionService:
    def __init__(self, deepseek: DeepSeekService):
        self._deepseek = deepseek

    async def _fallback_single_agent(self, snapshot: dict, failed_stage: str, error: Exception) -> dict:
        logger.warning(
            "multi_agent_stage_failed",
            symbol=(snapshot.get("meta") or {}).get("symbol"),
            stage=failed_stage,
            error=str(error),
        )
        single_agent = await self._deepseek.analyze(snapshot)
        raw = single_agent.get("raw")
        return {
            **single_agent,
            "raw": {
                "mode": "single_agent_fallback",
                "failed_stage": failed_stage,
                "single_agent": raw,
            },
        }

    @staticmethod
    def _normalize_regime(parsed: dict | None) -> dict:
        parsed = parsed or {}
        regime = str(parsed.get("regime") or "unclear")
        if regime not in {"trend_up", "trend_down", "range", "high_volatility", "unclear"}:
            regime = "unclear"
        bias = str(parsed.get("bias") or "neutral")
        if bias not in {"bullish", "bearish", "neutral"}:
            bias = "neutral"
        confidence = parsed.get("confidence")
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = 0.35
        confidence = min(max(confidence, 0.0), 1.0)
        reasoning = str(parsed.get("reasoning") or "Режим рынка не определён достаточно чётко.")[:300]
        return {
            "regime": regime,
            "bias": bias,
            "confidence": round(confidence, 2),
            "reasoning": reasoning,
        }

    @staticmethod
    def _normalize_entry(parsed: dict | None) -> dict:
        parsed = parsed or {}
        direction = str(parsed.get("direction") or Direction.HOLD.value)
        if direction not in {Direction.BUY.value, Direction.SELL.value, Direction.HOLD.value}:
            direction = Direction.HOLD.value
        confidence = parsed.get("confidence")
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = 0.0
        confidence = min(max(confidence, 0.0), 1.0)
        reasoning = str(parsed.get("reasoning") or "Точка входа недостаточно ясна.")[:300]
        key_factors = parsed.get("key_factors") or []
        if not isinstance(key_factors, list):
            key_factors = []
        key_factors = [str(item)[:120] for item in key_factors[:4]]
        return {
            "direction": direction,
            "confidence": round(confidence, 2),
            "reasoning": reasoning,
            "key_factors": key_factors,
            "trade_plan": parsed.get("trade_plan") if isinstance(parsed.get("trade_plan"), dict) else None,
        }

    @staticmethod
    def _normalize_critic(parsed: dict | None) -> dict:
        parsed = parsed or {}
        allow_trade = parsed.get("allow_trade")
        if not isinstance(allow_trade, bool):
            allow_trade = None
        risk_flags = parsed.get("risk_flags") or []
        if not isinstance(risk_flags, list):
            risk_flags = []
        risk_flags = [str(item)[:120] for item in risk_flags[:4]]
        reasoning = str(parsed.get("reasoning") or "Критик не подтвердил качество входа.")[:300]
        penalty = parsed.get("confidence_penalty")
        try:
            penalty = float(penalty)
        except (TypeError, ValueError):
            penalty = 0.15
        penalty = min(max(penalty, 0.0), 0.3)
        return {
            "allow_trade": allow_trade,
            "risk_flags": risk_flags,
            "reasoning": reasoning,
            "confidence_penalty": round(penalty, 2),
        }

    @staticmethod
    def _critic_blocks_trade(critic: dict) -> bool:
        allow_trade = critic.get("allow_trade")
        risk_flags = {str(flag) for flag in (critic.get("risk_flags") or [])}
        penalty = float(critic.get("confidence_penalty") or 0.0)
        if allow_trade is False:
            if risk_flags & HARD_BLOCK_FLAGS:
                return True
            return penalty >= 0.28 and len(risk_flags) >= 3
        if allow_trade is True:
            return False
        return penalty >= 0.2 and len(risk_flags) >= 2

    @staticmethod
    def _normalize_core(parsed: dict | None) -> dict:
        parsed = parsed or {}
        direction = str(parsed.get("direction") or Direction.HOLD.value)
        if direction not in {Direction.BUY.value, Direction.SELL.value, Direction.HOLD.value}:
            direction = Direction.HOLD.value
        confidence = parsed.get("confidence")
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = 0.0
        confidence = min(max(confidence, 0.0), 1.0)
        reasoning = str(parsed.get("reasoning") or "Финальное решение не сформировано.")[:300]
        key_factors = parsed.get("key_factors") or []
        if not isinstance(key_factors, list):
            key_factors = []
        key_factors = [str(item)[:120] for item in key_factors[:4]]
        return {
            "direction": direction,
            "confidence": round(confidence, 2),
            "reasoning": reasoning,
            "key_factors": key_factors,
            "trade_plan": parsed.get("trade_plan") if isinstance(parsed.get("trade_plan"), dict) else None,
        }

    @staticmethod
    def _regime_entry_fusion(entry: dict) -> dict:
        """Entry agent decision is always respected. Regime cannot override HOLD."""
        return entry

    @staticmethod
    def _bootstrap_entry_from_regime(entry: dict) -> dict:
        """Disabled: regime bias does not bootstrap HOLD into a trade."""
        return entry

    @staticmethod
    def _aligned_with_regime(regime: dict, direction: str) -> bool:
        bias = regime.get("bias")
        if direction == Direction.BUY.value:
            return bias == "bullish"
        if direction == Direction.SELL.value:
            return bias == "bearish"
        return False

    @staticmethod
    def _direct_actionable_entry(regime: dict, entry: dict, critic: dict) -> dict | None:
        """
        If Entry already found a decent setup and Critic did not block it,
        preserve that signal instead of letting Core over-default to HOLD.
        """
        if MultiAgentDecisionService._critic_blocks_trade(critic):
            return None

        direction = entry.get("direction")
        confidence = float(entry.get("confidence") or 0.0)
        if direction not in {Direction.BUY.value, Direction.SELL.value}:
            return None
        regime_confidence = float(regime.get("confidence") or 0.0)
        min_confidence = 0.60 if regime_confidence >= 0.75 else 0.62
        if confidence < min_confidence:
            return None
        if not MultiAgentDecisionService._aligned_with_regime(regime, direction):
            return None

        penalty = float(critic.get("confidence_penalty") or 0.0)
        effective_penalty = min(penalty, 0.02)
        fused_confidence = max(0.62, min(0.9, confidence - effective_penalty))
        return {
            "direction": direction,
            "confidence": round(fused_confidence, 2),
            "reasoning": (
                "Fusion preserve: Entry нашёл качественный вход, Critic не заблокировал сделку, "
                "направление согласовано с рыночным режимом."
            ),
            "key_factors": list((entry.get("key_factors") or [])[:2]) + [
                "Направление согласовано с режимом",
            ],
            "trade_plan": entry.get("trade_plan"),
        }

    async def analyze(self, snapshot: dict) -> dict:
        try:
            regime = await self._deepseek._run_prompt(
                REGIME_PROMPT,
                {
                    "meta": snapshot.get("meta"),
                    "higher_timeframes": snapshot.get("higher_timeframes"),
                    "indicators": snapshot.get("indicators"),
                    "derivatives": snapshot.get("derivatives"),
                    "portfolio": snapshot.get("portfolio"),
                },
                stage="regime",
            )
        except Exception as e:
            return await self._fallback_single_agent(snapshot, "regime", e)
        regime_parsed = self._normalize_regime(regime.get("parsed"))
        try:
            entry = await self._deepseek._run_prompt(
                ENTRY_PROMPT,
                {
                    "meta": snapshot.get("meta"),
                    "price": snapshot.get("price"),
                    "indicators": snapshot.get("indicators"),
                    "recent_candles": snapshot.get("recent_candles"),
                    "derivatives": snapshot.get("derivatives"),
                    "higher_timeframes": snapshot.get("higher_timeframes"),
                },
                stage="entry",
            )
        except Exception as e:
            return await self._fallback_single_agent(snapshot, "entry", e)
        entry_parsed = self._normalize_entry(entry.get("parsed"))
        entry_parsed = self._bootstrap_entry_from_regime(entry_parsed)
        try:
            critic = await self._deepseek._run_prompt(
                CRITIC_PROMPT,
                {
                    "regime": regime_parsed,
                    "entry": entry_parsed,
                    "derivatives": snapshot.get("derivatives"),
                    "reflection": snapshot.get("reflection"),
                    "portfolio": snapshot.get("portfolio"),
                },
                stage="critic",
            )
        except Exception as e:
            return await self._fallback_single_agent(snapshot, "critic", e)
        critic_parsed = self._normalize_critic(critic.get("parsed"))
        critic_blocks = self._critic_blocks_trade(critic_parsed)
        logger.info(
            "multi_agent_fusion_state",
            symbol=(snapshot.get("meta") or {}).get("symbol"),
            regime_bias=regime_parsed.get("bias"),
            regime_confidence=regime_parsed.get("confidence"),
            entry_direction=entry_parsed.get("direction"),
            entry_confidence=entry_parsed.get("confidence"),
            critic_allow_trade=critic_parsed.get("allow_trade"),
            critic_penalty=critic_parsed.get("confidence_penalty"),
            critic_flags=critic_parsed.get("risk_flags"),
            critic_blocks=critic_blocks,
        )
        entry_parsed = self._regime_entry_fusion(entry_parsed)

        if critic_blocks:
            final_parsed = {
                "direction": Direction.HOLD.value,
                "confidence": max(0.0, float(entry_parsed.get("confidence") or 0.0) - float(critic_parsed.get("confidence_penalty") or 0.15)),
                "reasoning": critic_parsed.get("reasoning") or "Критик отклонил сделку.",
                "key_factors": list((critic_parsed.get("risk_flags") or [])[:3]),
            }
            return {
                "parsed": final_parsed,
                "raw": {
                    "regime": regime_parsed,
                    "entry": entry_parsed,
                    "critic": critic_parsed,
                    "core": final_parsed,
                },
                "prompt_tokens": sum(x.get("prompt_tokens", 0) for x in (regime, entry, critic)),
                "completion_tokens": sum(x.get("completion_tokens", 0) for x in (regime, entry, critic)),
                "latency_ms": sum(x.get("latency_ms", 0) for x in (regime, entry, critic)),
            }

        preserved_entry = self._direct_actionable_entry(regime_parsed, entry_parsed, critic_parsed)
        if preserved_entry:
            return {
                "parsed": preserved_entry,
                "raw": {
                    "regime": regime_parsed,
                    "entry": entry_parsed,
                    "critic": critic_parsed,
                    "core": preserved_entry,
                },
                "prompt_tokens": sum(x.get("prompt_tokens", 0) for x in (regime, entry, critic)),
                "completion_tokens": sum(x.get("completion_tokens", 0) for x in (regime, entry, critic)),
                "latency_ms": sum(x.get("latency_ms", 0) for x in (regime, entry, critic)),
            }

        try:
            core = await self._deepseek._run_prompt(
                CORE_PROMPT,
                {
                    "snapshot": snapshot,
                    "regime": regime_parsed,
                    "entry": entry_parsed,
                    "critic": critic_parsed,
                    "reflection": snapshot.get("reflection"),
                },
                stage="final",
            )
        except Exception as e:
            return await self._fallback_single_agent(snapshot, "core", e)
        core_parsed = self._normalize_core(core.get("parsed"))
        return {
            "parsed": core_parsed,
            "raw": {
                "regime": regime_parsed,
                "entry": entry_parsed,
                "critic": critic_parsed,
                "core": core_parsed,
            },
            "prompt_tokens": sum(x.get("prompt_tokens", 0) for x in (regime, entry, critic, core)),
            "completion_tokens": sum(x.get("completion_tokens", 0) for x in (regime, entry, critic, core)),
            "latency_ms": sum(x.get("latency_ms", 0) for x in (regime, entry, critic, core)),
        }
