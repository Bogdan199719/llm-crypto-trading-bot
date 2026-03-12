"""Informational Telegram handlers and inline control buttons."""
from __future__ import annotations

from html import escape
from datetime import datetime, timezone

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import ContextTypes

from app.config import get_settings
from app.database import get_session_factory
from app.models.bot_state import BotState
from app.services.exchange_service import ExchangeService
from app.services.runtime_settings import get_runtime_settings
from app.telegram.auth import admin_only
from app.telegram.handlers.control_handlers import set_pause_state, set_safe_mode, set_trading_mode

HELP_TEXT = """
<b>Команды</b>

/status — главная панель
/balance — баланс
/positions — позиции
/pnl — результат
/pause — пауза
/resume — продолжить
/safe_mode — защита
/enable_live — включить боевой режим
/disable_live — безопасный режим
/logs — ошибки

Полный список команд доступен в меню Telegram по символу <code>/</code>.
"""


def _main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("/status"), KeyboardButton("/balance"), KeyboardButton("/positions")],
        ],
        resize_keyboard=True,
        input_field_placeholder="Откройте /status или выберите команду из меню /",
    )


async def _get_bot_state() -> BotState | None:
    factory = get_session_factory()
    async with factory() as db:
        return await db.get(BotState, 1)


def _reply_target(update: Update):
    return update.message or (update.callback_query.message if update.callback_query else None)


def _status_keyboard(bot_state: BotState | None) -> InlineKeyboardMarkup:
    paused = bot_state.is_paused if bot_state else False
    safe_mode = bot_state.is_safe_mode if bot_state else False
    mode = bot_state.mode if bot_state else "DRY_RUN"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Обзор", callback_data="action:refresh_status"),
                InlineKeyboardButton("Баланс", callback_data="action:balance"),
                InlineKeyboardButton("PnL", callback_data="action:portfolio"),
            ],
            [
                InlineKeyboardButton(
                    "Пауза" if not paused else "Продолжить",
                    callback_data="action:toggle_pause",
                ),
                InlineKeyboardButton(
                    "Защита: вкл" if safe_mode else "Защита: выкл",
                    callback_data="action:toggle_safe",
                ),
            ],
            [
                InlineKeyboardButton(("• " if mode == "DRY_RUN" else "") + "Демо", callback_data="mode:DRY_RUN"),
                InlineKeyboardButton(("• " if mode == "PAPER" else "") + "Тестнет", callback_data="mode:PAPER"),
                InlineKeyboardButton(("• " if mode == "LIVE" else "") + "LIVE", callback_data="mode:LIVE"),
            ],
        ]
    )


def _mode_label(mode: str) -> str:
    return {
        "DRY_RUN": "Демо",
        "PAPER": "Тестнет",
        "LIVE": "LIVE",
    }.get(mode, mode)


def _render_status(bot_state: BotState, heartbeat_age: int, runtime_settings) -> str:
    mode_icon = {"DRY_RUN": "🔵", "PAPER": "🟡", "LIVE": "🔴"}.get(bot_state.mode, "⚪")
    heartbeat_icon = "✅" if heartbeat_age < 300 else "⚠️"
    pause_text = "Да" if bot_state.is_paused else "Нет"
    safe_text = "Да" if bot_state.is_safe_mode else "Нет"
    bybit_env = "Тестнет" if runtime_settings.BYBIT_TESTNET else "Боевой контур"

    return (
        f"{mode_icon} <b>Панель бота</b>\n\n"
        f"Режим: <b>{_mode_label(bot_state.mode)}</b>\n"
        f"Статус: <b>{'На паузе' if bot_state.is_paused else 'Активен'}</b>\n"
        f"Защита: <b>{safe_text}</b>\n"
        f"{heartbeat_icon} Heartbeat: <code>{heartbeat_age} сек</code>\n\n"
        f"Сделок сегодня: <code>{bot_state.daily_trade_count}/{runtime_settings.MAX_TRADES_PER_DAY}</code>\n"
        f"Риск дня: <code>{bot_state.daily_loss_usd:.2f} USDT</code>\n"
        f"Пары: <code>{', '.join(runtime_settings.TRADING_PAIRS)}</code>\n"
        f"Контур: <code>{bybit_env}</code>"
    )


@admin_only
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    bot_state = await _get_bot_state()
    factory = get_session_factory()
    async with factory() as db:
        runtime_settings = await get_runtime_settings(db)
    mode = bot_state.mode if bot_state else runtime_settings.TRADING_MODE.value
    await update.message.reply_text(
        "👋 <b>Bybit Bot</b>\n\n"
        f"Режим: <code>{_mode_label(mode)}</code>\n"
        f"Пары: <code>{', '.join(runtime_settings.TRADING_PAIRS)}</code>\n\n"
        "Откройте /status для главной панели.\nКоманды доступны в меню Telegram по символу /.",
        parse_mode="HTML",
        reply_markup=_main_menu(),
    )


@admin_only
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(HELP_TEXT, parse_mode="HTML", reply_markup=_main_menu())


