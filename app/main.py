"""
FastAPI application entry point.
Manages the lifecycle of:
- Database engine
- Redis client
- Exchange service
- Trading pipeline + APScheduler
- Telegram bot polling
"""
import asyncio
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.router import api_router
from app.config import get_settings
from app.database import close_db_engine, get_session_factory, init_db_engine
from app.models.bot_state import BotState
from app.pipeline.trading_pipeline import TradingPipeline
from app.scheduler.job_scheduler import JobScheduler
from app.services.deepseek_service import DeepSeekService
from app.services.exchange_service import ExchangeService
from app.services.execution_engine import ExecutionEngine
from app.services.indicator_service import IndicatorService
from app.services.market_universe_service import MarketUniverseService
from app.services.market_context_service import MarketContextService
from app.services.multi_agent_decision_service import MultiAgentDecisionService
from app.services.news_macro_context_service import NewsMacroContextService
from app.services.notification_service import NotificationService
from app.services.position_manager import PositionManager
from app.services.position_review_service import PositionReviewService
from app.services.reflection_memory_service import ReflectionMemoryService
from app.services.risk_manager import RiskManager
from app.services.runtime_settings import get_runtime_settings
from app.services.signal_builder import SignalBuilder
from app.services.trade_feedback_service import TradeFeedbackService
from app.services.validator import Validator
from app.telegram.bot import create_telegram_app
from app.utils.logging_config import configure_logging, get_logger
from app.utils.redis_client import close_redis, init_redis
from app.web.router import web_router

# Configure structlog before anything else
configure_logging()
logger = get_logger(__name__)


