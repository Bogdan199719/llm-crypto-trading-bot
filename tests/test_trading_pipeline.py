from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.models.bot_state import BotState
from app.pipeline.trading_pipeline import TradingPipeline
from app.utils.enums import DecisionAction


class _ScalarResult:
    def scalar_one_or_none(self):
        return None


class _AggregateResult:
    def __init__(self, values):
        self._values = values

    def one(self):
        return self._values


class FakeSession:
    def __init__(self, bot_state: BotState):
        self.bot_state = bot_state
        self.added = []
        self._next_id = 1
        self.committed = False
        self.rolled_back = False

    async def get(self, model, pk):
        return self.bot_state

    async def execute(self, query):
        return _ScalarResult()

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                setattr(obj, "id", self._next_id)
                self._next_id += 1

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True


class _SessionFactoryContext:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _SessionFactory:
    def __init__(self, db):
        self.db = db

    def __call__(self):
        return _SessionFactoryContext(self.db)


@pytest.mark.asyncio
async def test_pipeline_rejects_when_qty_below_exchange_minimum(sample_ohlcv_df, settings):
    bot_state = BotState(id=1, mode="DRY_RUN", is_paused=False, is_safe_mode=False, daily_trade_count=0, daily_loss_usd=0.0)
    db = FakeSession(bot_state)

    exchange = Mock()
    exchange.fetch_ohlcv = AsyncMock(return_value=sample_ohlcv_df)
    exchange.fetch_ticker = AsyncMock(return_value={"last": 50000.0, "bid": 49999.0, "ask": 50001.0})
    exchange.get_balance = AsyncMock(return_value={"USDT": 10000.0})
    exchange.get_symbol_lot_info = AsyncMock(return_value={"qty_step": 0.001, "min_qty": 0.01})

    indicator_svc = Mock()
    indicator_svc.calculate.return_value = {
        "rsi": 55.0,
        "ema_9": 50100.0,
        "ema_21": 50050.0,
        "ema_50": 49900.0,
        "macd": 1.0,
        "macd_signal": 0.8,
        "macd_hist": 0.2,
        "atr": 500.0,
        "atr_pct": 1.0,
        "volume_change_pct": 5.0,
        "volume_vs_avg_pct": 10.0,
    }

    signal_builder = Mock()
    signal_builder.build_snapshot.return_value = {
        "indicators": {
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "atr_pct": 1.0,
            "market_regime": "trend",
            "rsi": 55.0,
            "volume_vs_avg_pct": 10.0,
        },
        "price": {"spread_pct": 0.05},
        "higher_timeframes": {},
    }

    deepseek = Mock()
    deepseek.analyze = AsyncMock(return_value={"parsed": {"direction": "BUY", "confidence": 0.9, "reasoning": "ok", "key_factors": ["f1"]}, "raw": "{}", "prompt_tokens": 1, "completion_tokens": 1, "latency_ms": 10})

    validator = Mock()
    validator.validate.return_value = (True, None, {"direction": "BUY", "confidence": 0.9, "reasoning": "ok", "key_factors": ["f1"]})

    risk_manager = Mock()
    risk_manager.evaluate = AsyncMock(return_value=SimpleNamespace(
        approved=True,
        reject_reason=None,
        checks={},
        cooldown_minutes=settings.COOLDOWN_MINUTES,
        side="BUY",
        entry_price=50000.0,
        stop_loss=49250.0,
        take_profit=51500.0,
        position_size_usd=10.0,
        position_size_base=0.0001,
        leverage=1.0,
        margin_used_usd=10.0,
        risk_amount_usd=1.0,
    ))

    execution_engine = Mock()
    execution_engine.execute = AsyncMock()

    position_manager = Mock()
    position_manager.get_open_positions = AsyncMock(return_value=[])
    position_manager.count_open_positions = AsyncMock(return_value=0)

    notification = Mock()
    notification.notify_signal = AsyncMock()
    notification.notify_risk_blocked = AsyncMock()
    notification.notify_trade_opened = AsyncMock()

    pipeline = TradingPipeline(
        settings=settings,
        session_factory=None,
        exchange=exchange,
        indicator_svc=indicator_svc,
        signal_builder=signal_builder,
        deepseek=deepseek,
        multi_agent=None,
        validator=validator,
        risk_manager=risk_manager,
        execution_engine=execution_engine,
        position_manager=position_manager,
        notification=notification,
    )

    runtime_settings = settings.model_copy(update={"LLM_ONLY_ON_NEW_CANDLE": False, "HTF_TIMEFRAMES_RAW": ""})

    with patch("app.pipeline.trading_pipeline.get_runtime_settings", AsyncMock(return_value=runtime_settings)):
        with patch("app.pipeline.trading_pipeline.set_cooldown", AsyncMock()) as set_cooldown_mock:
            await pipeline._execute_pipeline("BTCUSDT", db)

    decision = next(obj for obj in db.added if obj.__class__.__name__ == "TradeDecision")
    shadow_rows = [obj for obj in db.added if obj.__class__.__name__ == "ShadowDecision"]
    assert decision.action == DecisionAction.REJECT.value
    assert len(shadow_rows) == 4
    assert "below exchange minimum" in (decision.reject_reason or "")
    assert decision.risk_checks["exchange_min_lot"]["passed"] is False
    execution_engine.execute.assert_not_awaited()
    notification.notify_trade_opened.assert_not_awaited()
    notification.notify_risk_blocked.assert_awaited_once()
    set_cooldown_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_llm_budget_blocks_when_daily_cost_exceeded(settings):
    pipeline = TradingPipeline(
        settings=settings,
        session_factory=None,
        exchange=Mock(),
        indicator_svc=Mock(),
        signal_builder=Mock(),
        deepseek=Mock(),
        multi_agent=None,
        validator=Mock(),
        risk_manager=Mock(),
        execution_engine=Mock(),
        position_manager=Mock(),
        notification=Mock(),
    )

    class BudgetDb:
        async def execute(self, query):
            return _AggregateResult((4_000_000, 2_000_000))

    runtime_settings = settings.model_copy(update={"LLM_MAX_DAILY_COST_USD": 1.0})
    status = await pipeline._check_llm_budget(BudgetDb(), runtime_settings)

    assert status["allowed"] is False
    assert status["tokens_used"] == 6_000_000
    assert status["cost_used"] > 1.0


