import pytest
from unittest.mock import AsyncMock, patch

from app.models.bot_state import BotState
from app.services.risk_manager import RiskManager


def make_bot_state(
    is_paused=False, is_safe_mode=False, daily_trade_count=0, daily_loss_usd=0.0, mode="DRY_RUN"
):
    state = BotState()
    state.is_paused = is_paused
    state.is_safe_mode = is_safe_mode
    state.daily_trade_count = daily_trade_count
    state.daily_loss_usd = daily_loss_usd
    state.mode = mode
    return state


def make_signal(direction="BUY", symbol="BTCUSDT", confidence=0.75):
    return {"direction": direction, "symbol": symbol, "confidence": confidence}


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_all_checks_pass(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY"),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.05,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 30.0,
            "adx": 28.0,
            "ema_stack_spread_pct": 0.35,
            "body_to_range_ratio": 0.55,
            "close_location": 0.78,
            "upper_wick_ratio": 0.12,
            "lower_wick_ratio": 0.1,
            "vwap_distance_pct": 0.18,
            "bb_squeeze": False,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend"}, "4h": {"trend": "strong_uptrend"}},
        },
    )
    assert eval_.approved is True
    assert eval_.side == "BUY"
    assert eval_.stop_loss < 50000.0
    assert eval_.take_profit > 50000.0
    assert eval_.position_size_usd > 0
    assert 1.0 <= (eval_.leverage or 0) <= 3.0
    assert eval_.margin_used_usd > 0
    assert eval_.risk_amount_usd > 0
    assert any(
        "vwap_execution" in item["label"]
        for item in eval_.checks["setup_score"]["components"]
    )


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_paused_bot_rejects(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY"),
        bot_state=make_bot_state(is_paused=True),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_uptrend", "rsi_zone": "neutral", "spread_pct": 0.05, "atr_pct": 1.0},
    )
    assert eval_.approved is False
    assert "paused" in eval_.reject_reason.lower()


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_hold_signal_always_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("HOLD"),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_uptrend", "rsi_zone": "neutral", "spread_pct": 0.05, "atr_pct": 1.0},
    )
    assert eval_.approved is False


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=True)
async def test_cooldown_blocks_trade(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY"),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_uptrend", "rsi_zone": "neutral", "spread_pct": 0.05, "atr_pct": 1.0},
    )
    assert eval_.approved is False
    assert "cooldown" in eval_.reject_reason.lower()


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_daily_loss_limit(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    # Daily loss already at limit: 10000 * 0.03 = 300 USDT
    eval_ = await rm.evaluate(
        signal=make_signal("BUY"),
        bot_state=make_bot_state(daily_loss_usd=310.0),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_uptrend", "rsi_zone": "neutral", "spread_pct": 0.05, "atr_pct": 1.0},
    )
    assert eval_.approved is False
    assert "daily loss" in eval_.reject_reason.lower()


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_sell_signal_calculates_correct_sl_tp(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("SELL"),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={
            "trend": "strong_downtrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.05,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 30.0,
            "adx": 29.0,
            "ema_stack_spread_pct": 0.32,
            "body_to_range_ratio": 0.52,
            "close_location": 0.2,
            "upper_wick_ratio": 0.08,
            "lower_wick_ratio": 0.1,
            "higher_timeframes": {"1h": {"trend": "strong_downtrend"}, "4h": {"trend": "strong_downtrend"}},
        },
    )
    assert eval_.approved is True
    assert eval_.side == "SELL"
    # SL should be above entry for short
    assert eval_.stop_loss > 50000.0
    # TP should be below entry for short
    assert eval_.take_profit < 50000.0


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_feedback_noise_stop_penalty_is_applied(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY"),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.05,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 30.0,
            "adx": 28.0,
            "ema_stack_spread_pct": 0.35,
            "body_to_range_ratio": 0.55,
            "close_location": 0.78,
            "upper_wick_ratio": 0.12,
            "lower_wick_ratio": 0.1,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend"}, "4h": {"trend": "strong_uptrend"}},
            "reflection": {
                "feedback_counts": {"noise_stop": 2},
            },
        },
    )
    setup_components = eval_.checks["setup_score"]["components"]
    assert any(item["label"] == "feedback_noise_stop" and item["value"] < 0 for item in setup_components)


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_buy_against_downtrend_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY"),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_downtrend", "rsi_zone": "neutral", "spread_pct": 0.05, "atr_pct": 1.0},
    )
    assert eval_.approved is False
    assert "conflicts with trend" in eval_.reject_reason


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_weak_follow_through_continuation_is_rejected(
    mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings
):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", confidence=0.66),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.05,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": -25.0,
            "adx": 19.0,
            "ema_stack_spread_pct": 0.32,
            "body_to_range_ratio": 0.55,
            "close_location": 0.78,
            "upper_wick_ratio": 0.12,
            "lower_wick_ratio": 0.1,
            "higher_timeframes": {
                "1h": {"trend": "strong_uptrend"},
                "4h": {"trend": "ranging"},
            },
        },
    )
    assert eval_.approved is False
    assert "Weak follow-through" in (eval_.reject_reason or "")


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_strong_trend_can_still_pass_with_negative_volume_when_strength_is_high(
    mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings
):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", confidence=0.72),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.05,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": -18.0,
            "adx": 29.0,
            "ema_stack_spread_pct": 0.35,
            "body_to_range_ratio": 0.55,
            "close_location": 0.78,
            "upper_wick_ratio": 0.12,
            "lower_wick_ratio": 0.1,
            "vwap_distance_pct": 0.18,
            "bb_squeeze": False,
            "higher_timeframes": {
                "1h": {"trend": "strong_uptrend"},
                "4h": {"trend": "strong_uptrend"},
            },
        },
    )
    assert eval_.approved is True


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_wide_spread_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY"),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_uptrend", "rsi_zone": "neutral", "spread_pct": 0.5, "atr_pct": 1.0},
    )
    assert eval_.approved is False
    assert "Spread" in eval_.reject_reason


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_extreme_volatility_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY"),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_uptrend", "rsi_zone": "neutral", "spread_pct": 0.05, "atr_pct": 11.0},
    )
    assert eval_.approved is False
    assert "ATR" in eval_.reject_reason


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_microstructure_conflict_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY"),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.05,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 25.0,
            "adx": 28.0,
            "ema_stack_spread_pct": 0.35,
            "body_to_range_ratio": 0.55,
            "close_location": 0.75,
            "upper_wick_ratio": 0.1,
            "lower_wick_ratio": 0.1,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend"}},
            "derivatives": {
                "orderbook_imbalance_top5": -0.35,
                "taker_flow_imbalance": -0.28,
                "orderbook_spread_bps": 3.2,
            },
        },
    )
    assert eval_.approved is False
    assert "Microstructure opposes entry" in eval_.reject_reason


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_late_entry_vwap_extension_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", confidence=0.64),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={
            "trend": "strong_uptrend",
            "market_regime": "trend",
            "rsi_zone": "neutral",
            "rsi": 63.0,
            "spread_pct": 0.05,
            "atr_pct": 1.2,
            "volume_vs_avg_pct": 5.0,
            "adx": 23.0,
            "ema_9": 49700.0,
            "bb_pct": 0.91,
            "stochrsi_k": 88.0,
            "stochrsi_d": 86.0,
            "vwap_distance_pct": 1.35,
            "bb_squeeze": False,
        },
    )
    assert eval_.approved is False
    assert "Setup score" in eval_.reject_reason


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_primary_h1_conflict_rejected_for_weak_sell(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("SELL", confidence=0.66),
        bot_state=make_bot_state(mode="LIVE"),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=100.0,
        atr=1.0,
        market_context={
            "trend": "strong_downtrend",
            "rsi": 38.0,
            "rsi_zone": "neutral",
            "spread_pct": 0.02,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 55.0,
            "adx": 28.0,
            "ema_stack_spread_pct": 0.4,
            "body_to_range_ratio": 0.6,
            "close_location": 0.2,
            "upper_wick_ratio": 0.1,
            "lower_wick_ratio": 0.1,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend", "rsi": 61.0}},
        },
    )
    assert eval_.approved is False
    assert "Primary 1h trend strongly opposes SELL setup" in eval_.reject_reason


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_exhausted_buy_continuation_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", confidence=0.66),
        bot_state=make_bot_state(mode="LIVE"),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=100.0,
        atr=1.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi": 63.0,
            "rsi_zone": "neutral",
            "spread_pct": 0.02,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 10.0,
            "adx": 29.0,
            "ema_stack_spread_pct": 0.42,
            "body_to_range_ratio": 0.62,
            "close_location": 0.76,
            "upper_wick_ratio": 0.1,
            "lower_wick_ratio": 0.08,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend", "rsi": 69.0}},
        },
    )
    assert eval_.approved is False
    assert "Late BUY continuation in already-heated trend" in eval_.reject_reason


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_side_memory_blocks_repeated_losing_buy(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", confidence=0.66),
        bot_state=make_bot_state(mode="LIVE"),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=100.0,
        atr=1.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi": 55.0,
            "rsi_zone": "neutral",
            "spread_pct": 0.02,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 55.0,
            "adx": 30.0,
            "ema_stack_spread_pct": 0.4,
            "body_to_range_ratio": 0.6,
            "close_location": 0.75,
            "upper_wick_ratio": 0.1,
            "lower_wick_ratio": 0.08,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend", "rsi": 58.0}},
            "reflection": {"buy_losses": 2, "buy_wins": 0, "recent_loss_streak": 2, "losses": 2, "total": 3},
        },
    )
    assert eval_.approved is False
    assert "Recent BUY history for symbol is negative" in eval_.reject_reason


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_higher_timeframe_conflict_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY"),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.05,
            "atr_pct": 1.0,
            "higher_timeframes": {
                "1h": {"trend": "strong_downtrend"},
                "4h": {"trend": "strong_downtrend"},
            },
        },
    )
    assert eval_.approved is False
    assert "higher timeframe trend" in eval_.reject_reason


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_structure_stop_widens_beyond_plain_atr(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", confidence=0.68),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=100.0,
        atr=1.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.02,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 30.0,
            "adx": 27.0,
            "ema_stack_spread_pct": 0.42,
            "body_to_range_ratio": 0.6,
            "close_location": 0.72,
            "upper_wick_ratio": 0.1,
            "lower_wick_ratio": 0.08,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend"}, "4h": {"trend": "strong_uptrend"}},
            "recent_candles": [
                {"low": 99.8, "high": 100.4},
                {"low": 99.6, "high": 100.3},
                {"low": 98.7, "high": 100.5},
            ],
        },
    )
    assert eval_.approved is True
    assert eval_.stop_loss == 98.45
    assert eval_.take_profit == 104.96
    assert eval_.checks["risk_budget"]["structure_source"] == "swing_low"


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_valid_llm_trade_plan_is_accepted(
    mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings
):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal={
            **make_signal("BUY", confidence=0.72),
            "trade_plan": {
                "entry_type": "MARKET",
                "entry_price": 100.0,
                "stop_loss": 98.8,
                "take_profit": 102.8,
            },
        },
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=100.0,
        atr=1.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.02,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 30.0,
            "adx": 27.0,
            "ema_stack_spread_pct": 0.42,
            "body_to_range_ratio": 0.6,
            "close_location": 0.72,
            "upper_wick_ratio": 0.1,
            "lower_wick_ratio": 0.08,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend"}, "4h": {"trend": "strong_uptrend"}},
        },
    )
    assert eval_.approved is True
    assert eval_.stop_loss == 98.8
    assert eval_.take_profit == 102.8
    assert eval_.checks["llm_trade_plan"]["passed"] is True
    assert eval_.checks["llm_trade_plan"]["source"] == "llm_trade_plan"


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_invalid_llm_trade_plan_falls_back_to_rule_based(
    mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings
):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal={
            **make_signal("SELL", confidence=0.72),
            "trade_plan": {
                "entry_type": "LIMIT",
                "entry_price": 100.0,
                "stop_loss": 100.2,
                "take_profit": 99.95,
            },
        },
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=100.0,
        atr=1.0,
        market_context={
            "trend": "strong_downtrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.02,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 30.0,
            "adx": 27.0,
            "ema_stack_spread_pct": 0.42,
            "body_to_range_ratio": 0.6,
            "close_location": 0.18,
            "upper_wick_ratio": 0.08,
            "lower_wick_ratio": 0.1,
            "higher_timeframes": {"1h": {"trend": "strong_downtrend"}, "4h": {"trend": "strong_downtrend"}},
        },
    )
    assert eval_.approved is True
    assert eval_.checks["llm_trade_plan"]["passed"] is False
    assert eval_.checks["llm_trade_plan"]["source"] == "rule_based"
    assert eval_.stop_loss > 100.2


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_existing_symbol_position_blocks_pyramiding(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", symbol="BTCUSDT", confidence=0.72),
        bot_state=make_bot_state(),
        open_positions_count=1,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.05,
            "atr_pct": 1.0,
            "symbol_position_open": True,
        },
    )
    assert eval_.approved is False
    assert eval_.checks["symbol_position_limit"]["passed"] is False
    assert "Open position already exists" in (eval_.reject_reason or "")


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_weak_trend_strength_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", confidence=0.72),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={
            "trend": "ranging",
            "rsi_zone": "neutral",
            "spread_pct": 0.05,
            "atr_pct": 1.0,
            "market_regime": "range",
            "adx": 12.0,
            "ema_stack_spread_pct": 0.08,
            "body_to_range_ratio": 0.58,
            "close_location": 0.8,
            "upper_wick_ratio": 0.1,
            "lower_wick_ratio": 0.1,
        },
    )
    assert eval_.approved is False
    assert eval_.checks["trend_strength"]["passed"] is False


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_weak_buy_candle_quality_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", confidence=0.75),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.05,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 25.0,
            "adx": 24.0,
            "ema_stack_spread_pct": 0.28,
            "body_to_range_ratio": 0.18,
            "close_location": 0.49,
            "upper_wick_ratio": 0.52,
            "lower_wick_ratio": 0.05,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend"}, "4h": {"trend": "strong_uptrend"}},
        },
    )
    assert eval_.approved is False
    assert eval_.checks["entry_candle_quality"]["passed"] is False


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_disabled_short_direction_is_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    settings.ALLOW_SHORTS = False
    eval_ = await rm.evaluate(
        signal=make_signal("SELL", confidence=0.75),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_downtrend", "rsi_zone": "neutral", "spread_pct": 0.05, "atr_pct": 1.0},
    )
    assert eval_.approved is False
    assert eval_.checks["direction_enabled"]["passed"] is False


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_late_buy_entry_is_rejected(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", confidence=0.78),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=102.4,
        atr=2.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.03,
            "atr_pct": 2.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 35.0,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend"}, "4h": {"trend": "strong_uptrend"}},
            "ema_9": 101.0,
            "bb_pct": 0.98,
            "stochrsi_k": 96.0,
            "stochrsi_d": 95.0,
        },
    )
    assert eval_.approved is False
    assert eval_.checks["late_entry_filter"]["passed"] is False


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_strong_continuation_buy_can_pass_overbought_rsi(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", confidence=0.78),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=101.4,
        atr=2.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi": 74.0,
            "rsi_zone": "overbought",
            "macd_hist": 0.8,
            "spread_pct": 0.03,
            "atr_pct": 2.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 35.0,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend"}, "4h": {"trend": "strong_uptrend"}},
            "ema_9": 101.0,
            "bb_pct": 0.90,
            "stochrsi_k": 88.0,
            "stochrsi_d": 86.0,
        },
    )
    assert eval_.approved is True
    assert eval_.checks["rsi_sanity"]["passed"] is True


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_strong_continuation_buy_gets_more_late_entry_room(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal=make_signal("BUY", confidence=0.78),
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=101.8,
        atr=2.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi": 75.0,
            "rsi_zone": "overbought",
            "macd_hist": 0.7,
            "spread_pct": 0.03,
            "atr_pct": 2.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 25.0,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend"}, "4h": {"trend": "strong_uptrend"}},
            "ema_9": 101.0,
            "bb_pct": 0.91,
            "stochrsi_k": 89.0,
            "stochrsi_d": 87.0,
        },
    )
    assert eval_.approved is True
    assert eval_.checks["late_entry_filter"]["passed"] is True


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_auto_leverage_uses_fixed_value_when_disabled(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    settings.AUTO_LEVERAGE_ENABLED = False
    settings.TRADING_LEVERAGE = 3.0
    eval_ = await rm.evaluate(
        signal={"direction": "BUY", "symbol": "BTCUSDT", "confidence": 0.9},
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_uptrend", "rsi_zone": "neutral", "spread_pct": 0.05, "atr_pct": 1.0},
    )
    assert eval_.approved is True
    assert eval_.leverage == 3.0
    assert eval_.cooldown_minutes == settings.COOLDOWN_MINUTES


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_live_mode_uses_live_cooldown(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    settings.LIVE_COOLDOWN_MINUTES = 45
    eval_ = await rm.evaluate(
        signal={"direction": "BUY", "symbol": "BTCUSDT", "confidence": 0.9},
        bot_state=make_bot_state(mode="LIVE"),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_uptrend", "rsi_zone": "neutral", "spread_pct": 0.05, "atr_pct": 1.0},
    )
    assert eval_.approved is True
    assert eval_.cooldown_minutes == 45
    assert eval_.approved is True
    assert eval_.leverage == 2.0


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_trend_runner_profile_uses_higher_reward_and_boosted_sizing(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal={"direction": "BUY", "symbol": "BTCUSDT", "confidence": 0.95},
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=100.0,
        atr=1.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.02,
            "atr_pct": 1.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 30.0,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend"}, "4h": {"trend": "strong_uptrend"}},
        },
    )
    assert eval_.approved is True
    assert eval_.checks["trade_profile"]["value"] == "trend_runner"
    assert eval_.checks["risk_budget"]["reward_to_risk"] == settings.TREND_RUNNER_REWARD_TO_RISK
    assert eval_.take_profit == 104.8


@pytest.mark.asyncio
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_risk_to_stop_limits_position_size(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, settings):
    rm = RiskManager()
    settings.MAX_RISK_PER_TRADE_PCT = 0.005
    eval_ = await rm.evaluate(
        signal={"direction": "BUY", "symbol": "BTCUSDT", "confidence": 0.95},
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=1000.0,
        market_context={
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "spread_pct": 0.03,
            "atr_pct": 2.0,
            "market_regime": "trend",
            "volume_vs_avg_pct": 40.0,
            "higher_timeframes": {"1h": {"trend": "strong_uptrend"}, "4h": {"trend": "strong_uptrend"}},
        },
    )
    assert eval_.approved is True
    assert eval_.risk_amount_usd <= 50.0
    # Realized risk at stop should not exceed the risk budget materially.
    realized_risk = abs((eval_.entry_price - eval_.stop_loss) * eval_.position_size_base)
    assert realized_risk <= (eval_.risk_amount_usd + 0.5)


@pytest.mark.asyncio
@patch("app.services.risk_manager.get_symbol_cool_off_remaining", new_callable=AsyncMock, return_value=3600)
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=True)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_symbol_cool_off_blocks_trade(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, mock_symbol_remaining, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal={"direction": "BUY", "symbol": "BTCUSDT", "confidence": 0.9},
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_uptrend", "rsi_zone": "neutral", "spread_pct": 0.05, "atr_pct": 1.0},
    )
    assert eval_.approved is False
    assert "Symbol cool-off active" in eval_.reject_reason


@pytest.mark.asyncio
@patch("app.services.risk_manager.get_global_cool_off_remaining", new_callable=AsyncMock, return_value=7200)
@patch("app.services.risk_manager.is_global_in_cool_off", new_callable=AsyncMock, return_value=True)
@patch("app.services.risk_manager.is_symbol_in_cool_off", new_callable=AsyncMock, return_value=False)
@patch("app.services.risk_manager.is_in_cooldown", new_callable=AsyncMock, return_value=False)
async def test_global_cool_off_blocks_trade(mock_cooldown, mock_symbol_cool_off, mock_global_cool_off, mock_global_remaining, settings):
    rm = RiskManager()
    eval_ = await rm.evaluate(
        signal={"direction": "BUY", "symbol": "BTCUSDT", "confidence": 0.9},
        bot_state=make_bot_state(),
        open_positions_count=0,
        balance_usdt=10000.0,
        settings=settings,
        current_price=50000.0,
        atr=500.0,
        market_context={"trend": "strong_uptrend", "rsi_zone": "neutral", "spread_pct": 0.05, "atr_pct": 1.0},
    )
    assert eval_.approved is False
    assert "Global cool-off active" in eval_.reject_reason
