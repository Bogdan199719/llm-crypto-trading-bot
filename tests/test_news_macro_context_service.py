from app.services.news_macro_context_service import NewsMacroContextService


def test_news_cache_reuses_recent_payload(settings, monkeypatch):
    service = NewsMacroContextService(settings.model_copy(update={"NEWSAPI_API_KEY": ""}))
    calls = {"count": 0}

    def fake_news(symbol: str) -> dict:
        calls["count"] += 1
        return {"status": "ok", "symbol": symbol, "bias": "neutral"}

    monkeypatch.setattr(service, "_fetch_rss_news", fake_news)

    first = service._fetch_news("BTCUSDT")
    second = service._fetch_news("BTCUSDT")

    assert first == second
    assert calls["count"] == 1


def test_brave_news_preferred_when_key_present(settings, monkeypatch):
    service = NewsMacroContextService(
        settings.model_copy(update={"BRAVE_SEARCH_API_KEY": "brave-test", "NEWSAPI_API_KEY": ""})
    )

    monkeypatch.setattr(
        service,
        "_fetch_brave_news",
        lambda symbol: {"status": "ok", "source": "brave_search", "symbol": symbol},
    )

    result = service._fetch_news("BTCUSDT")

    assert result["source"] == "brave_search"
    assert result["symbol"] == "BTCUSDT"


def test_brave_macro_used_without_tradingeconomics_keys(settings, monkeypatch):
    service = NewsMacroContextService(
        settings.model_copy(
            update={
                "BRAVE_SEARCH_API_KEY": "brave-test",
                "TRADING_ECONOMICS_API_KEY": "",
                "TRADING_ECONOMICS_API_SECRET": "",
            }
        )
    )

    monkeypatch.setattr(
        service,
        "_fetch_brave_macro",
        lambda: {"status": "ok", "source": "brave_search", "event_risk": "medium"},
    )

    result = service._fetch_macro()

    assert result["source"] == "brave_search"
    assert result["event_risk"] == "medium"
