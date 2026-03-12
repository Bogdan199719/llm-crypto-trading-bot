"""
APScheduler setup with AsyncIOScheduler.
Runs in the same asyncio event loop as FastAPI.
Each symbol gets its own trading job, staggered to avoid burst API calls.
"""
import asyncio
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.config import Settings
from app.pipeline.trading_pipeline import TradingPipeline
from app.utils.logging_config import get_logger

logger = get_logger(__name__)


class JobScheduler:
    def __init__(self, pipeline: TradingPipeline, settings: Settings, refresh_pairs_job=None):
        self._pipeline = pipeline
        self._settings = settings
        self._refresh_pairs_job = refresh_pairs_job
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        self._scheduler = (
            AsyncIOScheduler(timezone="UTC", event_loop=loop)
            if loop is not None
            else AsyncIOScheduler(timezone="UTC")
        )

    def setup(self) -> None:
        self._register_trading_jobs()
        self._register_system_jobs()
        logger.info(
            "scheduler_configured",
            jobs=len(self._scheduler.get_jobs()),
            symbols=self._settings.TRADING_PAIRS,
        )

    def _register_trading_jobs(self) -> None:
        interval_minutes = self._settings.SCHEDULE_INTERVAL_MINUTES
        for i, symbol in enumerate(self._settings.TRADING_PAIRS):
            bootstrap_run = datetime.now(timezone.utc) + timedelta(seconds=8 + 12 * i)
            interval_start = datetime.now(timezone.utc) + timedelta(seconds=30 + 20 * i)
            self._scheduler.add_job(
                self._pipeline.run_for_symbol,
                trigger=DateTrigger(run_date=bootstrap_run),
                args=[symbol],
                id=f"bootstrap_trade_{symbol}",
                name=f"Bootstrap pipeline: {symbol}",
                max_instances=1,
                misfire_grace_time=30,
                replace_existing=True,
            )
            self._scheduler.add_job(
                self._pipeline.run_for_symbol,
                trigger=IntervalTrigger(minutes=interval_minutes),
                args=[symbol],
                id=f"trade_{symbol}",
                name=f"Trading pipeline: {symbol}",
                start_date=interval_start,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=60,
                replace_existing=True,
            )
            logger.info(
                "job_registered",
                symbol=symbol,
                interval_minutes=interval_minutes,
                bootstrap_start=bootstrap_run.isoformat(),
                start=interval_start.isoformat(),
            )

    def _register_system_jobs(self) -> None:
        self._scheduler.add_job(
            self._pipeline.check_sl_tp,
            trigger=IntervalTrigger(seconds=60),
            id="sl_tp_monitor",
            name="SL/TP monitor",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=30,
            replace_existing=True,
        )
        self._scheduler.add_job(
            self._pipeline.heartbeat,
            trigger=IntervalTrigger(minutes=5),
            id="heartbeat",
            name="Heartbeat",
            max_instances=1,
            replace_existing=True,
        )
        self._scheduler.add_job(
            self._pipeline.daily_reset,
            trigger=CronTrigger(hour=0, minute=0, timezone="UTC"),
            id="daily_reset",
            name="Daily counter reset",
            max_instances=1,
            replace_existing=True,
        )
        self._scheduler.add_job(
            self._pipeline.db_cleanup,
            trigger=CronTrigger(hour=3, minute=0, timezone="UTC"),
            id="db_cleanup",
            name="DB retention cleanup",
            max_instances=1,
            replace_existing=True,
        )
        self._sync_market_universe_job()

    def _sync_market_universe_job(self) -> None:
        refresh_job_id = "market_universe_refresh"
        existing = self._scheduler.get_job(refresh_job_id)

        if not self._refresh_pairs_job or not self._settings.AUTO_PAIR_SELECTION:
            if existing:
                self._scheduler.remove_job(refresh_job_id)
                logger.info("market_universe_refresh_removed")
            return

        self._scheduler.add_job(
            self._refresh_pairs_job,
            trigger=IntervalTrigger(minutes=self._settings.AUTO_PAIR_REFRESH_MINUTES),
            id=refresh_job_id,
            name="Market universe refresh",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
            replace_existing=True,
        )
        logger.info(
            "market_universe_refresh_synced",
            interval_minutes=self._settings.AUTO_PAIR_REFRESH_MINUTES,
        )

    def reload_trading_jobs(self, settings: Settings) -> None:
        self._settings = settings
        for job in list(self._scheduler.get_jobs()):
            if job.id.startswith("trade_") or job.id.startswith("bootstrap_trade_"):
                self._scheduler.remove_job(job.id)
        self._register_trading_jobs()
        self._sync_market_universe_job()
        logger.info(
            "trading_jobs_reloaded",
            symbols=self._settings.TRADING_PAIRS,
            interval_minutes=self._settings.SCHEDULE_INTERVAL_MINUTES,
        )

    def start(self) -> None:
        self._scheduler.start()
        logger.info("scheduler_started")

    def shutdown(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
            logger.info("scheduler_stopped")

    def pause_trading(self) -> None:
        for symbol in self._settings.TRADING_PAIRS:
            job = self._scheduler.get_job(f"trade_{symbol}")
            if job:
                job.pause()
        logger.info("trading_jobs_paused")

    def resume_trading(self) -> None:
        for symbol in self._settings.TRADING_PAIRS:
            job = self._scheduler.get_job(f"trade_{symbol}")
            if job:
                job.resume()
        logger.info("trading_jobs_resumed")

    def get_job_status(self) -> list[dict]:
        jobs = []
        for job in self._scheduler.get_jobs():
            jobs.append(
                {
                    "id": job.id,
                    "name": job.name,
                    "next_run": job.next_run_time.isoformat() if job.next_run_time else None,
                    "paused": job.next_run_time is None,
                }
            )
        return jobs
