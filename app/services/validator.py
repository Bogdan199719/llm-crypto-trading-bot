"""
Validates the LLM response against expected schema.
Any validation failure results in an automatic HOLD decision — never a crash.
"""
from app.config import Settings
from app.utils.enums import Direction
from app.utils.logging_config import get_logger

logger = get_logger(__name__)

VALID_DIRECTIONS = {d.value for d in Direction}
VALID_ENTRY_TYPES = {"MARKET", "LIMIT"}
VALID_TIME_IN_FORCE = {"GTC", "IOC", "POST_ONLY"}


class Validator:
    @staticmethod
    def _safe_float(value):
        try:
            if value is None or value == "":
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _safe_int(value):
        try:
            if value is None or value == "":
                return None
            return int(value)
        except (TypeError, ValueError):
            return None

    def _normalize_trade_plan(self, parsed: dict) -> dict | None:
        plan = parsed.get("trade_plan")
        if plan is None:
            legacy_fields = {
                key: parsed.get(key)
                for key in ("entry_type", "entry_price", "stop_loss", "take_profit", "time_in_force", "cancel_if_not_filled_minutes")
                if parsed.get(key) is not None
            }
            plan = legacy_fields or None
        if not isinstance(plan, dict):
            return None

        entry_type = str(plan.get("entry_type") or "MARKET").upper()
        if entry_type not in VALID_ENTRY_TYPES:
            entry_type = "MARKET"

        time_in_force = str(plan.get("time_in_force") or "GTC").upper()
        if time_in_force not in VALID_TIME_IN_FORCE:
            time_in_force = "GTC"

        normalized = {
            "entry_type": entry_type,
            "entry_price": self._safe_float(plan.get("entry_price")),
            "stop_loss": self._safe_float(plan.get("stop_loss")),
            "take_profit": self._safe_float(plan.get("take_profit")),
            "time_in_force": time_in_force,
            "cancel_if_not_filled_minutes": self._safe_int(plan.get("cancel_if_not_filled_minutes")),
        }
        if not any(value is not None for key, value in normalized.items() if key not in {"entry_type", "time_in_force"}):
            return None
        return normalized

    def validate(
        self, llm_result: dict, settings: Settings
    ) -> tuple[bool, str | None, dict]:
        """
        Validate the parsed LLM response.

        Returns:
            (is_valid: bool, error_message: str | None, normalized_parsed: dict)

        On failure, normalized_parsed always contains direction=HOLD.
        """
        parsed = llm_result.get("parsed", {})

        if not isinstance(parsed, dict):
            return False, "Response is not a dict", self._hold_response("non-dict response")

        # 1. Validate direction
        direction = parsed.get("direction")
        if direction not in VALID_DIRECTIONS:
            msg = f"Invalid direction: {direction!r}"
            logger.warning("llm_validation_failed", reason=msg)
            return False, msg, self._hold_response(msg)

        # 2. Validate confidence
        confidence = parsed.get("confidence")
        if not isinstance(confidence, (int, float)):
            msg = f"Confidence is not numeric: {confidence!r}"
            logger.warning("llm_validation_failed", reason=msg)
            return False, msg, self._hold_response(msg)

        confidence = float(confidence)
        if not (0.0 <= confidence <= 1.0):
            msg = f"Confidence out of range: {confidence}"
            logger.warning("llm_validation_failed", reason=msg)
            return False, msg, self._hold_response(msg)

        # 3. Validate reasoning
        reasoning = parsed.get("reasoning", "")
        if not reasoning or not isinstance(reasoning, str):
            msg = "Missing or invalid reasoning"
            logger.warning("llm_validation_failed", reason=msg)
            return False, msg, self._hold_response(msg)

        # 4. Confidence threshold check (low confidence → HOLD automatically)
        if confidence < settings.MIN_CONFIDENCE and direction != Direction.HOLD.value:
            msg = f"Confidence {confidence:.2f} below threshold {settings.MIN_CONFIDENCE}"
            logger.info("llm_confidence_below_threshold", confidence=confidence, threshold=settings.MIN_CONFIDENCE)
            # This is not a validation error — just a threshold downgrade
            normalized = {
                "direction": Direction.HOLD.value,
                "confidence": confidence,
                "reasoning": f"[Авто-ожидание: {msg}] {reasoning}",
                "key_factors": parsed.get("key_factors", []),
                "trade_plan": self._normalize_trade_plan(parsed),
            }
            return True, None, normalized  # Valid response, but downgraded to HOLD

        normalized = {
            "direction": direction,
            "confidence": confidence,
            "reasoning": reasoning[:500],  # Truncate to DB column limit
            "key_factors": parsed.get("key_factors", []),
            "trade_plan": self._normalize_trade_plan(parsed),
        }

        logger.debug(
            "llm_response_valid",
            direction=direction,
            confidence=confidence,
        )
        return True, None, normalized

    def _hold_response(self, reason: str) -> dict:
        return {
            "direction": Direction.HOLD.value,
            "confidence": 0.0,
            "reasoning": f"Авто-ожидание из-за ошибки валидации: {reason}",
            "key_factors": [],
            "trade_plan": None,
        }
