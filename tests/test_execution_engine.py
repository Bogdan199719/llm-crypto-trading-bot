from unittest.mock import AsyncMock, Mock

import pytest

from app.models.trade_decision import TradeDecision
from app.services.execution_engine import ExecutionEngine
from app.utils.enums import TradingMode
from app.utils.exceptions import ExecutionError


class _ExecutionDb:
    def __init__(self):
        self.added = []
        self._next_id = 1

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                setattr(obj, "id", self._next_id)
                self._next_id += 1


@pytest.mark.asyncio
async def test_live_execute_closes_position_if_exchange_stop_setup_fails():
    engine = ExecutionEngine()
    db = _ExecutionDb()
    exchange = Mock()
    exchange.set_leverage = AsyncMock(return_value={"result": {"status": "ok"}})
    exchange.place_market_order = AsyncMock(
        return_value={"result": {"orderId": "abc", "avgPrice": "100.0", "qty": "2.0"}}
    )
    exchange.set_trading_stop = AsyncMock(side_effect=RuntimeError("stop rejected"))
    exchange.close_position_market = AsyncMock(return_value={"result": {"orderId": "close-1"}})

    decision = TradeDecision(
        id=1,
        symbol="BTCUSDT",
        side="BUY",
        entry_price=100.0,
        stop_loss=98.0,
        take_profit=104.0,
        position_size_base=2.0,
        position_size_usd=200.0,
        risk_checks={},
    )

    with pytest.raises(ExecutionError, match="Protective stop placement failed"):
        await engine.execute(
            decision=decision,
            mode=TradingMode.LIVE,
            exchange=exchange,
            db=db,
            use_testnet=False,
            leverage=2.0,
        )

    exchange.close_position_market.assert_awaited_once_with(
        symbol="BTCUSDT",
        side="BUY",
        qty=2.0,
        use_testnet=False,
    )
    assert not any(obj.__class__.__name__ == "Trade" for obj in db.added)
    assert not any(obj.__class__.__name__ == "Position" for obj in db.added)
