from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from app.models.order import Order
from app.models.position import Position
from app.models.trade import Trade
from app.services.position_manager import PositionManager
from unittest.mock import patch


def make_position(side: str = "BUY", entry: float = 100.0, stop: float = 98.0, take_profit: float = 104.0) -> Position:
    pos = Position()
    pos.symbol = "BTCUSDT"
    pos.side = side
    pos.entry_price = entry
    pos.current_price = entry
    pos.qty = 1.0
    pos.unrealized_pnl = 0.0
    pos.unrealized_pnl_pct = 0.0
    pos.stop_loss = stop
    pos.take_profit = take_profit
    pos.is_open = True
    pos.mode = "DRY_RUN"
    return pos


def test_break_even_stop_moves_buy_position(settings):
    manager = PositionManager()
    pos = make_position(side="BUY", entry=100.0, stop=98.0, take_profit=104.0)
    trade = Trade()
    trade.opened_at = datetime.now(timezone.utc) - timedelta(minutes=25)

    candidate = manager._break_even_stop(pos, price=103.6, settings=settings, trade=trade)

    assert candidate == 100.3


def test_break_even_stop_does_not_move_before_trigger(settings):
    manager = PositionManager()
    pos = make_position(side="BUY", entry=100.0, stop=98.0, take_profit=104.0)

    candidate = manager._break_even_stop(pos, price=101.5, settings=settings)

    assert candidate is None


def test_break_even_stop_moves_sell_position(settings):
    manager = PositionManager()
    pos = make_position(side="SELL", entry=100.0, stop=102.0, take_profit=96.0)
    trade = Trade()
    trade.opened_at = datetime.now(timezone.utc) - timedelta(minutes=25)

    candidate = manager._break_even_stop(pos, price=96.2, settings=settings, trade=trade)

    assert candidate == 99.7


def test_trend_runner_stop_locks_partial_profit(settings):
    manager = PositionManager()
    pos = make_position(side="BUY", entry=100.0, stop=98.0, take_profit=106.4)
    trade = Trade()
    trade.entry_context = {"trade_profile": "trend_runner"}

    candidate = manager._managed_stop(pos, price=106.0, settings=settings, trade=trade)

    assert candidate == 101.1


def test_tight_trend_runner_stop_waits_longer_before_break_even(settings):
    manager = PositionManager()
    pos = make_position(side="SELL", entry=100.0, stop=102.0, take_profit=93.6)
    trade = Trade()
    trade.entry_context = {
        "trade_profile": "trend_runner",
        "stop_distance_pct": 0.45,
        "spread_pct": 0.04,
    }

    candidate = manager._managed_stop(pos, price=96.2, settings=settings, trade=trade)

    assert candidate is None


def test_trend_runner_stop_trails_after_two_r(settings):
    manager = PositionManager()
    pos = make_position(side="SELL", entry=100.0, stop=102.0, take_profit=93.6)
    trade = Trade()
    trade.entry_context = {"trade_profile": "trend_runner"}

    candidate = manager._managed_stop(pos, price=91.8, settings=settings, trade=trade)

    assert candidate == 96.4


def test_strong_trend_delays_break_even_until_hold_time(settings):
    manager = PositionManager()
    pos = make_position(side="BUY", entry=100.0, stop=98.0, take_profit=104.0)
    trade = Trade()
    trade.opened_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    trade.entry_context = {
        "trade_profile": "standard",
        "trend": "strong_uptrend",
        "adx": 29.0,
        "ema_stack_spread_pct": 0.3,
        "volume_vs_avg_pct": 20.0,
        "htf_alignment": {"1h": {"trend": "strong_uptrend"}, "4h": {"trend": "strong_uptrend"}},
    }

    candidate = manager._managed_stop(pos, price=102.7, settings=settings, trade=trade)

    assert candidate is None


def test_tight_standard_stop_delays_break_even_even_after_one_r(settings):
    manager = PositionManager()
    pos = make_position(side="BUY", entry=100.0, stop=98.0, take_profit=104.0)
    trade = Trade()
    trade.opened_at = datetime.now(timezone.utc) - timedelta(minutes=30)
    trade.entry_context = {
        "trade_profile": "standard",
        "stop_distance_pct": 0.5,
        "spread_pct": 0.04,
    }

    candidate = manager._managed_stop(pos, price=102.2, settings=settings, trade=trade)

    assert candidate is None


