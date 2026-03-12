from datetime import datetime, timezone

from app.models.trade import Trade
from app.services.trade_feedback_service import TradeFeedbackService


def _trade(**kwargs) -> Trade:
    trade = Trade()
    trade.id = kwargs.get("id", 1)
    trade.symbol = kwargs.get("symbol", "ADAUSDT")
    trade.side = kwargs.get("side", "SELL")
    trade.status = kwargs.get("status", "SL_HIT")
    trade.pnl_usd = kwargs.get("pnl_usd", 0.01)
    trade.pnl_pct = kwargs.get("pnl_pct", 0.08)
    trade.closed_at = kwargs.get("closed_at", datetime.now(timezone.utc))
    trade.entry_context = kwargs.get("entry_context", {"stop_distance_pct": 0.45, "trend": "strong_downtrend"})
    return trade


def test_trade_feedback_classifies_noise_stop():
    label, confidence, summary, details = TradeFeedbackService.classify_trade(_trade())

    assert label == "noise_stop"
    assert confidence >= 0.8
    assert "шум" in summary.lower()
    assert details["stop_distance_pct"] == 0.45


def test_trade_feedback_classifies_wrong_direction_on_htf_conflict():
    trade = _trade(
        pnl_usd=-0.12,
        pnl_pct=-1.4,
        entry_context={
            "stop_distance_pct": 1.2,
            "trend": "strong_downtrend",
            "market_regime": "range",
            "htf_alignment": {"1h": {"trend": "strong_uptrend"}},
        },
    )

    label, confidence, summary, details = TradeFeedbackService.classify_trade(trade)

    assert label == "wrong_direction"
    assert confidence >= 0.7
    assert "направ" in summary.lower()
    assert details["conflicting_higher_timeframes"] == ["1h"]