@admin_only
async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    factory = get_session_factory()
    async with factory() as db:
        bot_state = await db.get(BotState, 1)
        runtime_settings = await get_runtime_settings(db)

    if not bot_state:
        await update.message.reply_text("❌ Состояние бота не найдено в базе.", reply_markup=_main_menu())
        return

    now = datetime.now(timezone.utc)
    heartbeat_age = int((now - bot_state.last_heartbeat.replace(tzinfo=timezone.utc)).total_seconds())
    await update.message.reply_text(
        _render_status(bot_state, heartbeat_age, runtime_settings),
        parse_mode="HTML",
        reply_markup=_status_keyboard(bot_state),
    )


@admin_only
async def cmd_health(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = _reply_target(update)
    exchange: ExchangeService | None = context.bot_data.get("exchange")
    factory = get_session_factory()
    async with factory() as db:
        runtime_settings = await get_runtime_settings(db)

    checks = {
        "База данных": "✅" if await _check_db() else "❌",
        "Redis": "✅" if await _check_redis() else "❌",
        "Биржа": "✅" if (exchange and await exchange.ping(use_testnet=runtime_settings.BYBIT_TESTNET)) else "❌",
    }
    text = "🏥 <b>Проверка сервисов</b>\n\n" + "\n".join(f"{icon} {name}" for name, icon in checks.items())
    await target.reply_text(text, parse_mode="HTML", reply_markup=_main_menu())


@admin_only
async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = _reply_target(update)
    exchange: ExchangeService | None = context.bot_data.get("exchange")
    if not exchange:
        await target.reply_text("❌ Сервис биржи не инициализирован.", reply_markup=_main_menu())
        return

    factory = get_session_factory()
    async with factory() as db:
        bot_state = await db.get(BotState, 1)
        runtime_settings = await get_runtime_settings(db)

    mode = bot_state.mode if bot_state else runtime_settings.TRADING_MODE.value
    try:
        balance = await exchange.get_balance(
            mode=mode,
            dry_run_balance=runtime_settings.DRY_RUN_BALANCE,
            use_testnet=runtime_settings.BYBIT_TESTNET,
        )
        lines = ["💰 <b>Баланс</b>", "", f"Режим: <code>{_mode_label(mode)}</code>", ""]
        for coin, amount in balance.items():
            if amount > 0.000001:
                lines.append(f"<code>{escape(coin)}: {amount:.4f}</code>")
        await target.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=_main_menu())
    except Exception as e:
        await target.reply_text(f"❌ Не удалось получить баланс: {e}", reply_markup=_main_menu())


@admin_only
async def cmd_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    bot_state = await _get_bot_state()
    mode = bot_state.mode if bot_state else "UNKNOWN"
    icon = {"DRY_RUN": "🔵", "PAPER": "🟡", "LIVE": "🔴"}.get(mode, "⚪")
    await update.message.reply_text(
        f"{icon} Текущий режим: <code>{_mode_label(mode)}</code>",
        parse_mode="HTML",
        reply_markup=_main_menu(),
    )


async def _check_db() -> bool:
    try:
        factory = get_session_factory()
        async with factory() as db:
            await db.get(BotState, 1)
        return True
    except Exception:
        return False


async def _check_redis() -> bool:
    from app.utils.redis_client import redis_ping

    return await redis_ping()


async def handle_inline_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()

    settings = get_settings()
    if query.from_user.id not in settings.TELEGRAM_ADMIN_IDS:
        await query.answer("Нет доступа", show_alert=True)
        return

    action = query.data or ""
    factory = get_session_factory()
    async with factory() as db:
        bot_state = await db.get(BotState, 1)
        runtime_settings = await get_runtime_settings(db)

    if not bot_state:
        await query.edit_message_text("❌ Состояние бота не найдено.")
        return

    if action == "action:refresh_status":
        heartbeat_age = int((datetime.now(timezone.utc) - bot_state.last_heartbeat.replace(tzinfo=timezone.utc)).total_seconds())
        await query.edit_message_text(
            _render_status(bot_state, heartbeat_age, runtime_settings),
            parse_mode="HTML",
            reply_markup=_status_keyboard(bot_state),
        )
        return

    if action == "action:balance":
        await cmd_balance(update, context)
        return
    if action == "action:portfolio":
        from app.telegram.handlers.trade_handlers import cmd_pnl

        await cmd_pnl(update, context)
        return
    if action == "action:toggle_pause":
        message = await set_pause_state(query.from_user.id, not bot_state.is_paused)
        refreshed = await _get_bot_state()
        await query.edit_message_text(message, parse_mode="HTML", reply_markup=_status_keyboard(refreshed))
        return
    if action == "action:toggle_safe":
        message = await set_safe_mode(query.from_user.id, not bot_state.is_safe_mode)
        refreshed = await _get_bot_state()
        await query.edit_message_text(message, parse_mode="HTML", reply_markup=_status_keyboard(refreshed))
        return
    if action.startswith("mode:"):
        mode = action.split(":", 1)[1]
        ok, message = await set_trading_mode(query.from_user.id, mode)
        refreshed = await _get_bot_state()
        await query.edit_message_text(message, parse_mode="HTML", reply_markup=_status_keyboard(refreshed))
        if ok and mode == "LIVE":
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text="⚠️ LIVE режим включён. Проверьте ключи, лимиты риска и реальный баланс.",
                reply_markup=_main_menu(),
            )
        return
