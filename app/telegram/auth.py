"""Telegram admin authentication."""
import functools

from telegram import Update
from telegram.ext import ContextTypes

from app.config import get_settings
from app.utils.logging_config import get_logger

logger = get_logger(__name__)


def admin_only(func):
    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if user is None:
            return

        settings = get_settings()
        if user.id not in settings.TELEGRAM_ADMIN_IDS:
            logger.warning(
                "unauthorized_telegram_access",
                user_id=user.id,
                username=user.username,
            )
            target = update.message or (update.callback_query.message if update.callback_query else None)
            if target:
                await target.reply_text(
                    "⛔ Доступ запрещён. Бот работает только для администраторов.\n"
                    f"Ваш Telegram ID: <code>{user.id}</code>",
                    parse_mode="HTML",
                )
            return

        return await func(update, context)

    return wrapper
