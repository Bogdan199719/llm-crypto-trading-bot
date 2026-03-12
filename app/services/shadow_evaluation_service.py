from __future__ import annotations

from app.models.shadow_decision import ShadowDecision
from app.models.trade_decision import TradeDecision


class ShadowEvaluationService:
    PROFILES = [
        {"name": "Conservative", "min_confidence": 0.72, "min_setup_score": 0.68},
        {"name": "Baseline", "min_confidence": 0.70, "min_setup_score": 0.64},
        {"name": "Balanced", "min_confidence": 0.68, "min_setup_score": 0.60},
        {"name": "Aggressive", "min_confidence": 0.65, "min_setup_score": 0.56},
    ]

    @classmethod
    def build_rows(
        cls,
        *,
        snapshot_id: int,
        signal_id: int,
        symbol: str,
        mode: str,
        normalized_signal: dict,
        decision: TradeDecision,
    ) -> list[ShadowDecision]:
        confidence = float(normalized_signal.get("confidence") or 0.0)
        direction = str(normalized_signal.get("direction") or "HOLD")
        risk_checks = decision.risk_checks or {}
        setup_score = float((((risk_checks.get("setup_score") or {}).get("value")) or 0.0))
        trade_profile = ((risk_checks.get("trade_profile") or {}).get("value"))

        rows: list[ShadowDecision] = []
        for profile in cls.PROFILES:
            approved = (
                direction in {"BUY", "SELL"}
                and confidence >= float(profile["min_confidence"])
                and setup_score >= float(profile["min_setup_score"])
            )
            if direction == "HOLD":
                reject_reason = "Signal is HOLD"
            elif confidence < float(profile["min_confidence"]):
                reject_reason = (
                    f"Confidence {confidence:.2f} below profile threshold {float(profile['min_confidence']):.2f}"
                )
            elif setup_score < float(profile["min_setup_score"]):
                reject_reason = (
                    f"Setup score {setup_score:.2f} below profile threshold {float(profile['min_setup_score']):.2f}"
                )
            else:
                reject_reason = None

            rows.append(
                ShadowDecision(
                    snapshot_id=snapshot_id,
                    signal_id=signal_id,
                    symbol=symbol,
                    profile_name=str(profile["name"]),
                    mode=mode,
                    direction=direction,
                    confidence=round(confidence, 4),
                    setup_score=round(setup_score, 4),
                    min_confidence=float(profile["min_confidence"]),
                    min_setup_score=float(profile["min_setup_score"]),
                    approved=approved,
                    reject_reason=reject_reason,
                    trade_profile=str(trade_profile) if trade_profile else None,
                )
            )
        return rows
