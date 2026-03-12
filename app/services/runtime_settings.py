from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.models.settings_override import SettingsOverride
from app.utils.enums import TradingMode


@dataclass(frozen=True)
class EditableSetting:
    key: str
    label: str
    description: str
    section: str
    field_type: str = "text"
    restart_required: bool = False


EDITABLE_SETTINGS: list[EditableSetting] = [
    EditableSetting("TRADING_PAIRS_RAW", "Торговые пары", "Список пар через запятую, например BTCUSDT,ETHUSDT,SOLUSDT.", "Торговля"),
    EditableSetting("SCHEDULE_INTERVAL_MINUTES", "Интервал запуска", "Частота запуска торгового конвейера в минутах.", "Торговля", field_type="number"),
    EditableSetting("CANDLE_TIMEFRAME", "Таймфрейм свечей", "Поддерживаемые значения: 1m, 5m, 15m, 1h, 4h.", "Торговля"),
    EditableSetting("CANDLE_LIMIT", "Количество свечей", "Сколько свечей загружать для расчёта индикаторов.", "Торговля", field_type="number"),
    EditableSetting("HTF_TIMEFRAMES_RAW", "Старшие таймфреймы", "Список старших таймфреймов через запятую, например 1h,4h.", "Торговля"),
    EditableSetting("AUTO_PAIR_SELECTION", "Автовыбор пар", "Автоматически выбирать ликвидные USDT perpetual пары Bybit.", "Торговля", field_type="boolean"),
    EditableSetting("AUTO_PAIR_COUNT", "Пар в автоотборе", "Сколько лучших пар оставлять в рабочем списке.", "Торговля", field_type="number"),
    EditableSetting("AUTO_PAIR_MIN_VOLUME_USD", "Мин. объём 24ч", "Минимальный оборот пары за 24 часа в USD.", "Торговля", field_type="number"),
    EditableSetting("AUTO_PAIR_MAX_SPREAD_PCT", "Макс. спред %", "Исключать пары со слишком широким спредом.", "Торговля", field_type="number"),
    EditableSetting("AUTO_PAIR_REFRESH_MINUTES", "Обновление universe", "Как часто пересчитывать список торговых пар.", "Торговля", field_type="number"),
    EditableSetting("AUTO_PAIR_MIN_EXECUTION_HEADROOM", "Запас исполнимости", "Насколько max notional должен превышать биржевой минимум, чтобы пара считалась комфортно исполнимой.", "Торговля", field_type="number"),
    EditableSetting("AUTO_PAIR_ALLOWLIST_RAW", "Белый список universe", "Крупные пары, из которых разрешён автоматический отбор.", "Торговля"),
    EditableSetting("AUTO_PAIR_EXCLUDE_RAW", "Исключить пары", "Чёрный список через запятую, например BTCUSDT,DOGEUSDT.", "Торговля"),
    EditableSetting("LLM_ONLY_ON_NEW_CANDLE", "LLM только на новой свече", "Не вызывать модель повторно, пока не сформировалась новая свеча.", "Торговля", field_type="boolean"),
    EditableSetting("ALLOW_LONGS", "Разрешить лонги", "Разрешать открытие длинных позиций.", "Торговля", field_type="boolean"),
    EditableSetting("ALLOW_SHORTS", "Разрешить шорты", "Разрешать открытие коротких позиций.", "Торговля", field_type="boolean"),
    EditableSetting("LLM_MAX_DAILY_COST_USD", "LLM бюджет $/день", "Максимальный дневной расход на LLM. 0 отключает лимит.", "LLM", field_type="number"),
    EditableSetting("LLM_MAX_DAILY_TOKENS", "LLM токены/день", "Максимум суммарных prompt+completion токенов в сутки. 0 отключает лимит.", "LLM", field_type="number"),
    EditableSetting("BYBIT_TESTNET", "Тестовая сеть Bybit", "Включено: безопасная торговля на тестнете. Выключено: реальный контур.", "Биржа", field_type="boolean"),
    EditableSetting("MAX_POSITION_SIZE_PCT", "Размер позиции", "Максимальная доля баланса на одну сделку, например 0.05 = 5%.", "Риск", field_type="number"),
    EditableSetting("MAX_DAILY_LOSS_PCT", "Лимит дневного убытка", "После достижения лимита новые сделки блокируются.", "Риск", field_type="number"),
    EditableSetting("MAX_TRADES_PER_DAY", "Сделок в день", "Максимум исполнений за сутки.", "Риск", field_type="number"),
    EditableSetting("MAX_OPEN_POSITIONS", "Открытых позиций", "Максимум одновременно открытых позиций.", "Риск", field_type="number"),
    EditableSetting("COOLDOWN_MINUTES", "Кулдаун", "Пауза между входами по одному инструменту в минутах.", "Риск", field_type="number"),
    EditableSetting("MIN_CONFIDENCE", "Минимальная уверенность", "Если ИИ даёт уверенность ниже порога, сигнал принудительно переводится в HOLD.", "Риск", field_type="number"),
    EditableSetting("MIN_BALANCE_USDT", "Минимальный баланс", "Нижняя граница баланса, ниже которой торговля запрещена.", "Риск", field_type="number"),
    EditableSetting("MIN_POSITION_SIZE_PCT", "Мин. доля депозита", "Минимальная доля депозита под сделку в марже. Система повышает её только при хорошем качестве сигнала.", "Риск", field_type="number"),
    EditableSetting("MAX_RISK_PER_TRADE_PCT", "Риск на сделку", "Максимально допустимый денежный риск до стоп-лосса как доля баланса.", "Риск", field_type="number"),
    EditableSetting("TRADING_LEVERAGE", "Плечо", "Целевое плечо для Bybit linear. По умолчанию 1 = без дополнительного плеча.", "Риск", field_type="number"),
    EditableSetting("LIVE_MIN_CONFIDENCE", "LIVE мин. уверенность", "Повышенный порог confidence для реального режима.", "Риск", field_type="number"),
    EditableSetting("LIVE_MAX_POSITION_SIZE_PCT", "LIVE размер позиции", "Максимальная доля баланса на одну LIVE-сделку.", "Риск", field_type="number"),
    EditableSetting("LIVE_MAX_DAILY_LOSS_PCT", "LIVE дневной лимит", "Максимальный дневной убыток в LIVE режиме.", "Риск", field_type="number"),
    EditableSetting("LIVE_MAX_RISK_PER_TRADE_PCT", "LIVE риск на сделку", "Риск до стопа на одну LIVE-сделку.", "Риск", field_type="number"),
    EditableSetting("LIVE_MAX_OPEN_POSITIONS", "LIVE открытых позиций", "Максимум одновременно открытых позиций в LIVE.", "Риск", field_type="number"),
    EditableSetting("LIVE_COOLDOWN_MINUTES", "LIVE кулдаун", "Кулдаун между входами по инструменту в LIVE.", "Риск", field_type="number"),
    EditableSetting("AUTO_LEVERAGE_ENABLED", "Авто-плечо", "Автоматически определять плечо по качеству сигнала и рыночным условиям.", "Риск", field_type="boolean"),
    EditableSetting("MIN_DYNAMIC_LEVERAGE", "Мин. авто-плечо", "Нижняя граница плеча для авто-режима.", "Риск", field_type="number"),
    EditableSetting("MAX_DYNAMIC_LEVERAGE", "Макс. авто-плечо", "Верхняя граница плеча для авто-режима.", "Риск", field_type="number"),
    EditableSetting("SYMBOL_LOSS_STREAK_LIMIT", "Серия стопов по паре", "Сколько SL подряд по одной паре допускается до временной блокировки.", "Риск", field_type="number"),
    EditableSetting("SYMBOL_COOL_OFF_MINUTES", "Cool-off по паре", "На сколько минут блокировать пару после серии стопов.", "Риск", field_type="number"),
    EditableSetting("GLOBAL_LOSS_STREAK_LIMIT", "Глобальная серия стопов", "Сколько убыточных закрытий подряд допускается глобально до паузы новых входов.", "Риск", field_type="number"),
    EditableSetting("GLOBAL_COOL_OFF_MINUTES", "Глобальный cool-off", "На сколько минут включать глобальную паузу после серии убыточных сделок.", "Риск", field_type="number"),
    EditableSetting("MAX_ENTRY_SPREAD_PCT", "Макс. спред на входе %", "Блокировать вход, если текущий bid/ask спред слишком широкий.", "Риск", field_type="number"),
    EditableSetting("MAX_ENTRY_ATR_PCT", "Макс. ATR % на входе", "Блокировать вход при аномально высокой волатильности относительно цены.", "Риск", field_type="number"),
    EditableSetting("MIN_ADX", "Мин. ADX", "Минимальная сила тренда, ниже которой входы считаются слишком шумными.", "Риск", field_type="number"),
    EditableSetting("STRONG_ADX", "Сильный ADX", "Порог сильного тренда для bonus к качеству сетапа.", "Риск", field_type="number"),
    EditableSetting("MIN_EMA_STACK_SPREAD_PCT", "Мин. spread EMA %", "Минимальная дистанция между EMA, чтобы тренд не считался сжатым и шумным.", "Риск", field_type="number"),
    EditableSetting("MIN_BODY_TO_RANGE_RATIO", "Мин. body/range", "Минимальная доля тела свечи в диапазоне для качественного импульсного входа.", "Риск", field_type="number"),
    EditableSetting("MAX_OPPOSITE_WICK_RATIO", "Макс. встречный фитиль", "Насколько большой встречный фитиль допустим у сигнальной свечи.", "Риск", field_type="number"),
    EditableSetting("MIN_CLOSE_LOCATION_LONG", "Мин. close location long", "Long предпочитает закрытие свечи ближе к high.", "Риск", field_type="number"),
    EditableSetting("MAX_CLOSE_LOCATION_SHORT", "Макс. close location short", "Short предпочитает закрытие свечи ближе к low.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_CONFIDENCE", "Вес score: confidence", "Базовый вес уверенности LLM внутри setup score.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_TREND_ALIGNMENT", "Вес score: trend", "Насколько сильно score усиливается при входе по локальному сильному тренду.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_MARKET_REGIME", "Вес score: regime", "Вес режима рынка trend/range в composite setup score.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_ATR_QUALITY", "Вес score: ATR", "Вклад качественной волатильности в setup score.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_SPREAD_QUALITY", "Вес score: spread", "Вклад узкого спреда в setup score.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_VOLUME_CONFIRMATION", "Вес score: volume", "Вклад подтверждения объёмом в setup score.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_HTF_ALIGNMENT", "Вес score: HTF", "Вклад согласованности со старшими таймфреймами.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_TREND_STRENGTH", "Вес score: ADX", "Вклад силы тренда и раскрытия EMA в composite score.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_CANDLE_QUALITY", "Вес score: candle", "Вклад качества сигнальной свечи: body, close location и фитили.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_OPEN_INTEREST", "Вес score: OI", "Вклад open interest в composite score.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_CROWD_POSITIONING", "Вес score: crowd", "Вклад crowd positioning / long-short imbalance.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_PREMIUM_ALIGNMENT", "Вес score: premium", "Вклад premium alignment в composite score.", "Риск", field_type="number"),
    EditableSetting("SETUP_SCORE_WEIGHT_RECENT_MEMORY_PENALTY", "Штраф score: memory", "Штраф за недавние убыточные сделки по символу.", "Риск", field_type="number"),
    EditableSetting("MIN_SETUP_SCORE", "Мин. setup score", "Базовый минимальный setup score для открытия сделки.", "Риск", field_type="number"),
    EditableSetting("HIGH_SELECTIVITY_MIN_SETUP_SCORE", "Setup score при дефиците слотов", "Повышенный setup score, когда свободных слотов мало.", "Риск", field_type="number"),
    EditableSetting("SHORT_SETUP_SCORE_PREMIUM", "Премия к setup score для шорта", "Насколько сильнее должен быть short-сетап относительно long.", "Риск", field_type="number"),
    EditableSetting("ATR_STOP_MULTIPLIER", "ATR стоп-лосс", "Множитель ATR для расчёта стоп-лосса.", "Риск", field_type="number"),
    EditableSetting("ATR_TP_MULTIPLIER", "ATR тейк-профит", "Множитель ATR для расчёта тейк-профита.", "Риск", field_type="number"),
    EditableSetting("CHASE_ENTRY_ATR_FRACTION", "Предел растяжения по ATR", "Насколько далеко цена может уйти от EMA9 до блокировки позднего входа.", "Риск", field_type="number"),
    EditableSetting("CHASE_ENTRY_BB_PCT", "Предел BB% для chase", "Блокировать поздний BUY слишком близко к верхней полосе Bollinger и поздний SELL у нижней.", "Риск", field_type="number"),
    EditableSetting("CHASE_ENTRY_STOCH_THRESHOLD", "Предел StochRSI для chase", "Блокировать вход при перегретом StochRSI и позднем импульсе.", "Риск", field_type="number"),
    EditableSetting("TREND_RUNNER_MIN_SETUP_SCORE", "A+ setup score", "Минимальный setup score для агрессивного trend-runner профиля.", "Риск", field_type="number"),
    EditableSetting("TREND_RUNNER_MIN_VOLUME_PCT", "A+ объём %", "Минимальное подтверждение объёмом для trend-runner профиля.", "Риск", field_type="number"),
    EditableSetting("TREND_RUNNER_SIZE_BOOST", "A+ буст размера", "Насколько усиливать sizing score для A+ trend setups.", "Риск", field_type="number"),
    EditableSetting("TREND_RUNNER_REWARD_TO_RISK", "A+ reward/risk", "Целевой reward-to-risk для сильных trend setups.", "Риск", field_type="number"),
    EditableSetting("TREND_RUNNER_BREAK_EVEN_TRIGGER_R", "A+ безубыток после R", "Когда переводить strong trend сделки в защищённую фазу.", "Риск", field_type="number"),
    EditableSetting("TREND_RUNNER_BREAK_EVEN_OFFSET_R", "A+ lock profit", "Сколько R зафиксировать при первом переносе стопа у strong trend сделки.", "Риск", field_type="number"),
    EditableSetting("TREND_RUNNER_TRAIL_TRIGGER_R", "A+ trail после R", "После какого движения включать более агрессивную защиту прибыли.", "Риск", field_type="number"),
    EditableSetting("TREND_RUNNER_TRAIL_LOCK_R", "A+ trail lock R", "Сколько R прибыли удерживать стопом после включения trail-фазы.", "Риск", field_type="number"),
    EditableSetting("STOP_LOOKBACK_CANDLES", "Swing lookback", "Сколько последних свечей учитывать при постановке стопа за структуру.", "Риск", field_type="number"),
    EditableSetting("STOP_STRUCTURE_BUFFER_ATR", "Buffer к swing", "Дополнительный buffer в ATR за swing low/high, чтобы не выбивало шумом.", "Риск", field_type="number"),
    EditableSetting("BREAK_EVEN_TRIGGER_R", "Безубыток после R", "После какого движения в R переводить стоп в безубыток.", "Риск", field_type="number"),
    EditableSetting("BREAK_EVEN_OFFSET_R", "Buffer безубытка", "Небольшой плюс к entry при переводе стопа в безубыток.", "Риск", field_type="number"),
    EditableSetting("BREAK_EVEN_MIN_HOLD_MINUTES", "Мин. удержание до BE", "Сколько минут держать позицию перед переносом стопа, чтобы не выбивало шумом.", "Риск", field_type="number"),
    EditableSetting("LIVE_MIN_SETUP_SCORE", "LIVE мин. setup score", "Минимальный setup score в LIVE режиме.", "Риск", field_type="number"),
    EditableSetting("LIVE_HIGH_SELECTIVITY_MIN_SETUP_SCORE", "LIVE setup score при дефиците слотов", "Повышенный setup score в LIVE, когда свободных слотов мало.", "Риск", field_type="number"),
    EditableSetting("LIVE_SHORT_SETUP_SCORE_PREMIUM", "LIVE премия к setup score для шорта", "Насколько сильнее должен быть short-сетап в LIVE.", "Риск", field_type="number"),
    EditableSetting("RSI_PERIOD", "Период RSI", "Окно расчёта RSI.", "Индикаторы", field_type="number"),
    EditableSetting("MACD_FAST", "MACD fast", "Быстрая EMA для MACD.", "Индикаторы", field_type="number"),
    EditableSetting("MACD_SLOW", "MACD slow", "Медленная EMA для MACD.", "Индикаторы", field_type="number"),
    EditableSetting("MACD_SIGNAL", "MACD signal", "Сигнальная EMA для MACD.", "Индикаторы", field_type="number"),
    EditableSetting("ATR_PERIOD", "Период ATR", "Окно расчёта ATR.", "Индикаторы", field_type="number"),
    EditableSetting("ADX_PERIOD", "Период ADX", "Окно расчёта ADX для силы тренда.", "Индикаторы", field_type="number"),
    EditableSetting("EMA_PERIODS_RAW", "Периоды EMA", "Список периодов через запятую, например 9,21,50.", "Индикаторы"),
]

