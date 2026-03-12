"""Telegram bot factory and registration of handlers."""
from telegram import BotCommand
from telegram.ext import Application, ApplicationBuilder, CallbackQueryHandler, CommandHandler

from app.config import Settings
from app.services.exchange_service import ExchangeService
from app.telegram.handlers.control_handlers import (
    cmd_disable_live,
    cmd_enable_live,
    cmd_logs,
    cmd_pause,
    cmd_reload_config,
    cmd_resume,
    cmd_safe_mode,
)
from app.telegram.handlers.info_handlers import (
    cmd_balance,
    cmd_help,
    cmd_health,
    cmd_mode,
    cmd_start,
    cmd_status,
    handle_inline_callback,
)
from app.telegram.handlers.signal_handlers import cmd_last_signals
from app.telegram.handlers.trade_handlers import cmd_last_trades, cmd_orders, cmd_pnl, cmd_positions
from app.utils.logging_config import get_logger

logger = get_logger(__name__)


async def _register_bot_commands(app: Application) -> None:
    await app.bot.set_my_commands(
        [
            BotCommand("status", "Главная панель управления"),
            BotCommand("balance", "Показать баланс"),
            BotCommand("positions", "Открытые позиции"),
            BotCommand("pnl", "Итог по прибыли и убытку"),
            BotCommand("pause", "Поставить торговлю на паузу"),
            BotCommand("resume", "Снять паузу"),
            BotCommand("safe_mode", "Включить защитный режим"),
            BotCommand("enable_live", "Включить LIVE-торговлю"),
            BotCommand("disable_live", "Вернуться в безопасный режим"),
            BotCommand("logs", "Последние ошибки"),
            BotCommand("help", "Краткая справка"),
        ]
    )


def create_telegram_app(settings: Settings, exchange: ExchangeService) -> Application | None:
    if not settings.TELEGRAM_BOT_TOKEN:
        logger.warning("telegram_bot_token_missing_bot_disabled")
        return None

    app = ApplicationBuilder().token(settings.TELEGRAM_BOT_TOKEN).post_init(_register_bot_commands).build()
    app.bot_data["exchange"] = exchange

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("health", cmd_health))
    app.add_handler(CommandHandler("balance", cmd_balance))
    app.add_handler(CommandHandler("mode", cmd_mode))

    app.add_handler(CommandHandler("positions", cmd_positions))
    app.add_handler(CommandHandler("orders", cmd_orders))
    app.add_handler(CommandHandler("last_trades", cmd_last_trades))
    app.add_handler(CommandHandler("last_signals", cmd_last_signals))
    app.add_handler(CommandHandler("pnl", cmd_pnl))

    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("safe_mode", cmd_safe_mode))
    app.add_handler(CommandHandler("enable_live", cmd_enable_live))
    app.add_handler(CommandHandler("disable_live", cmd_disable_live))
    app.add_handler(CommandHandler("reload_config", cmd_reload_config))
    app.add_handler(CommandHandler("logs", cmd_logs))

    app.add_handler(CallbackQueryHandler(handle_inline_callback))

    logger.info("telegram_bot_configured")
    return app
