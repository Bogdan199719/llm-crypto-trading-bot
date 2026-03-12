"""
LLM-assisted review of already open positions.
This service never opens or adds to risk. It can only suggest:
- HOLD
- MOVE_STOP
- REDUCE
- CLOSE
"""
from __future__ import annotations

from app.services.deepseek_service import DeepSeekService
from app.utils.logging_config import get_logger

logger = get_logger(__name__)

POSITION_REVIEW_PROMPT = """You are a strict open-position risk manager for a crypto trading system.
Respond with valid JSON only:
{
  "action": "HOLD" | "MOVE_STOP" | "REDUCE" | "CLOSE",
  "management_style": "AGGRESSIVE" | "BALANCED" | "CONSERVATIVE",
  "confidence": <0.0-1.0>,
  "reasoning": "<short Russian text>",
  "suggested_stop_loss": <number or null>,
  "reduce_fraction": <0.1-0.5 or null>
}

Rules:
- You are reviewing an already OPEN position. You cannot open, add, or average down.
- First decide the management style:
  - AGGRESSIVE: strong trend remains healthy, HTF still aligned, position should be given room.
  - BALANCED: trend still valid but not exceptional, protect profits without overreacting.
  - CONSERVATIVE: market is noisy, momentum is degrading, conflict is rising, or profits should be protected tightly.
- Prefer HOLD unless there is a clear reason to reduce risk.
- Use CLOSE only when the trade thesis is clearly broken, higher-timeframe conflict has appeared, momentum reversed, or the position is decaying after enough holding time.
- Use MOVE_STOP only when the trade is in profit or risk should clearly be tightened.
- Use REDUCE when the trade is profitable enough to de-risk partially, but the thesis is not broken enough for a full close.
- Never suggest a stop beyond current market price in the wrong direction.
- Strong trend trades should be given room; do not over-tighten the stop just because short-term noise increased.
- A losing trade should not be “rescued” by wider stops or averaging.
"""


class PositionReviewService:
    def __init__(self, deepseek: DeepSeekService):
        self._deepseek = deepseek

    @staticmethod
    def _safe_float(value: object) -> float | None:
        try:
            if value is None:
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    def _normalize(self, parsed: dict | None) -> dict:
        parsed = parsed or {}
        action = str(parsed.get("action") or "HOLD").upper()
        if action not in {"HOLD", "MOVE_STOP", "REDUCE", "CLOSE"}:
            action = "HOLD"
        management_style = str(parsed.get("management_style") or "BALANCED").upper()
        if management_style not in {"AGGRESSIVE", "BALANCED", "CONSERVATIVE"}:
            management_style = "BALANCED"
        confidence = self._safe_float(parsed.get("confidence"))
        confidence = min(max(confidence or 0.0, 0.0), 1.0)
        reasoning = str(parsed.get("reasoning") or "Позиция остаётся без изменений.")[:300]
        suggested_stop_loss = self._safe_float(parsed.get("suggested_stop_loss"))
        reduce_fraction = self._safe_float(parsed.get("reduce_fraction"))
        if reduce_fraction is not None:
            reduce_fraction = min(max(reduce_fraction, 0.1), 0.5)
        return {
            "action": action,
            "management_style": management_style,
            "confidence": round(confidence, 2),
            "reasoning": reasoning,
            "suggested_stop_loss": suggested_stop_loss,
            "reduce_fraction": reduce_fraction,
        }

    async def review(self, payload: dict) -> dict:
        raw = await self._deepseek._run_prompt(
            POSITION_REVIEW_PROMPT,
            payload,
            stage="position_review",
        )
        parsed = self._normalize(raw.get("parsed"))
        logger.info(
            "position_review_completed",
            symbol=((payload.get("position") or {}).get("symbol")),
            action=parsed.get("action"),
            confidence=parsed.get("confidence"),
        )
        return {
            "parsed": parsed,
            "raw": raw.get("raw"),
            "prompt_tokens": raw.get("prompt_tokens", 0),
            "completion_tokens": raw.get("completion_tokens", 0),
            "latency_ms": raw.get("latency_ms", 0),
        }
