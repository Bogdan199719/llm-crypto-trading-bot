"""Signal-related Telegram handler."""
from sqlalchemy import desc, select
from telegram import Update
from telegram.ext import ContextTypes

from app.database import get_session_factory
from app.models.llm_signal import LLMSignal
from app.models.market_snapshot import MarketSnapshot
from app.telegram.auth import admin_only
from app.utils.presentation import direction_label, translate_llm_text


@admin_only
async def cmd_last_signals(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(LLMSignal, MarketSnapshot)
                .join(MarketSnapshot, MarketSnapshot.id == LLMSignal.snapshot_id)
                .order_by(desc(LLMSignal.created_at))
                .limit(5)
            )
        ).all()

    if not rows:
        await (update.message or update.callback_query.message).reply_text("📭 Сигналов пока нет.")
        return

    lines = ["🧠 <b>Последние 5 сигналов ИИ</b>"]
    for signal, snapshot in rows:
        icon = {"BUY": "🟢", "SELL": "🔴", "HOLD": "⚪"}.get(signal.direction, "❓")
        valid_icon = "✅" if signal.is_valid else "❌"
        conf = f"{signal.confidence:.0%}" if signal.confidence is not None else "N/A"
        latency = f"{signal.latency_ms} ms" if signal.latency_ms is not None else "N/A"
        higher_timeframes = ((snapshot.raw_data or {}).get("higher_timeframes") or {}) if snapshot else {}
        htf_summary = ", ".join(
            f"{timeframe}:{(data or {}).get('trend', 'unknown')}"
            for timeframe, data in higher_timeframes.items()
        ) or "нет"
        lines.append(
            f"\n{icon} <b>{signal.symbol}</b> — {direction_label(signal.direction)} {valid_icon}\n"
            f"Уверенность: <code>{conf}</code>\n"
            f"Задержка модели: <code>{latency}</code>\n"
            f"HTF: <code>{htf_summary}</code>\n"
            f"{translate_llm_text((signal.reasoning or '')[:140])}\n"
            f"<code>{signal.created_at.strftime('%d.%m %H:%M') if signal.created_at else 'N/A'}</code>"
        )

    await (update.message or update.callback_query.message).reply_text("\n".join(lines), parse_mode="HTML")
