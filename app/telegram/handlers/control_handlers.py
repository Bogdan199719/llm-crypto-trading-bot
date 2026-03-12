"""Telegram handlers for bot control and runtime settings."""
from __future__ import annotations

from html import escape

from sqlalchemy import desc, select
from telegram import Update
from telegram.ext import ContextTypes

from app.config import get_settings
from app.database import get_session_factory
from app.models.bot_state import BotState
from app.models.error_log import ErrorLog
from app.models.system_event import SystemEvent
from app.services.runtime_settings import get_runtime_settings
from app.telegram.auth import admin_only
from app.utils.enums import EventType
from app.utils.logging_config import get_logger

logger = get_logger(__name__)


def _reply_target(update: Update):
    return update.message or (update.callback_query.message if update.callback_query else None)


async def _log_event(db, event_type: EventType, actor: str, description: str = "", context: dict | None = None) -> None:
    db.add(
        SystemEvent(
            event_type=event_type.value,
            actor=actor,
            description=description,
            context=context,
        )
    )


async def set_pause_state(user_id: int, paused: bool) -> str:
    factory = get_session_factory()
    async with factory() as db:
        bot_state = await db.get(BotState, 1)
        if not bot_state:
            return "Состояние бота не найдено в базе данных."
        bot_state.is_paused = paused
        await _log_event(
            db,
            EventType.PAUSED if paused else EventType.RESUMED,
            f"telegram:{user_id}",
            description="Торговля поставлена на паузу." if paused else "Торговля возобновлена.",
        )
        await db.commit()
    return "⏸ Торговля поставлена на паузу." if paused else "▶️ Торговля возобновлена."


async def set_safe_mode(user_id: int, enabled: bool) -> str:
    factory = get_session_factory()
    async with factory() as db:
        bot_state = await db.get(BotState, 1)
        if not bot_state:
            return "Состояние бота не найдено в базе данных."
        bot_state.is_safe_mode = enabled
        await _log_event(
            db,
            EventType.SAFE_MODE_ENABLED if enabled else EventType.SAFE_MODE_DISABLED,
            f"telegram:{user_id}",
            description="Защитный режим включён." if enabled else "Защитный режим выключен.",
        )
        await db.commit()
    return "🔒 Защитный режим включён. Новые сделки заблокированы." if enabled else "🟢 Защитный режим выключен."


async def set_trading_mode(user_id: int, mode: str) -> tuple[bool, str]:
    factory = get_session_factory()
    async with factory() as db:
        runtime_settings = await get_runtime_settings(db)
        if mode == "LIVE" and runtime_settings.BYBIT_TESTNET:
            return False, "❌ LIVE недоступен, пока включён тестовый контур Bybit."

        bot_state = await db.get(BotState, 1)
        if not bot_state:
            return False, "Состояние бота не найдено в базе данных."

        old_mode = bot_state.mode
        bot_state.mode = mode
        await _log_event(
            db,
            EventType.MODE_CHANGED,
            f"telegram:{user_id}",
            description=f"Режим изменён: {old_mode} -> {mode}",
            context={"old_mode": old_mode, "new_mode": mode},
        )
        if mode == "LIVE":
            await _log_event(db, EventType.LIVE_ENABLED, f"telegram:{user_id}", description="LIVE режим включён.")
        if old_mode == "LIVE" and mode != "LIVE":
            await _log_event(db, EventType.LIVE_DISABLED, f"telegram:{user_id}", description=f"LIVE режим выключен, новый режим: {mode}")
        await db.commit()

    icon = {"DRY_RUN": "🔵", "PAPER": "🟡", "LIVE": "🔴"}.get(mode, "⚪")
    label = {"DRY_RUN": "Демо", "PAPER": "Тестнет", "LIVE": "LIVE"}.get(mode, mode)
    return True, f"{icon} Режим переключён на <b>{label}</b>."


@admin_only
async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(await set_pause_state(update.effective_user.id, True), parse_mode="HTML")


@admin_only
async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(await set_pause_state(update.effective_user.id, False), parse_mode="HTML")


@admin_only
async def cmd_safe_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(await set_safe_mode(update.effective_user.id, True), parse_mode="HTML")


@admin_only
async def cmd_enable_live(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ok, message = await set_trading_mode(update.effective_user.id, "LIVE")
    await update.message.reply_text(message, parse_mode="HTML")
    if ok:
        logger.warning("live_trading_enabled", user_id=update.effective_user.id)


@admin_only
async def cmd_disable_live(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _, message = await set_trading_mode(update.effective_user.id, "DRY_RUN")
    await update.message.reply_text(message, parse_mode="HTML")


@admin_only
async def cmd_reload_config(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    get_settings.cache_clear()
    factory = get_session_factory()
    async with factory() as db:
        await _log_event(
            db,
            EventType.CONFIG_RELOADED,
            f"telegram:{update.effective_user.id}",
            description="Кэш `.env` очищен, следующие обращения прочитают значения заново.",
        )
        await db.commit()
    await update.message.reply_text(
        "🔄 Кэш `.env` очищен. Runtime-настройки из веб-админки продолжают применяться из базы автоматически.",
        parse_mode="HTML",
    )


@admin_only
async def cmd_logs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = _reply_target(update)
    factory = get_session_factory()
    async with factory() as db:
        errors = (
            await db.execute(select(ErrorLog).order_by(desc(ErrorLog.created_at)).limit(10))
        ).scalars().all()

    if not errors:
        await target.reply_text("✅ В журнале нет ошибок.")
        return

    lines = ["🔴 <b>Последние ошибки</b>"]
    for error in errors:
        lines.append(
            f"\n<b>[{escape(error.component or 'system')}]</b> {escape(error.error_type or 'Error')}\n"
            f"{escape((error.message or '')[:180])}\n"
            f"<code>{error.created_at.strftime('%d.%m %H:%M') if error.created_at else 'N/A'}</code>"
        )

    await target.reply_text("\n".join(lines), parse_mode="HTML")
