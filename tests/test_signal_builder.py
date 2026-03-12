from app.services.indicator_service import IndicatorService
from app.services.signal_builder import SignalBuilder


def test_build_snapshot_includes_active_positions(sample_ohlcv_df):
    builder = SignalBuilder(IndicatorService())
    snapshot = builder.build_snapshot(
        symbol="BTCUSDT",
        ohlcv_df=sample_ohlcv_df,
        indicators={"rsi": 55.0, "atr_pct": 1.2, "ema_9": 101.0, "ema_21": 100.0, "ema_50": 99.0},
        ticker={"last": 50000.0, "bid": 49999.0, "ask": 50001.0},
        active_positions=[
            {"symbol": "BTCUSDT", "side": "BUY", "entry_price": 49800.0, "current_price": 50000.0},
            {"symbol": "ETHUSDT", "side": "BUY", "entry_price": 2500.0, "current_price": 2550.0},
        ],
        current_symbol_position={
            "symbol": "BTCUSDT",
            "side": "BUY",
            "entry_price": 49800.0,
            "current_price": 50000.0,
            "stop_loss": 49200.0,
            "take_profit": 51200.0,
            "held_minutes": 45,
        },
        open_positions_count=2,
        daily_trade_count=3,
        balance_usdt=10000.0,
        mode="LIVE",
    )

    assert snapshot["portfolio"]["open_positions"] == 2
    assert len(snapshot["portfolio"]["active_positions"]) == 2
    assert snapshot["portfolio"]["symbol_position_open"] is True
    assert snapshot["portfolio"]["current_symbol_position"]["held_minutes"] == 45
