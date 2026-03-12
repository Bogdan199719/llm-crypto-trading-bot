import pytest

from app.services.indicator_service import IndicatorService, MIN_CANDLES


def test_calculate_returns_all_indicators(sample_ohlcv_df, settings):
    svc = IndicatorService()
    result = svc.calculate(sample_ohlcv_df, settings)

    assert result["rsi"] is not None
    assert 0 <= result["rsi"] <= 100

    assert result["ema_9"] is not None
    assert result["ema_21"] is not None
    assert result["ema_50"] is not None

    assert result["macd"] is not None
    assert result["macd_signal"] is not None
    assert result["macd_hist"] is not None

    assert result["atr"] is not None
    assert result["atr"] > 0
    assert result["atr_pct"] is not None
    assert result["atr_pct"] > 0
    assert result["adx"] is not None
    assert result["adx"] >= 0

    assert result["volume_change_pct"] is not None
    assert result["volume_vs_avg_pct"] is not None
    assert result["session_vwap"] is not None
    assert result["vwap_distance_pct"] is not None
    assert isinstance(result["bb_squeeze"], bool)
    assert result["body_to_range_ratio"] is not None
    assert 0 <= result["body_to_range_ratio"] <= 1
    assert result["close_location"] is not None
    assert 0 <= result["close_location"] <= 1
    assert result["ema_stack_spread_pct"] is not None


def test_calculate_returns_none_values_for_short_df(settings):
    """Should return empty indicators when fewer than MIN_CANDLES provided."""
    import pandas as pd
    import numpy as np

    short_df = pd.DataFrame(
        {"open": [100.0] * 10, "high": [105.0] * 10,
         "low": [95.0] * 10, "close": [100.0] * 10, "volume": [1000.0] * 10},
        index=pd.date_range("2024-01-01", periods=10, freq="15min", tz="UTC"),
    )
    svc = IndicatorService()
    result = svc.calculate(short_df, settings)

    assert result["rsi"] is None
    assert result["ema_9"] is None
    assert result["session_vwap"] is None


def test_trend_description_strong_uptrend(settings):
    svc = IndicatorService()
    desc = svc.get_trend_description({"ema_9": 100, "ema_21": 90, "ema_50": 80})
    assert desc == "strong_uptrend"


def test_trend_description_strong_downtrend(settings):
    svc = IndicatorService()
    desc = svc.get_trend_description({"ema_9": 80, "ema_21": 90, "ema_50": 100})
    assert desc == "strong_downtrend"


def test_trend_description_none_values(settings):
    svc = IndicatorService()
    desc = svc.get_trend_description({"ema_9": None, "ema_21": 90, "ema_50": 80})
    assert desc == "unknown"
