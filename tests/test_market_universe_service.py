import pytest
from unittest.mock import AsyncMock

from app.services.market_universe_service import MarketUniverseService
from app.utils.enums import TradingMode


class _FakeExchange:
    def _safe_float(self, value):
        return float(value or 0.0)

    async def load_markets(self, use_testnet=False):
        return {
            "BTC/USDT:USDT": {"active": True, "contract": True, "linear": True, "quote": "USDT", "id": "BTCUSDT"},
            "DOGE/USDT:USDT": {"active": True, "contract": True, "linear": True, "quote": "USDT", "id": "DOGEUSDT"},
            "XRP/USDT:USDT": {"active": True, "contract": True, "linear": True, "quote": "USDT", "id": "XRPUSDT"},
            "ADA/USDT:USDT": {"active": True, "contract": True, "linear": True, "quote": "USDT", "id": "ADAUSDT"},
        }

    async def fetch_all_tickers(self, use_testnet=False):
        return {
            "BTC/USDT:USDT": {"last": 70000, "bid": 69990, "ask": 70010, "high": 71000, "low": 68000, "quoteVolume": 5_000_000_000, "percentage": 2.0},
            "DOGE/USDT:USDT": {"last": 0.2, "bid": 0.1998, "ask": 0.2002, "high": 0.21, "low": 0.19, "quoteVolume": 800_000_000, "percentage": 3.0},
            "XRP/USDT:USDT": {"last": 2.3, "bid": 2.299, "ask": 2.301, "high": 2.4, "low": 2.2, "quoteVolume": 1_200_000_000, "percentage": 1.0},
            "ADA/USDT:USDT": {"last": 0.8, "bid": 0.7995, "ask": 0.8005, "high": 0.82, "low": 0.76, "quoteVolume": 900_000_000, "percentage": 1.5},
        }

    def compute_spread_pct(self, last, bid, ask):
        return ((ask - bid) / last) * 100 if last else 999.0

    def compute_range_pct(self, last, high, low):
        return ((high - low) / last) * 100 if last else 0.0

    def compute_candidate_score(self, volume_usd, range_pct, change_pct, spread_pct):
        return float(volume_usd / 1_000_000)

    async def get_symbol_lot_info(self, symbol, use_testnet=False):
        if symbol == "BTCUSDT":
            return {"min_notional": 100.0, "min_qty": 0.001}
        if symbol == "DOGEUSDT":
            return {"min_notional": 5.0, "min_qty": 1.0}
        if symbol == "ADAUSDT":
            return {"min_notional": 5.0, "min_qty": 1.0}
        return {"min_notional": 5.0, "min_qty": 1.0}

    async def get_balance(self, mode, dry_run_balance, use_testnet=False):
        return {"USDT": 80.0}


@pytest.mark.asyncio
async def test_market_universe_prefers_executable_pairs_for_small_balance(settings):
    settings = settings.model_copy(
        update={
            "AUTO_PAIR_SELECTION": True,
            "AUTO_PAIR_COUNT": 5,
            "AUTO_PAIR_ALLOWLIST_RAW": "BTCUSDT,DOGEUSDT,XRPUSDT",
            "AUTO_PAIR_MIN_EXECUTION_HEADROOM": 1.1,
        }
    )
    service = MarketUniverseService(_FakeExchange())

    selected = await service.select_pairs(settings, TradingMode.LIVE.value, balance_usdt=80.0)

    assert [item.symbol for item in selected] == ["XRPUSDT", "DOGEUSDT"]
    assert all(item.execution_headroom >= 1.1 for item in selected)


@pytest.mark.asyncio
async def test_market_universe_expands_with_balance(settings):
    settings = settings.model_copy(
        update={
            "AUTO_PAIR_SELECTION": True,
            "AUTO_PAIR_COUNT": 5,
            "AUTO_PAIR_ALLOWLIST_RAW": "BTCUSDT,DOGEUSDT,XRPUSDT",
            "AUTO_PAIR_MIN_EXECUTION_HEADROOM": 1.1,
        }
    )
    service = MarketUniverseService(_FakeExchange())

    selected = await service.select_pairs(settings, TradingMode.LIVE.value, balance_usdt=1500.0)

    assert "BTCUSDT" in [item.symbol for item in selected]


@pytest.mark.asyncio
async def test_refresh_runtime_pairs_penalizes_bad_symbol_history(settings):
    settings = settings.model_copy(
        update={
            "AUTO_PAIR_SELECTION": True,
            "AUTO_PAIR_COUNT": 2,
            "AUTO_PAIR_ALLOWLIST_RAW": "BTCUSDT,DOGEUSDT,XRPUSDT,ADAUSDT",
            "AUTO_PAIR_MIN_EXECUTION_HEADROOM": 1.1,
        }
    )
    service = MarketUniverseService(_FakeExchange())
    service._performance_bonus = AsyncMock(side_effect=lambda db, symbol: {"XRPUSDT": -500.0, "DOGEUSDT": 3.0, "ADAUSDT": 2.0}.get(symbol, 0.0))

    class _FakeBotState:
        mode = TradingMode.LIVE.value

    class _FakeDB:
        async def get(self, model, pk):
            return _FakeBotState()

        async def commit(self):
            return None

    db = _FakeDB()

    from app.services import market_universe_service as mus

    original_get_runtime_settings = mus.get_runtime_settings
    original_set_override = mus.set_override

    async def fake_get_runtime_settings(_db):
        return settings

    captured = {}

    async def fake_set_override(_db, key, value, set_by, description=None):
        captured[key] = value

    mus.get_runtime_settings = fake_get_runtime_settings
    mus.set_override = fake_set_override
    try:
        refreshed, selected = await service.refresh_runtime_pairs(db, actor="test")
    finally:
        mus.get_runtime_settings = original_get_runtime_settings
        mus.set_override = original_set_override

    assert "DOGEUSDT" in selected
    assert "ADAUSDT" in selected
    assert "XRPUSDT" not in selected
    assert captured["TRADING_PAIRS_RAW"] == ",".join(selected)
