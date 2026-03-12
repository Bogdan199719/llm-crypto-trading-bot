"""
Notification service: formats and sends Telegram messages.
Failures are logged but never crash the trading pipeline.
"""
import asyncio
import html as _html
from typing import TYPE_CHECKING, Optional

from app.models.order import Order
from app.models.trade import Trade
from app.models.trade_decision import TradeDecision
from app.utils.enums import AlertSeverity
from app.utils.logging_config import get_logger
from app.utils.presentation import direction_label, mode_label, translate_llm_text

if TYPE_CHECKING:
    from telegram import Bot

logger = get_logger(__name__)


def _fmt_price(price: float | None, decimals: int = 4) -> str:
    if price is None:
        return "N/A"
    return f"{price:,.{decimals}f}"


def _fmt_pct(pct: float | None) -> str:
    if pct is None:
        return "N/A"
    sign = "+" if pct >= 0 else ""
    return f"{sign}{pct:.2f}%"


class NotificationService:
    def __init__(self, bot: Optional["Bot"], admin_ids: list[int]):
        self._bot = bot
        self._admin_ids = admin_ids

    async def _send(self, text: str, parse_mode: str = "HTML") -> bool:
        """Send message to all admins. Returns True if sent to at least one."""
        if not self._bot or not self._admin_ids:
            logger.debug("telegram_not_configured_skip")
            return False

        success = False
        for admin_id in self._admin_ids:
            try:
                await self._bot.send_message(
                    chat_id=admin_id,
                    text=text,
                    parse_mode=parse_mode,
                )
                success = True
            except Exception as e:
                logger.warning("telegram_send_failed", admin_id=admin_id, error=str(e))

        return success

    async def notify_bot_started(self, mode: str, pairs: list[str]) -> None:
        text = (
            "🚀 <b>Торговый бот запущен</b>\n\n"
            f"Режим: <code>{mode_label(mode)}</code>\n"
            f"Пары: <code>{', '.join(pairs)}</code>\n"
            "Команда /help покажет список доступных действий."
        )
        await self._send(text)

    async def notify_bot_stopped(self) -> None:
        await self._send("🛑 <b>Торговый бот остановлен</b>")

    async def notify_signal(
        self, symbol: str, direction: str, confidence: float, reasoning: str
    ) -> None:
        icon = {"BUY": "🟢", "SELL": "🔴", "HOLD": "⚪"}.get(direction, "⚪")
        text = (
            f"{icon} <b>Сигнал: {direction_label(direction)}</b> — {symbol}\n\n"
            f"Уверенность: <code>{confidence:.0%}</code>\n"
            f"Обоснование: {_html.escape(translate_llm_text(reasoning[:200]))}"
        )
        await self._send(text)

    async def notify_trade_opened(
        self, decision: TradeDecision, order: Order
    ) -> None:
        icon = "🟢" if decision.side == "BUY" else "🔴"
        meta = (order.raw_response or {}).get("_meta") or {}
        leverage = meta.get("leverage") or (order.raw_response or {}).get("leverage")
        margin_used = ((order.raw_response or {}).get("_meta") or {}).get("margin_used_usd")
        risk_amount = ((order.raw_response or {}).get("_meta") or {}).get("risk_amount_usd") or (order.raw_response or {}).get("risk_amount_usd")
        trading_stop_set = "Да" if "trading_stop_response" in meta else "Нет"
        setup_score = (((decision.risk_checks or {}).get("setup_score") or {}).get("value"))
        setup_score_line = (
            f"Setup score: <code>{float(setup_score):.2f}</code>\n"
            if setup_score is not None
            else ""
        )
        text = (
            f"{icon} <b>Сделка открыта [{order.mode}]</b>\n\n"
            f"Пара: <code>{decision.symbol}</code>\n"
            f"Сторона: <code>{direction_label(decision.side)}</code>\n"
            f"Вход: <code>{_fmt_price(order.filled_price)}</code>\n"
            f"Размер: <code>{_fmt_price(order.filled_qty, 6)} ({_fmt_price(decision.position_size_usd, 2)} USDT)</code>\n"
            f"Плечо: <code>{leverage or 1}x</code>\n"
            f"{setup_score_line}"
        )
        text += (
            f"Маржа: <code>{_fmt_price(margin_used, 2)} USDT</code>\n"
            f"Риск до SL: <code>{_fmt_price(risk_amount, 2)} USDT</code>\n"
            f"SL: <code>{_fmt_price(decision.stop_loss)}</code>\n"
            f"TP: <code>{_fmt_price(decision.take_profit)}</code>\n"
            f"Защита на бирже: <code>{trading_stop_set}</code>"
        )
        await self._send(text)

    async def notify_trade_closed(
        self, symbol: str, side: str, entry: float, exit_price: float,
        pnl_usd: float, pnl_pct: float, reason: str,
        streak_info: dict | None = None,
    ) -> None:
        pnl_icon = "✅" if pnl_usd >= 0 else "❌"
        text = (
            f"{pnl_icon} <b>Сделка закрыта</b> — {reason}\n\n"
            f"Пара: <code>{symbol}</code>\n"
            f"Сторона: <code>{direction_label(side)}</code>\n"
            f"Вход: <code>{_fmt_price(entry)}</code> → Выход: <code>{_fmt_price(exit_price)}</code>\n"
            f"PnL: <code>{_fmt_price(pnl_usd, 2)} USDT ({_fmt_pct(pnl_pct)})</code>"
        )
        if streak_info:
            symbol_streak = streak_info.get("symbol_streak", 0)
            global_streak = streak_info.get("global_streak", 0)
            symbol_cool_off = streak_info.get("symbol_cool_off_activated")
            global_cool_off = streak_info.get("global_cool_off_activated")
            if symbol_streak or global_streak:
                text += f"\n\nСерия убытков: {symbol} — {symbol_streak} подряд, глобально — {global_streak}"
            if symbol_cool_off:
                text += f"\n⏸ Символ {symbol} на паузе"
            if global_cool_off:
                text += "\n⏸ Глобальная пауза торговли активирована"
        await self._send(text)

    async def notify_trade_reduced(
        self,
        symbol: str,
        side: str,
        entry: float,
        exit_price: float,
        reduced_qty: float,
        remaining_qty: float,
        realized_pnl_usd: float,
        reason: str,
    ) -> None:
        pnl_icon = "✅" if realized_pnl_usd >= 0 else "⚠️"
        text = (
            f"{pnl_icon} <b>Частичная фиксация</b>\n\n"
            f"Пара: <code>{symbol}</code>\n"
            f"Сторона: <code>{direction_label(side)}</code>\n"
            f"Вход: <code>{_fmt_price(entry)}</code> → Частичный выход: <code>{_fmt_price(exit_price)}</code>\n"
            f"Снято: <code>{_fmt_price(reduced_qty, 6)}</code>\n"
            f"Остаток: <code>{_fmt_price(remaining_qty, 6)}</code>\n"
            f"Реализовано: <code>{_fmt_price(realized_pnl_usd, 2)} USDT</code>\n"
            f"Причина: {_html.escape(translate_llm_text(reason[:200]))}"
        )
        await self._send(text)

    async def notify_risk_blocked(self, symbol: str, reason: str) -> None:
        text = (
            f"⚠️ <b>Сделка отклонена риск-менеджером</b>\n\n"
            f"Пара: <code>{symbol}</code>\n"
            f"Причина: {_html.escape(reason)}"
        )
        await self._send(text)

    async def notify_position_sync_issue(
        self,
        db_symbols: list[str],
        exchange_symbols: list[str],
        missing_in_db: list[str],
        missing_on_exchange: list[str],
    ) -> None:
        text = (
            "🚨 <b>Рассинхрон позиций БД / биржа</b>\n\n"
            f"БД: <code>{', '.join(db_symbols) or 'none'}</code>\n"
            f"Биржа: <code>{', '.join(exchange_symbols) or 'none'}</code>\n"
            f"Нет в БД: <code>{', '.join(missing_in_db) or 'none'}</code>\n"
            f"Нет на бирже: <code>{', '.join(missing_on_exchange) or 'none'}</code>"
        )
        await self._send(text)

    async def notify_safe_mode(self, activated: bool) -> None:
        if activated:
            text = "🔒 <b>Защитный режим включён</b>\nВсе новые сделки остановлены."
        else:
            text = "🔓 <b>Защитный режим выключен</b>\nТорговля может быть продолжена."
        await self._send(text)

    async def notify_daily_limit_reached(self, limit_type: str, value: str) -> None:
        text = (
            f"🚨 <b>Дневной лимит достигнут</b>\n\n"
            f"Лимит: <code>{limit_type}</code>\n"
            f"Значение: <code>{value}</code>\n"
            "Торговля остановлена до следующего UTC-дня."
        )
        await self._send(text)

    async def notify_error(
        self, component: str, message: str, severity: AlertSeverity = AlertSeverity.ERROR
    ) -> None:
        icon = {"INFO": "ℹ️", "WARNING": "⚠️", "ERROR": "🔴", "CRITICAL": "🆘"}.get(
            severity.value, "🔴"
        )
        text = (
            f"{icon} <b>[{severity.value}] {component}</b>\n\n"
            f"{_html.escape(message[:400])}"
        )
        await self._send(text)

    async def notify_exchange_down(self) -> None:
        await self._send(
            "🆘 <b>Биржа недоступна</b>\n\n"
            "Нет соединения с Bybit. Бот переведён в SAFE MODE.\n"
            "Торговля остановлена до восстановления соединения."
        )

    async def notify_llm_error(self, error: str) -> None:
        await self._send(
            f"⚠️ <b>Ошибка LLM</b>\n\n"
            f"Ошибка DeepSeek API: {_html.escape(error[:300])}\n"
            "Решение автоматически переведено в режим ожидания."
        )

    async def notify_mode_changed(self, old_mode: str, new_mode: str, actor: str) -> None:
        await self._send(
            f"🔄 <b>Режим изменён</b>\n\n"
            f"<code>{mode_label(old_mode)}</code> → <code>{mode_label(new_mode)}</code>\n"
            f"Кто изменил: {_html.escape(actor)}"
        )