def _runtime_risk_snapshot(runtime_settings) -> dict[str, float | int | bool | str]:
    return {
        "TRADING_MODE": runtime_settings.TRADING_MODE.value,
        "BYBIT_TESTNET": runtime_settings.BYBIT_TESTNET,
        "AUTO_PAIR_SELECTION": runtime_settings.AUTO_PAIR_SELECTION,
        "ATR_STOP_MULTIPLIER": runtime_settings.ATR_STOP_MULTIPLIER,
        "ATR_TP_MULTIPLIER": runtime_settings.ATR_TP_MULTIPLIER,
        "STOP_STRUCTURE_BUFFER_ATR": runtime_settings.STOP_STRUCTURE_BUFFER_ATR,
        "BREAK_EVEN_TRIGGER_R": runtime_settings.BREAK_EVEN_TRIGGER_R,
        "BREAK_EVEN_OFFSET_R": runtime_settings.BREAK_EVEN_OFFSET_R,
        "BREAK_EVEN_MIN_HOLD_MINUTES": runtime_settings.BREAK_EVEN_MIN_HOLD_MINUTES,
        "TREND_RUNNER_BREAK_EVEN_TRIGGER_R": runtime_settings.TREND_RUNNER_BREAK_EVEN_TRIGGER_R,
        "TREND_RUNNER_BREAK_EVEN_OFFSET_R": runtime_settings.TREND_RUNNER_BREAK_EVEN_OFFSET_R,
        "TREND_RUNNER_TRAIL_TRIGGER_R": runtime_settings.TREND_RUNNER_TRAIL_TRIGGER_R,
        "TREND_RUNNER_TRAIL_LOCK_R": runtime_settings.TREND_RUNNER_TRAIL_LOCK_R,
        "LIVE_MIN_SETUP_SCORE": runtime_settings.LIVE_MIN_SETUP_SCORE,
        "LIVE_MAX_RISK_PER_TRADE_PCT": runtime_settings.LIVE_MAX_RISK_PER_TRADE_PCT,
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown lifecycle manager."""
    settings = get_settings()
    settings.validate_security()
    logger.info("bot_starting", mode=settings.TRADING_MODE.value, config_source="env", config=settings.mask_secrets())

    # ── Initialize infrastructure ──
    init_db_engine(settings.DATABASE_URL)
    await init_redis(settings.REDIS_URL)

    # ── Run Alembic migrations ──
    await _run_migrations()

    # ── Ensure BotState singleton exists ──
    await _ensure_bot_state(settings)

    # ── Initialize services ──
    exchange = ExchangeService(settings)
    market_universe = MarketUniverseService(exchange)
    market_context = MarketContextService(settings)
    news_macro_context = NewsMacroContextService(settings)
    indicator_svc = IndicatorService()
    signal_builder = SignalBuilder(indicator_svc)
    deepseek = DeepSeekService(settings)
    multi_agent = MultiAgentDecisionService(deepseek) if settings.MULTI_AGENT_ENABLED else None
    validator = Validator()
    risk_manager = RiskManager()
    execution_engine = ExecutionEngine()
    position_review = PositionReviewService(deepseek)
    trade_feedback = TradeFeedbackService()
    position_manager = PositionManager(position_review=position_review, trade_feedback=trade_feedback)
    reflection_memory = ReflectionMemoryService()

    # ── Initialize Telegram bot ──
    telegram_app = create_telegram_app(settings, exchange)
    bot = telegram_app.bot if telegram_app else None

    notification = NotificationService(
        bot=bot,
        admin_ids=settings.TELEGRAM_ADMIN_IDS,
    )

    async with get_session_factory()() as db:
        runtime_settings = await get_runtime_settings(db)
        await trade_feedback.backfill_missing_feedback(db)
        await db.commit()
        if runtime_settings.AUTO_PAIR_SELECTION:
            runtime_settings, _ = await market_universe.refresh_runtime_pairs(
                db,
                actor="system:startup",
            )
        logger.info(
            "runtime_settings_loaded",
            mode=runtime_settings.TRADING_MODE.value,
            config_source="runtime_overrides",
            effective=_runtime_risk_snapshot(runtime_settings),
        )

    # ── Initialize trading pipeline ──
    pipeline = TradingPipeline(
        settings=settings,
        session_factory=get_session_factory(),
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
        market_context=market_context,
        news_macro_context=news_macro_context,
        reflection_memory=reflection_memory,
    )

    async def refresh_market_universe() -> None:
        async with get_session_factory()() as db:
            refreshed_settings, selected = await market_universe.refresh_runtime_pairs(
                db,
                actor="system:scheduler",
            )
        scheduler.reload_trading_jobs(refreshed_settings)
        logger.info("market_universe_jobs_reloaded", symbols=selected)

    # ── Start scheduler ──
    scheduler = JobScheduler(pipeline, runtime_settings, refresh_pairs_job=refresh_market_universe)
    scheduler.setup()
    scheduler.start()

    # ── Start Telegram polling (background asyncio task) ──
    telegram_task = None
    if telegram_app:
        await telegram_app.initialize()
        await telegram_app.start()
        telegram_task = asyncio.create_task(
            telegram_app.updater.start_polling(
                drop_pending_updates=True,
                allowed_updates=["message", "callback_query"],
            )
        )
        logger.info("telegram_polling_started")

    # Store references for potential access from endpoints
    app.state.scheduler = scheduler
    app.state.pipeline = pipeline
    app.state.exchange = exchange
    app.state.market_universe = market_universe

    async with get_session_factory()() as db:
        runtime_settings = await get_runtime_settings(db)
        bot_state = await db.get(BotState, 1)
        current_mode = bot_state.mode if bot_state else runtime_settings.TRADING_MODE.value

    await notification.notify_bot_started(
        current_mode, runtime_settings.TRADING_PAIRS
    )
    logger.info("bot_started", mode=current_mode)

    # ── Yield: application is running ──
    yield

    # ── Shutdown ──
    logger.info("bot_stopping")
    await notification.notify_bot_stopped()

    scheduler.shutdown()

    if telegram_app:
        if telegram_task:
            telegram_task.cancel()
        await telegram_app.updater.stop()
        await telegram_app.stop()
        await telegram_app.shutdown()

    await close_redis()
    await close_db_engine()
    logger.info("bot_stopped")


async def _run_migrations() -> None:
    """Run Alembic migrations at startup."""
    import subprocess
    import sys

    project_root = Path(__file__).resolve().parent.parent
    try:
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            capture_output=True,
            text=True,
            cwd=project_root,
        )
        if result.returncode == 0:
            logger.info("migrations_applied", output=result.stdout.strip() or "no changes")
        else:
            stderr = result.stderr[:500]
            logger.error("migration_failed", stderr=stderr)
            raise RuntimeError(f"Database migrations failed: {stderr or 'unknown error'}")
    except Exception as e:
        logger.error("migration_error", error=str(e))
        raise


async def _ensure_bot_state(settings) -> None:
    """Ensure the BotState singleton row (id=1) exists."""
    from app.database import get_session_factory
    from datetime import datetime, timezone

    factory = get_session_factory()
    async with factory() as db:
        bot_state = await db.get(BotState, 1)
        if not bot_state:
            bot_state = BotState(
                id=1,
                mode=settings.TRADING_MODE.value,
                daily_reset_at=datetime.now(timezone.utc),
                last_heartbeat=datetime.now(timezone.utc),
            )
            db.add(bot_state)
            await db.commit()
            logger.info("bot_state_created")
        else:
            bot_state.last_heartbeat = datetime.now(timezone.utc)
            # Sync mode from settings on startup
            if bot_state.mode != settings.TRADING_MODE.value:
                previous_mode = bot_state.mode
                bot_state.mode = settings.TRADING_MODE.value
                logger.info(
                    "bot_mode_synced",
                    db_mode=previous_mode,
                    settings_mode=settings.TRADING_MODE.value,
                )
            await db.commit()
            logger.info("bot_state_loaded", mode=bot_state.mode)


# ── FastAPI application ──

def create_app() -> FastAPI:
    app = FastAPI(
        title="Торговый бот Bybit",
        description="AI-бот с DeepSeek, Telegram-управлением и русской веб-админкой",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
    )

    # CORS — origins from CORS_ORIGINS_RAW env var (defaults to localhost only)
    _settings = get_settings()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type"],
    )

    # Routes
    app.include_router(api_router, prefix="/api")
    app.include_router(web_router, prefix="/web")

    # Static files
    app.mount("/static", StaticFiles(directory="app/static"), name="static")

    # Root redirect
    @app.get("/", include_in_schema=False)
    async def root():
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/web/dashboard")

    return app


app = create_app()
