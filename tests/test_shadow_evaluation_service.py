from app.models.trade_decision import TradeDecision
from app.services.shadow_evaluation_service import ShadowEvaluationService


def test_shadow_evaluation_builds_profile_rows():
    decision = TradeDecision()
    decision.risk_checks = {
        "setup_score": {"value": 0.66},
        "trade_profile": {"value": "standard"},
    }
    rows = ShadowEvaluationService.build_rows(
        snapshot_id=1,
        signal_id=2,
        symbol="BTCUSDT",
        mode="LIVE",
        normalized_signal={"direction": "BUY", "confidence": 0.69},
        decision=decision,
    )

    assert len(rows) == 4
    by_name = {row.profile_name: row for row in rows}
    assert by_name["Aggressive"].approved is True
    assert by_name["Balanced"].approved is True
    assert by_name["Baseline"].approved is False
    assert "below profile threshold" in (by_name["Baseline"].reject_reason or "")


def test_shadow_evaluation_rejects_hold_for_all_profiles():
    decision = TradeDecision()
    decision.risk_checks = {"setup_score": {"value": 0.9}}
    rows = ShadowEvaluationService.build_rows(
        snapshot_id=1,
        signal_id=2,
        symbol="BTCUSDT",
        mode="LIVE",
        normalized_signal={"direction": "HOLD", "confidence": 0.95},
        decision=decision,
    )

    assert all(row.approved is False for row in rows)
    assert all(row.reject_reason == "Signal is HOLD" for row in rows)
