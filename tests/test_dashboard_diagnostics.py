from datetime import datetime, timezone

from app.models.llm_signal import LLMSignal
from app.models.market_snapshot import MarketSnapshot
from app.models.shadow_decision import ShadowDecision
from app.models.trade import Trade
from app.models.trade_decision import TradeDecision
from app.web.pages.dashboard import _shadow_attribution


def _closed_trade(signal_id: int, pnl: float, symbol: str = "BTCUSDT", side: str = "BUY"):
    trade = Trade(
        entry_order_id=1,
        symbol=symbol,
        side=side,
        entry_price=100.0,
        exit_price=101.0,
        qty=1.0,
        pnl_usd=pnl,
        pnl_pct=pnl,
        status="CLOSED",
        stop_loss=99.0,
        take_profit=103.0,
        opened_at=datetime.now(timezone.utc),
        closed_at=datetime.now(timezone.utc),
        mode="LIVE",
    )
    decision = TradeDecision(signal_id=signal_id, symbol=symbol, action="EXECUTE")
    signal = LLMSignal(snapshot_id=signal_id, symbol=symbol, direction=side, confidence=0.72)
    signal.id = signal_id
    snapshot = MarketSnapshot(
        symbol=symbol,
        timeframe="15m",
        candle_time=datetime.now(timezone.utc),
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=10.0,
        current_price=100.5,
        raw_data={"indicators": {"market_regime": "trend"}},
    )
    return trade, decision, signal, snapshot


def test_shadow_attribution_builds_comparable_profile_metrics():
    closed_rows = [
        _closed_trade(signal_id=1, pnl=10.0, symbol="BTCUSDT"),
        _closed_trade(signal_id=2, pnl=-5.0, symbol="ETHUSDT"),
    ]
    shadow_rows = [
        ShadowDecision(
            snapshot_id=1,
            signal_id=1,
            symbol="BTCUSDT",
            profile_name="Baseline",
            mode="LIVE",
            direction="BUY",
            confidence=0.72,
            setup_score=0.66,
            min_confidence=0.70,
            min_setup_score=0.64,
            approved=True,
        ),
        ShadowDecision(
            snapshot_id=2,
            signal_id=2,
            symbol="ETHUSDT",
            profile_name="Baseline",
            mode="LIVE",
            direction="BUY",
            confidence=0.68,
            setup_score=0.61,
            min_confidence=0.70,
            min_setup_score=0.64,
            approved=False,
            reject_reason="Signal below profile threshold",
        ),
    ]

    rows, recommendation = _shadow_attribution(closed_rows, shadow_rows)

    assert len(rows) == 1
    row = rows[0]
    assert row["name"] == "Baseline"
    assert row["comparable"] == 2
    assert row["coverage_rate"] == 50.0
    assert row["captured_winners"] == 1
    assert row["avoided_losers"] == 1
    assert row["total"] == 1
    assert row["total_pnl"] == 10.0
    assert recommendation is None