@pytest.mark.asyncio
async def test_check_sl_tp_updates_daily_loss_even_if_close_notification_fails(settings):
    bot_state = BotState(
        id=1,
        mode="DRY_RUN",
        is_paused=False,
        is_safe_mode=False,
        daily_trade_count=0,
        daily_loss_usd=0.0,
    )
    db = FakeSession(bot_state)

    exchange = Mock()
    exchange.fetch_ticker = AsyncMock(return_value={"last": 99.0})

    position_manager = Mock()
    position_manager.get_open_positions = AsyncMock(return_value=[SimpleNamespace(symbol="BTCUSDT")])
    position_manager.update_positions = AsyncMock(
        return_value=[
            {
                "event_type": "CLOSE",
                "symbol": "BTCUSDT",
                "side": "BUY",
                "reason": "SL_HIT",
                "entry_price": 100.0,
                "exit_price": 99.0,
                "pnl_usd": -12.5,
                "pnl_pct": -1.25,
            }
        ]
    )

    notification = Mock()
    notification.notify_trade_closed = AsyncMock(side_effect=RuntimeError("telegram down"))

    pipeline = TradingPipeline(
        settings=settings,
        session_factory=_SessionFactory(db),
        exchange=exchange,
        indicator_svc=Mock(),
        signal_builder=Mock(),
        deepseek=Mock(),
        multi_agent=None,
        validator=Mock(),
        risk_manager=Mock(),
        execution_engine=Mock(),
        position_manager=position_manager,
        notification=notification,
    )

    runtime_settings = settings.model_copy(update={"TRADING_PAIRS_RAW": "BTCUSDT"})
    with patch("app.pipeline.trading_pipeline.get_runtime_settings", AsyncMock(return_value=runtime_settings)):
        with patch.object(pipeline, "_check_position_sync", AsyncMock()):
            await pipeline.check_sl_tp()

    assert bot_state.daily_loss_usd == 12.5
    assert db.committed is True