def test_noise_stop_history_delays_break_even_even_more(settings):
    manager = PositionManager()
    pos = make_position(side="BUY", entry=100.0, stop=98.0, take_profit=104.0)
    trade = Trade()
    trade.opened_at = datetime.now(timezone.utc) - timedelta(minutes=28)
    trade.entry_context = {
        "trade_profile": "standard",
        "reflection": {"feedback_counts": {"noise_stop": 2}},
    }

    candidate = manager._managed_stop(pos, price=103.8, settings=settings, trade=trade)

    assert candidate is None


class _CloseDb:
    def __init__(self, trade: Trade, entry_order: Order):
        self.trade = trade
        self.entry_order = entry_order
        self.added = []
        self._feedback_rows = []

    async def get(self, model, pk):
        if model is Trade:
            return self.trade
        if model is Order:
            return self.entry_order
        return None

    async def execute(self, _query):
        class _Scalar:
            def __init__(self, rows):
                self._rows = rows

            def scalar_one_or_none(self):
                return self._rows[0] if self._rows else None

        class _Result:
            def __init__(self, rows):
                self._rows = rows

            def scalar_one_or_none(self):
                return self._rows[0] if self._rows else None

        return _Result(self._feedback_rows)

    def add(self, obj):
        self.added.append(obj)
        if obj.__class__.__name__ == "TradeFeedback":
            self._feedback_rows.append(obj)

    async def flush(self):
        return None


class _PositionsResult:
    def __init__(self, positions):
        self._positions = positions

    def scalars(self):
        return self

    def all(self):
        return self._positions


class _UpdateDb:
    def __init__(self, positions, trades):
        self._positions = positions
        self._trades = trades
        self.committed = False

    async def execute(self, _query):
        return _PositionsResult(self._positions)

    async def get(self, model, pk):
        return self._trades.get(pk)

    async def commit(self):
        self.committed = True


@pytest.mark.asyncio
async def test_close_position_reconciles_when_exchange_already_closed():
    manager = PositionManager()
    pos = make_position(side="SELL", entry=100.0, stop=102.0, take_profit=96.0)
    pos.trade_id = 11
    pos.mode = "LIVE"

    trade = Trade()
    trade.id = 11
    trade.side = "SELL"
    trade.entry_price = 100.0
    trade.qty = 1.0
    trade.remaining_qty = 1.0
    trade.realized_pnl_usd = 0.0
    trade.entry_order_id = 21

    entry_order = Order()
    entry_order.id = 21
    entry_order.decision_id = 31

    db = _CloseDb(trade, entry_order)
    exchange = Mock()
    exchange.close_position_market = AsyncMock(side_effect=RuntimeError("current position is zero"))
    exchange.is_position_absent_error = Mock(return_value=True)

    exit_price = await manager._close_position(
        db=db,
        pos=pos,
        exit_price=99.0,
        reason="SL_HIT",
        exchange=exchange,
        use_testnet=False,
    )

    assert exit_price == 99.0
    assert pos.is_open is False
    assert trade.status == "SL_HIT"
    assert trade.exit_order_id is None
    assert trade.pnl_usd == 1.0


@pytest.mark.asyncio
async def test_update_positions_continues_when_one_position_processing_fails(settings):
    manager = PositionManager()
    broken = make_position(side="BUY", entry=100.0, stop=98.0, take_profit=104.0)
    broken.trade_id = 1
    healthy = make_position(side="SELL", entry=100.0, stop=102.0, take_profit=96.0)
    healthy.trade_id = 2

    broken_trade = Trade()
    broken_trade.id = 1
    healthy_trade = Trade()
    healthy_trade.id = 2

    db = _UpdateDb([broken, healthy], {1: broken_trade, 2: healthy_trade})
    exchange = Mock()

    manager._maybe_apply_position_review = AsyncMock(side_effect=[RuntimeError("boom"), None])
    manager._maybe_move_stop_to_break_even = AsyncMock(return_value=False)
    manager._close_position = AsyncMock(return_value=95.0)

    with patch("app.services.position_manager.record_trade_close", AsyncMock(return_value={})):
        events = await manager.update_positions(
            db=db,
            current_prices={"BTCUSDT": 95.0},
            settings=settings,
            exchange=exchange,
            use_testnet=False,
        )

    assert len(events) == 1
    assert events[0]["trade_id"] == 2
    assert db.committed is True
