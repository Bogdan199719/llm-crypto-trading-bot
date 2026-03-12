from __future__ import annotations


def direction_label(direction: str | None) -> str:
    return {
        "BUY": "Лонг",
        "SELL": "Шорт",
        "HOLD": "Ожидание",
    }.get((direction or "").upper(), direction or "N/A")


def mode_label(mode: str | None) -> str:
    return {
        "DRY_RUN": "Демо",
        "PAPER": "Тестнет",
        "LIVE": "LIVE",
    }.get((mode or "").upper(), mode or "N/A")


def decision_action_label(action: str | None) -> str:
    return {
        "EXECUTE": "Исполнять",
        "REJECT": "Отклонено",
    }.get((action or "").upper(), action or "N/A")


def order_status_label(status: str | None) -> str:
    return {
        "PENDING": "Ожидает",
        "FILLED": "Исполнен",
        "FAILED": "Ошибка",
        "CANCELLED": "Отменён",
    }.get((status or "").upper(), status or "N/A")


def humanize_reason(reason: str | None) -> str:
    if not reason:
        return "Без ошибки"

    exact_map = {
        "OK": "Проверка пройдена",
        "Bot is paused": "Бот поставлен на паузу",
        "Safe mode active — only HOLD allowed": "Включён защитный режим: новые сделки запрещены",
        "Signal is HOLD — no trade needed": "ИИ выбрал ожидание: вход в сделку не нужен",
        "Indicator context incomplete": "Недостаточно валидных индикаторов для безопасного входа",
    }
    if reason in exact_map:
        return exact_map[reason]

    if reason.startswith("Daily limit reached (") and reason.endswith(")"):
        return "Достигнут дневной лимит сделок " + reason[len("Daily limit reached "):]
    if reason.startswith("Daily loss limit reached (") and reason.endswith(")"):
        payload = reason[len("Daily loss limit reached ("):-1]
        return f"Достигнут лимит дневного убытка ({payload})"
    if reason.startswith("Max open positions reached (") and reason.endswith(")"):
        payload = reason[len("Max open positions reached ("):-1]
        return f"Достигнут лимит открытых позиций ({payload})"
    if reason.startswith("Balance $") and " below minimum $" in reason:
        payload = reason[len("Balance $"):]
        current, minimum = payload.split(" below minimum $", maxsplit=1)
        return f"Баланс {current} USDT ниже минимального {minimum} USDT"
    if reason.startswith("Symbol ") and reason.endswith(" not in whitelist"):
        symbol = reason[len("Symbol "):-len(" not in whitelist")]
        return f"Пара {symbol} не входит в разрешённый список"
    if reason.startswith("Cooldown active for "):
        symbol = reason[len("Cooldown active for "):]
        return f"По паре {symbol} ещё действует cooldown"
    if reason.startswith("Symbol cool-off active for ") and "s remaining" in reason:
        payload = reason[len("Symbol cool-off active for "):]
        symbol, rest = payload.split(" (", maxsplit=1)
        seconds = rest.replace("s remaining)", "")
        return f"По паре {symbol} действует пауза после серии убытков: осталось {seconds} сек"
    if reason.startswith("Global cool-off active (") and "s remaining)" in reason:
        seconds = reason[len("Global cool-off active ("):-len("s remaining)")]
        return f"Глобальная пауза после серии убытков: осталось {seconds} сек"
    if reason.startswith("Signal ") and " conflicts with trend " in reason:
        payload = reason[len("Signal "):]
        side, trend = payload.split(" conflicts with trend ", maxsplit=1)
        return f"Сигнал {side} противоречит тренду {trend}"
    if reason.startswith("Signal ") and " conflicts with RSI zone " in reason:
        payload = reason[len("Signal "):]
        side, zone = payload.split(" conflicts with RSI zone ", maxsplit=1)
        return f"Сигнал {side} противоречит зоне RSI {zone}"
    if reason.startswith("Signal ") and " conflicts with higher timeframe trend on " in reason:
        payload = reason[len("Signal "):]
        side, timeframes = payload.split(" conflicts with higher timeframe trend on ", maxsplit=1)
        return f"Сигнал {side} противоречит старшему таймфрейму: {timeframes}"
    if reason.startswith("Spread ") and " above limit " in reason:
        payload = reason[len("Spread "):]
        current, limit = payload.split(" above limit ", maxsplit=1)
        return f"Текущий спред {current} выше лимита {limit}"
    if reason.startswith("ATR ") and " above limit " in reason:
        payload = reason[len("ATR "):]
        current, limit = payload.split(" above limit ", maxsplit=1)
        return f"Текущая волатильность ATR {current} выше лимита {limit}"
    if reason.startswith("Dynamic leverage selected: "):
        return reason.replace("Dynamic leverage selected: ", "Динамическое плечо выбрано: ")
    if reason.startswith("Capital allocation selected: "):
        return reason.replace("Capital allocation selected: ", "Доля капитала выбрана: ")
    if reason.startswith("Risk budget selected: "):
        return reason.replace("Risk budget selected: ", "Риск-бюджет выбран: ")
    if reason == "Risk budget produced zero position size":
        return "Риск-бюджет дал нулевой допустимый размер позиции"

    return reason