EDITABLE_SETTINGS_MAP = {item.key: item for item in EDITABLE_SETTINGS}
SCHEDULER_RELOAD_KEYS = {
    "TRADING_PAIRS_RAW",
    "SCHEDULE_INTERVAL_MINUTES",
    "AUTO_PAIR_SELECTION",
    "AUTO_PAIR_COUNT",
    "AUTO_PAIR_MIN_VOLUME_USD",
    "AUTO_PAIR_MAX_SPREAD_PCT",
    "AUTO_PAIR_REFRESH_MINUTES",
    "AUTO_PAIR_ALLOWLIST_RAW",
    "AUTO_PAIR_EXCLUDE_RAW",
}


async def load_overrides(db: AsyncSession) -> dict[str, str]:
    result = await db.execute(select(SettingsOverride).order_by(SettingsOverride.key))
    rows = result.scalars().all()
    return {row.key: row.value for row in rows}


async def get_runtime_settings(db: AsyncSession) -> Settings:
    base = get_settings()
    overrides = await load_overrides(db)
    parsed_updates: dict[str, Any] = {}
    for key, raw_value in overrides.items():
        if key not in base.model_fields:
            continue
        parsed_updates[key] = _parse_value(base, key, raw_value)
    return base.model_copy(update=parsed_updates)


