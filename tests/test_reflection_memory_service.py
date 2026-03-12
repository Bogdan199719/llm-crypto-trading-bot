from datetime import datetime, timezone

import pytest

from app.models.trade import Trade
from app.models.trade_feedback import TradeFeedback
from app.services.reflection_memory_service import ReflectionMemoryService


class _ScalarRows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _ScalarRows(self._rows)


class _Db:
    def __init__(self, trades, feedback):
        self._trades = trades
        self._feedback = feedback
        self._calls = 0

    async def execute(self, _query):
        self._calls += 1
        if self._calls == 1:
            return _Result(self._trades)
        return _Result(self._feedback)


@pytest.mark.asyncio
async def test_reflection_memory_includes_feedback_summary():
    trade = Trade()
    trade.symbol = "ADAUSDT"
    trade.side = "SELL"
    trade.status = "SL_HIT"
    trade.pnl_usd = -0.1
    trade.opened_at = datetime.now(timezone.utc)
    trade.exit_price = 1.0
    trade.entry_price = 1.1

    feedback = TradeFeedback()
    feedback.symbol = "ADAUSDT"
    feedback.outcome_label = "noise_stop"
    feedback.summary = "Слишком тесный стоп."
    feedback.status = "SL_HIT"

    service = ReflectionMemoryService()
    context = await service.build_context(_Db([trade], [feedback]), "ADAUSDT")

    assert context["feedback_counts"]["noise_stop"] == 1
    assert "noise_stop=1" in context["feedback_summary"]
    assert context["feedback_examples"][0]["summary"] == "Слишком тесный стоп."