@pytest.mark.asyncio
async def test_multi_agent_second_opinion_does_not_override_critic_hard_block(
    sample_ohlcv_df, settings
):
    bot_state = BotState(
        id=1,
        mode="LIVE",
        is_paused=False,
        is_safe_mode=False,
        daily_trade_count=0,
        daily_loss_usd=0.0,
    )
    db = FakeSession(bot_state)

    exchange = Mock()
    exchange.fetch_ohlcv = AsyncMock(return_value=sample_ohlcv_df)
    exchange.fetch_ticker = AsyncMock(return_value={"last": 100.0, "bid": 99.9, "ask": 100.1})
    exchange.get_balance = AsyncMock(return_value={"USDT": 1000.0})
    exchange.get_symbol_lot_info = AsyncMock(
        return_value={"qty_step": 0.01, "min_qty": 0.01, "min_notional": 5.0}
    )

    indicator_svc = Mock()
    indicator_svc.calculate.return_value = {
        "rsi": 55.0,
        "ema_9": 101.0,
        "ema_21": 100.5,
        "ema_50": 99.5,
        "macd": 0.2,
        "macd_signal": 0.1,
        "macd_hist": 0.1,
        "atr": 1.0,
        "atr_pct": 1.0,
        "volume_change_pct": 10.0,
        "volume_vs_avg_pct": 15.0,
    }

    signal_builder = Mock()
    signal_builder.build_snapshot.return_value = {
        "indicators": {
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "atr_pct": 1.0,
            "market_regime": "trend",
            "rsi": 55.0,
            "volume_vs_avg_pct": 15.0,
        },
        "price": {"spread_pct": 0.05},
        "higher_timeframes": {},
        "recent_candles": [],
        "derivatives": {},
        "news_macro": {},
        "reflection": {},
    }

    multi_agent = Mock()
    multi_agent.analyze = AsyncMock(
        return_value={
            "parsed": {"direction": "HOLD", "confidence": 0.55, "reasoning": "critic blocked", "key_factors": []},
            "raw": {
                "critic": {
                    "allow_trade": False,
                    "risk_flags": ["late_entry", "broken_momentum", "execution_risk"],
                    "confidence_penalty": 0.3,
                }
            },
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "latency_ms": 10,
        }
    )

    deepseek = Mock()
    deepseek.analyze = AsyncMock(
        return_value={
            "parsed": {"direction": "BUY", "confidence": 0.75, "reasoning": "force buy", "key_factors": ["x"]},
            "raw": "{}",
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "latency_ms": 10,
        }
    )

    validator = Mock()
    validator.validate.return_value = (
        True,
        None,
        {"direction": "HOLD", "confidence": 0.55, "reasoning": "critic blocked", "key_factors": []},
    )

    risk_manager = Mock()
    risk_manager.evaluate = AsyncMock(
        return_value=SimpleNamespace(
            approved=False,
            reject_reason="Signal is HOLD — no trade needed",
            checks={
                "actionable_signal": {"passed": False, "reason": "Signal is HOLD — no trade needed"},
                "daily_trades": {"passed": True, "reason": "OK"},
                "daily_loss": {"passed": True, "reason": "OK"},
            },
            cooldown_minutes=settings.COOLDOWN_MINUTES,
            side=None,
            entry_price=None,
            stop_loss=None,
            take_profit=None,
            position_size_usd=None,
            position_size_base=None,
            leverage=None,
            margin_used_usd=None,
            risk_amount_usd=None,
        )
    )

    execution_engine = Mock()
    execution_engine.execute = AsyncMock()

    position_manager = Mock()
    position_manager.get_open_positions = AsyncMock(return_value=[])

    notification = Mock()
    notification.notify_signal = AsyncMock()
    notification.notify_risk_blocked = AsyncMock()
    notification.notify_daily_limit_reached = AsyncMock()

    pipeline = TradingPipeline(
        settings=settings,
        session_factory=None,
        exchange=exchange,
        indicator_svc=indicator_svc,
        signal_builder=signal_builder,
        deepseek=deepseek,
        multi_agent=multi_agent,
        validator=validator,
        risk_manager=risk_manager,
        execution_engine=execution_engine,
        position_manager=position_manager,
        notification=notification,
    )

    runtime_settings = settings.model_copy(update={"LLM_ONLY_ON_NEW_CANDLE": False, "HTF_TIMEFRAMES_RAW": ""})
    with patch("app.pipeline.trading_pipeline.get_runtime_settings", AsyncMock(return_value=runtime_settings)):
        await pipeline._execute_pipeline("BTCUSDT", db)

    deepseek.analyze.assert_not_awaited()
    execution_engine.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_position_sync_retries_only_open_symbols_before_warning(settings):
    bot_state = BotState(
        id=1,
        mode="LIVE",
        is_paused=False,
        is_safe_mode=False,
        daily_trade_count=0,
        daily_loss_usd=0.0,
    )
    db = FakeSession(bot_state)

    exchange = Mock()
    exchange.get_all_open_positions_exchange = AsyncMock(
        side_effect=[
            {},
            {"APTUSDT": [{"symbol": "APTUSDT", "size": "10", "side": "Sell"}]},
        ]
    )

    position_manager = Mock()
    notification = Mock()
    notification.notify_position_sync_issue = AsyncMock()

    pipeline = TradingPipeline(
        settings=settings,
        session_factory=None,
        exchange=exchange,
        indicator_svc=Mock(),
        signal_builder=Mock(),
        deepseek=Mock(),
        multi_agent=None,
        validator=Mock(),
        risk_manager=Mock(),
        execution_engine=Mock(),
        position_manager=position_manager,
        notification=notification,
    )

    class _TradeSymbolsResult:
        def scalars(self):
            return self

        def all(self):
            return ["APTUSDT"]

    db.execute = AsyncMock(return_value=_TradeSymbolsResult())
    runtime_settings = settings.model_copy(
        update={"TRADING_PAIRS_RAW": "BTCUSDT,ETHUSDT", "AUTO_PAIR_ALLOWLIST_RAW": "BTCUSDT,ETHUSDT,APTUSDT"}
    )

    with patch("app.pipeline.trading_pipeline.get_runtime_settings", AsyncMock(return_value=runtime_settings)):
        await pipeline._check_position_sync(db, notify=True)

    assert exchange.get_all_open_positions_exchange.await_count == 2
    first_call = exchange.get_all_open_positions_exchange.await_args_list[0]
    second_call = exchange.get_all_open_positions_exchange.await_args_list[1]
    assert set(first_call.kwargs["symbols"]) == {"APTUSDT", "BTCUSDT", "ETHUSDT"}
    assert set(second_call.kwargs["symbols"]) == {"APTUSDT"}
    notification.notify_position_sync_issue.assert_not_awaited()