async def set_override(db: AsyncSession, key: str, value: str, set_by: str, description: str | None = None) -> None:
    result = await db.execute(select(SettingsOverride).where(SettingsOverride.key == key))
    row = result.scalar_one_or_none()
    if row is None:
        row = SettingsOverride(key=key, value=value, set_by=set_by, description=description)
        db.add(row)
    else:
        row.value = value
        row.set_by = set_by
        if description is not None:
            row.description = description


async def delete_override(db: AsyncSession, key: str) -> None:
    result = await db.execute(select(SettingsOverride).where(SettingsOverride.key == key))
    row = result.scalar_one_or_none()
    if row is not None:
        await db.delete(row)


async def get_serialized_settings(db: AsyncSession) -> list[dict[str, Any]]:
    runtime = await get_runtime_settings(db)
    overrides = await load_overrides(db)
    serialized: list[dict[str, Any]] = []
    for item in EDITABLE_SETTINGS:
        serialized.append(
            {
                "key": item.key,
                "label": item.label,
                "description": item.description,
                "section": item.section,
                "field_type": item.field_type,
                "restart_required": item.restart_required,
                "value": _stringify_value(runtime, item.key),
                "is_overridden": item.key in overrides,
            }
        )
    return serialized


def validate_override_value(settings: Settings, key: str, raw_value: str) -> str:
    value = raw_value.strip()
    if not value:
        raise ValueError("Значение не может быть пустым.")

    parsed = _parse_value(settings, key, value)

    if key == "TRADING_PAIRS_RAW":
        pairs = settings.model_copy(update={"TRADING_PAIRS_RAW": value}).TRADING_PAIRS
        if not pairs:
            raise ValueError("Укажите хотя бы одну торговую пару.")
        return ",".join(pairs)

    if key == "CANDLE_TIMEFRAME":
        allowed = {"1m", "5m", "15m", "1h", "4h"}
        if parsed not in allowed:
            raise ValueError(f"Допустимые таймфреймы: {', '.join(sorted(allowed))}.")

    if key == "HTF_TIMEFRAMES_RAW":
        allowed = {"1m", "5m", "15m", "1h", "4h"}
        values = settings.model_copy(update={"HTF_TIMEFRAMES_RAW": value}).HTF_TIMEFRAMES
        if not values:
            raise ValueError("Укажите хотя бы один старший таймфрейм.")
        invalid = [item for item in values if item not in allowed]
        if invalid:
            raise ValueError(f"Недопустимые таймфреймы: {', '.join(invalid)}.")
        normalized = []
        for item in values:
            if item != settings.CANDLE_TIMEFRAME and item not in normalized:
                normalized.append(item)
        if not normalized:
            raise ValueError("Старшие таймфреймы должны отличаться от основного таймфрейма.")
        return ",".join(normalized)

    if key in {"SCHEDULE_INTERVAL_MINUTES", "CANDLE_LIMIT", "MAX_TRADES_PER_DAY", "MAX_OPEN_POSITIONS", "COOLDOWN_MINUTES", "RSI_PERIOD", "MACD_FAST", "MACD_SLOW", "MACD_SIGNAL", "ATR_PERIOD", "ADX_PERIOD", "AUTO_PAIR_COUNT", "AUTO_PAIR_REFRESH_MINUTES", "SYMBOL_LOSS_STREAK_LIMIT", "SYMBOL_COOL_OFF_MINUTES", "GLOBAL_LOSS_STREAK_LIMIT", "GLOBAL_COOL_OFF_MINUTES", "STOP_LOOKBACK_CANDLES", "LIVE_MAX_OPEN_POSITIONS", "LIVE_COOLDOWN_MINUTES", "LLM_MAX_DAILY_TOKENS", "BREAK_EVEN_MIN_HOLD_MINUTES"}:
        if int(parsed) <= 0:
            if key == "LLM_MAX_DAILY_TOKENS" and int(parsed) == 0:
                return _stringify_parsed_value(parsed)
            raise ValueError("Число должно быть больше нуля.")

    if key in {"MIN_POSITION_SIZE_PCT", "MAX_POSITION_SIZE_PCT", "MAX_DAILY_LOSS_PCT", "MIN_CONFIDENCE", "MAX_RISK_PER_TRADE_PCT", "LIVE_MIN_CONFIDENCE", "LIVE_MAX_POSITION_SIZE_PCT", "LIVE_MAX_DAILY_LOSS_PCT", "LIVE_MAX_RISK_PER_TRADE_PCT", "MIN_SETUP_SCORE", "HIGH_SELECTIVITY_MIN_SETUP_SCORE", "LIVE_MIN_SETUP_SCORE", "LIVE_HIGH_SELECTIVITY_MIN_SETUP_SCORE", "SHORT_SETUP_SCORE_PREMIUM", "LIVE_SHORT_SETUP_SCORE_PREMIUM", "CHASE_ENTRY_ATR_FRACTION", "CHASE_ENTRY_BB_PCT", "TREND_RUNNER_MIN_SETUP_SCORE", "TREND_RUNNER_SIZE_BOOST", "MIN_BODY_TO_RANGE_RATIO", "MAX_OPPOSITE_WICK_RATIO", "MIN_CLOSE_LOCATION_LONG", "MAX_CLOSE_LOCATION_SHORT", "SETUP_SCORE_WEIGHT_TREND_STRENGTH", "SETUP_SCORE_WEIGHT_CANDLE_QUALITY"}:
        if not (0 < float(parsed) <= 1):
            raise ValueError("Значение должно быть в диапазоне (0, 1].")

    if key == "CHASE_ENTRY_STOCH_THRESHOLD" and not (0 < float(parsed) <= 100):
        raise ValueError("Порог StochRSI должен быть в диапазоне (0, 100].")

    if key == "LLM_MAX_DAILY_COST_USD" and float(parsed) < 0:
        raise ValueError("Дневной LLM-бюджет не может быть отрицательным.")

    if key == "TRADING_LEVERAGE":
        if not (1 <= float(parsed) <= 100):
            raise ValueError("Плечо должно быть в диапазоне от 1 до 100.")

    if key in {"MIN_DYNAMIC_LEVERAGE", "MAX_DYNAMIC_LEVERAGE"}:
        if not (1 <= float(parsed) <= 100):
            raise ValueError("Авто-плечо должно быть в диапазоне от 1 до 100.")

    if key == "AUTO_PAIR_MIN_VOLUME_USD" and float(parsed) < 0:
        raise ValueError("Объём не может быть отрицательным.")

    if key in {"AUTO_PAIR_MAX_SPREAD_PCT", "MAX_ENTRY_SPREAD_PCT", "MAX_ENTRY_ATR_PCT", "MIN_ADX", "STRONG_ADX", "MIN_EMA_STACK_SPREAD_PCT"} and float(parsed) <= 0:
        raise ValueError("Спред должен быть больше нуля.")

    if key == "MIN_BALANCE_USDT" and float(parsed) < 0:
        raise ValueError("Баланс не может быть отрицательным.")

    if key in {"ATR_STOP_MULTIPLIER", "ATR_TP_MULTIPLIER", "STOP_STRUCTURE_BUFFER_ATR", "BREAK_EVEN_TRIGGER_R", "TREND_RUNNER_MIN_VOLUME_PCT", "TREND_RUNNER_REWARD_TO_RISK", "TREND_RUNNER_BREAK_EVEN_TRIGGER_R", "TREND_RUNNER_TRAIL_TRIGGER_R", "TREND_RUNNER_TRAIL_LOCK_R", "AUTO_PAIR_MIN_EXECUTION_HEADROOM"} and float(parsed) <= 0:
        raise ValueError("Множитель должен быть больше нуля.")

    if key in {"BREAK_EVEN_OFFSET_R", "TREND_RUNNER_BREAK_EVEN_OFFSET_R"} and float(parsed) < 0:
        raise ValueError("Buffer безубытка не может быть отрицательным.")

    if key == "MIN_POSITION_SIZE_PCT":
        max_pct = settings.MAX_POSITION_SIZE_PCT
        if float(parsed) > float(max_pct):
            raise ValueError("Минимальная доля депозита не может быть выше максимальной.")

    if key == "MAX_POSITION_SIZE_PCT":
        min_pct = settings.MIN_POSITION_SIZE_PCT
        if float(parsed) < float(min_pct):
            raise ValueError("Максимальная доля депозита не может быть ниже минимальной.")

    if key == "MIN_DYNAMIC_LEVERAGE":
        max_lev = settings.MAX_DYNAMIC_LEVERAGE
        if float(parsed) > float(max_lev):
            raise ValueError("Минимальное авто-плечо не может быть выше максимального.")

    if key == "MAX_DYNAMIC_LEVERAGE":
        min_lev = settings.MIN_DYNAMIC_LEVERAGE
        if float(parsed) < float(min_lev):
            raise ValueError("Максимальное авто-плечо не может быть ниже минимального.")

    if key == "EMA_PERIODS_RAW":
        periods = settings.model_copy(update={"EMA_PERIODS_RAW": value}).EMA_PERIODS
        if not periods:
            raise ValueError("Укажите хотя бы один период EMA.")
        if any(period <= 0 for period in periods):
            raise ValueError("Периоды EMA должны быть больше нуля.")
        return ",".join(str(period) for period in periods)

    if key in {"AUTO_PAIR_ALLOWLIST_RAW", "AUTO_PAIR_EXCLUDE_RAW"}:
        field_name = "AUTO_PAIR_ALLOWLIST_RAW" if key == "AUTO_PAIR_ALLOWLIST_RAW" else "AUTO_PAIR_EXCLUDE_RAW"
        pairs = (
            settings.model_copy(update={field_name: value}).AUTO_PAIR_ALLOWLIST
            if key == "AUTO_PAIR_ALLOWLIST_RAW"
            else settings.model_copy(update={field_name: value}).AUTO_PAIR_EXCLUDE
        )
        return ",".join(pairs)

    return _stringify_parsed_value(parsed)


def _parse_value(settings: Settings, key: str, raw_value: str) -> Any:
    annotation = settings.model_fields[key].annotation
    value = raw_value.strip()

    if annotation is bool:
        return value.lower() in {"1", "true", "yes", "on"}
    if annotation is int:
        return int(value)
    if annotation is float:
        return float(value)
    if annotation is TradingMode:
        return TradingMode(value)
    return value


def _stringify_value(settings: Settings, key: str) -> str:
    value = getattr(settings, key)
    return _stringify_parsed_value(value)


def _stringify_parsed_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, TradingMode):
        return value.value
    return str(value)
