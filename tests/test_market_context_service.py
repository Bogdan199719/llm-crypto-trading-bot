import pytest

from app.services.market_context_service import MarketContextService


@pytest.mark.asyncio
async def test_derivatives_context_includes_flat_and_nested_metrics(settings, monkeypatch):
    service = MarketContextService(settings)

    async def fake_fetch(path: str, params: dict[str, str]) -> dict:
        responses = {
            "/v5/market/open-interest": {"result": {"list": [{"openInterest": "110"}, {"openInterest": "100"}]}},
            "/v5/market/funding/history": {"result": {"list": [{"fundingRate": "0.0001"}]}},
            "/v5/market/account-ratio": {"result": {"list": [{"buyRatio": "0.62", "sellRatio": "0.38"}]}},
            "/v5/market/premium-index-price-kline": {"result": {"list": [[0, 0, 0, 0, "5"]]}},
            "/v5/market/tickers": {
                "result": {"list": [{"markPrice": "100", "indexPrice": "99", "lastPrice": "100.5"}]}
            },
            "/v5/market/orderbook": {
                "result": {
                    "b": [["99.9", "10"], ["99.8", "8"]],
                    "a": [["100.1", "5"], ["100.2", "4"]],
                }
            },
            "/v5/market/recent-trade": {
                "result": {
                    "list": [
                        {"side": "Buy", "size": "6", "price": "100"},
                        {"side": "Buy", "size": "4", "price": "100"},
                        {"side": "Sell", "size": "2", "price": "100"},
                    ]
                }
            },
        }
        return responses[path]

    monkeypatch.setattr(service, "_fetch_json_async", fake_fetch)

    context = await service.get_derivatives_context("BTCUSDT")

    assert context["oi_change_5m_pct"] == 10.0
    assert context["crowd_buy_ratio"] == 0.62
    assert context["funding_rate"] == 0.0001
    assert context["basis_pct"] > 0
    assert context["orderbook_imbalance_top5"] > 0
    assert context["taker_flow_imbalance"] > 0
    assert context["open_interest"]["change_pct_5m"] == 10.0
    assert context["trade_flow"]["buy_ratio"] > context["trade_flow"]["sell_ratio"]