def translate_llm_text(text: str | None) -> str:
    if not text:
        return ""

    translated = text
    replacements = [
        ("Strong downtrend", "Сильный нисходящий тренд"),
        ("strong downtrend", "сильный нисходящий тренд"),
        ("bearish EMAs", "медвежье расположение EMA"),
        ("EMAs aligned bearishly", "EMA выстроены по-медвежьи"),
        ("EMA alignment bearish", "медвежье выравнивание EMA"),
        ("RSI neutral", "RSI нейтрален"),
        ("neutral RSI", "нейтральный RSI"),
        ("MACD negative", "MACD отрицательный"),
        ("negative MACD", "отрицательный MACD"),
        ("MACD histogram slightly positive", "гистограмма MACD слегка положительная"),
        ("volume low", "объём низкий"),
        ("low volume", "низкий объём"),
        ("volume low and mixed signals", "объём низкий, сигналы смешанные"),
        ("volume low and declining", "объём низкий и снижается"),
        ("price near recent low", "цена у недавнего минимума"),
        ("Insufficient bullish confluences", "Недостаточно бычьих подтверждений"),
        ("for BUY or SELL", "для входа в лонг или шорт"),
        ("no clear reversal signals", "нет явных сигналов разворота"),
        ("suggests caution", "требует осторожности"),
        ("suggests lack of momentum", "указывает на слабый импульс"),
        ("but", "но"),
        ("and", "и"),
    ]
    for old, new in replacements:
        translated = translated.replace(old, new)

    return translated


def translate_llm_factors(factors: list[str] | None) -> list[str]:
    if not factors:
        return []

    factor_map = {
        "strong_downtrend": "сильный нисходящий тренд",
        "strong_downtrend trend": "сильный нисходящий тренд",
        "negative MACD": "отрицательный MACD",
        "MACD negative": "MACD отрицательный",
        "RSI neutral": "RSI нейтрален",
        "neutral_rsi": "нейтральный RSI",
        "low volume": "низкий объём",
        "low_volume": "низкий объём",
        "low volume_change_pct": "слабое изменение объёма",
        "low_volume_change_pct": "слабое изменение объёма",
        "EMA alignment bearish": "медвежье выравнивание EMA",
        "price near low": "цена у локального минимума",
    }
    return [factor_map.get(item, item.replace("_", " ")) for item in factors]


def risk_check_label(name: str | None) -> str:
    return {
        "not_paused": "Бот не на паузе",
        "safe_mode": "Защитный режим",
        "actionable_signal": "Сигнал пригоден для входа",
        "daily_trades": "Дневной лимит сделок",
        "daily_loss": "Дневной лимит убытка",
        "max_positions": "Лимит открытых позиций",
        "min_balance": "Минимальный баланс",
        "whitelist": "Пара разрешена",
        "cooldown": "Cooldown по паре",
        "symbol_cool_off": "Пауза по паре после серии убытков",
        "global_cool_off": "Глобальная пауза после серии убытков",
        "indicator_ready": "Индикаторы готовы",
        "trend_alignment": "Сигнал не против тренда",
        "rsi_sanity": "RSI не в экстремуме против входа",
        "spread_quality": "Спред на входе",
        "htf_alignment": "Старшие таймфреймы согласованы",
        "volatility_quality": "Волатильность на входе",
        "dynamic_leverage": "Авто-плечо",
        "capital_allocation": "Доля депозита",
        "risk_budget": "Риск до стопа",
    }.get(name or "", name or "Проверка")
