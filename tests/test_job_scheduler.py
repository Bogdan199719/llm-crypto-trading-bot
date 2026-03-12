from unittest.mock import AsyncMock, Mock

from app.scheduler.job_scheduler import JobScheduler


def test_reload_trading_jobs_removes_market_universe_refresh_when_disabled(settings):
    pipeline = Mock()
    pipeline.run_for_symbol = AsyncMock()
    pipeline.check_sl_tp = AsyncMock()
    pipeline.heartbeat = AsyncMock()
    pipeline.daily_reset = AsyncMock()
    pipeline.db_cleanup = AsyncMock()

    enabled = settings.model_copy(update={"AUTO_PAIR_SELECTION": True, "AUTO_PAIR_REFRESH_MINUTES": 240})
    scheduler = JobScheduler(pipeline, enabled, refresh_pairs_job=AsyncMock())
    scheduler.setup()
    assert scheduler._scheduler.get_job("market_universe_refresh") is not None
    assert scheduler._scheduler.get_job("bootstrap_trade_BTCUSDT") is not None
    assert scheduler._scheduler.get_job("trade_BTCUSDT") is not None

    disabled = enabled.model_copy(update={"AUTO_PAIR_SELECTION": False})
    scheduler.reload_trading_jobs(disabled)

    assert scheduler._scheduler.get_job("market_universe_refresh") is None
    assert scheduler._scheduler.get_job("bootstrap_trade_BTCUSDT") is not None
    scheduler.shutdown()