@pytest.mark.asyncio
async def test_pipeline_can_raise_position_to_exchange_min_notional_with_small_tolerance(
    sample_ohlcv_df, settings
):
    bot_state = BotState(
        id=1,
        mode="LIVE",
        is_paused=False,
        is_safe_mode=False,
        daily_trade_count=0,
        daily_loss_usd=0.0,
    )
    db = FakeSession(bot_state)

    exchange = Mock()
    exchange.fetch_ohlcv = AsyncMock(return_value=sample_ohlcv_df)
    exchange.fetch_ticker = AsyncMock(return_value={"last": 1.3071, "bid": 1.3070, "ask": 1.3072})
    exchange.get_balance = AsyncMock(return_value={"USDT": 80.4612})
    exchange.get_symbol_lot_info = AsyncMock(
        return_value={"qty_step": 0.1, "min_qty": 1.0, "min_notional": 5.0}
    )

    indicator_svc = Mock()
    indicator_svc.calculate.return_value = {
        "rsi": 62.0,
        "ema_9": 1.302,
        "ema_21": 1.298,
        "ema_50": 1.289,
        "macd": 0.01,
        "macd_signal": 0.008,
        "macd_hist": 0.002,
        "atr": 0.02,
        "atr_pct": 1.5,
        "volume_change_pct": 8.0,
        "volume_vs_avg_pct": 15.0,
    }

    signal_builder = Mock()
    signal_builder.build_snapshot.return_value = {
        "indicators": {
            "trend": "strong_uptrend",
            "rsi_zone": "neutral",
            "atr_pct": 1.5,
            "market_regime": "trend",
            "rsi": 62.0,
            "volume_vs_avg_pct": 15.0,
            "ema_9": 1.302,
            "bb_pct": 0.82,
            "stochrsi_k": 70.0,
            "stochrsi_d": 68.0,
        },
        "price": {"spread_pct": 0.02},
        "higher_timeframes": {},
        "recent_candles": [],
        "derivatives": {},
        "news_macro": {},
        "reflection": {},
    }

    deepseek = Mock()
    deepseek.analyze = AsyncMock(
        return_value={
            "parsed": {
                "direction": "BUY",
                "confidence": 0.66,
                "reasoning": "ok",
                "key_factors": ["f1"],
            },
            "raw": "{}",
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "latency_ms": 10,
        }
    )

    validator = Mock()
    validator.validate.return_value = (
        True,
        None,
        {"direction": "BUY", "confidence": 0.66, "reasoning": "ok", "key_factors": ["f1"]},
    )

    risk_manager = Mock()
    risk_manager.evaluate = AsyncMock(
        return_value=SimpleNamespace(
            approved=True,
            reject_reason=None,
            checks={
                "capital_allocation": {
                    "value": 0.0265,
                    "max_notional_by_margin_usd": 4.27,
                    "max_notional_by_risk_usd": 35.97,
                    "margin_used_usd": 2.14,
                    "notional_usd": 4.18,
                }
            },
            cooldown_minutes=settings.COOLDOWN_MINUTES,
            side="BUY",
            entry_price=1.3071,
            stop_loss=1.2902,
            take_profit=1.3410,
            position_size_usd=4.18,
            position_size_base=3.2,
            leverage=2.0,
            margin_used_usd=2.14,
            risk_amount_usd=0.47,
        )
    )

    execution_engine = Mock()
    execution_engine.execute = AsyncMock(
        return_value={"order_id": "123", "avg_price": 1.3071, "qty": 3.9}
    )

    position_manager = Mock()
    position_manager.get_open_positions = AsyncMock(return_value=[])
    position_manager.count_open_positions = AsyncMock(return_value=0)
    position_manager.record_open_position = AsyncMock()

    notification = Mock()
    notification.notify_signal = AsyncMock()
    notification.notify_risk_blocked = AsyncMock()
    notification.notify_trade_opened = AsyncMock()

    pipeline = TradingPipeline(
        settings=settings,
        session_factory=None,
        exchange=exchange,
        indicator_svc=indicator_svc,
        signal_builder=signal_builder,
        deepseek=deepseek,
        multi_agent=None,
        validator=validator,
        risk_manager=risk_manager,
        execution_engine=execution_engine,
        position_manager=position_manager,
        notification=notification,
    )

    runtime_settings = settings.model_copy(update={"LLM_ONLY_ON_NEW_CANDLE": False, "HTF_TIMEFRAMES_RAW": ""})

    with patch("app.pipeline.trading_pipeline.get_runtime_settings", AsyncMock(return_value=runtime_settings)):
        with patch("app.pipeline.trading_pipeline.set_cooldown", AsyncMock()):
            await pipeline._execute_pipeline("NEARUSDT", db)

    decision = next(obj for obj in db.added if obj.__class__.__name__ == "TradeDecision")
    assert decision.action == DecisionAction.EXECUTE.value
    assert decision.risk_checks["exchange_min_notional"]["passed"] is True
    assert decision.position_size_usd >= 5.0
    execution_engine.execute.assert_awaited_once()
    notification.notify_risk_blocked.assert_not_awaited()
