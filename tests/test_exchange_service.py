from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.exchange_service import ExchangeService


def _make_service() -> ExchangeService:
    service = ExchangeService.__new__(ExchangeService)
    service._settings = SimpleNamespace(BYBIT_TESTNET=False)
    service._ccxt_exchange = object()
    service._pybit = object()
    service._current_testnet = False
    service._ensure_runtime = lambda use_testnet=None: None
    return service


@pytest.mark.asyncio
async def test_get_all_open_positions_exchange_falls_back_to_symbol_probe():
    service = _make_service()
    responses = [
        {"result": {"list": [], "nextPageCursor": ""}},
        {"result": {"list": [{"symbol": "AAVEUSDT", "size": "1", "side": "Sell"}]}},
    ]

    async def fake_fetch_positions_raw(**params):
        return responses.pop(0)

    service._fetch_positions_raw = fake_fetch_positions_raw

    result = await service.get_all_open_positions_exchange(symbols=["AAVEUSDT"], use_testnet=False)

    assert "AAVEUSDT" in result
    assert result["AAVEUSDT"][0]["size"] == "1"


@pytest.mark.asyncio
async def test_get_all_open_positions_exchange_recovers_after_batch_error():
    service = _make_service()

    async def fake_fetch_positions_raw(**params):
        if "settleCoin" in params:
            raise RuntimeError("temporary batch failure")
        return {"result": {"list": [{"symbol": "AAVEUSDT", "size": "2", "side": "Sell"}]}}

    service._fetch_positions_raw = fake_fetch_positions_raw

    result = await service.get_all_open_positions_exchange(symbols=["AAVEUSDT"], use_testnet=False)

    assert result["AAVEUSDT"][0]["size"] == "2"
