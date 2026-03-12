"""
Technical indicator calculation using pandas-ta.
Pure synchronous computation — fast, no I/O.
"""
import pandas as pd
import pandas_ta as ta  # noqa: F401 — registers .ta accessor on DataFrame

from app.config import Settings
from app.utils.logging_config import get_logger

logger = get_logger(__name__)

# Minimum candles needed for all indicators to be non-NaN
MIN_CANDLES = 55  # EMA-50 needs 50+, MACD needs 26+


class IndicatorService:
    def calculate(self, df: pd.DataFrame, settings: Settings) -> dict:
        """
        Calculate all technical indicators from OHLCV DataFrame.
        Returns a flat dict of indicator values from the most recent candle.
        Returns dict with None values if not enough candles.
        """
        if len(df) < MIN_CANDLES:
            logger.warning(
                "insufficient_candles",
                available=len(df),
                required=MIN_CANDLES,
            )
            return self._empty_indicators()

        # Work on a copy to avoid modifying the original
        df = df.copy()
        typical_price = (df["high"] + df["low"] + df["close"]) / 3.0
        volume = df["volume"].clip(lower=0.0)
        utc_index = df.index.tz_localize("UTC") if df.index.tz is None else df.index.tz_convert("UTC")
        session_key = utc_index.strftime("%Y-%m-%d")
        cumulative_price_volume = (typical_price * volume).groupby(session_key).cumsum()
        cumulative_volume = volume.groupby(session_key).cumsum()
        df["session_vwap"] = cumulative_price_volume.div(cumulative_volume.where(cumulative_volume > 0))

        # RSI
        df.ta.rsi(length=settings.RSI_PERIOD, append=True)

        # EMAs
        for period in settings.EMA_PERIODS:
            df.ta.ema(length=period, append=True)

        # MACD
        df.ta.macd(
            fast=settings.MACD_FAST,
            slow=settings.MACD_SLOW,
            signal=settings.MACD_SIGNAL,
            append=True,
        )

        # ATR
        df.ta.atr(length=settings.ATR_PERIOD, append=True)
        df.ta.adx(length=settings.ADX_PERIOD, append=True)

        # Bollinger Bands (20, 2)
        df.ta.bbands(length=20, std=2.0, append=True)

        # Stochastic RSI (14, 14, 3, 3)
        df.ta.stochrsi(length=14, rsi_length=14, k=3, d=3, append=True)

        last = df.iloc[-1]
        prev = df.iloc[-2]
        volume_avg = df["volume"].rolling(20).mean().iloc[-1]

        # Compute volume change percentage vs prior candle
        prev_vol = float(prev["volume"]) if float(prev["volume"]) > 0 else 1.0
        volume_change_pct = (float(last["volume"]) - prev_vol) / prev_vol * 100.0
        volume_vs_avg_pct = (
            (float(last["volume"]) - float(volume_avg)) / float(volume_avg) * 100.0
            if float(volume_avg) > 0 else 0.0
        )

        # Build result dict safely (handle potential NaN)
        def safe(val) -> float | None:
            try:
                v = float(val)
                return None if pd.isna(v) else round(v, 8)
            except (TypeError, ValueError):
                return None

        atr = safe(last.get(f"ATRr_{settings.ATR_PERIOD}"))
        close_price = safe(last.get("close"))
        atr_pct = round((atr / close_price) * 100.0, 4) if atr is not None and close_price is not None and close_price > 0 else None
        adx = safe(last.get(f"ADX_{settings.ADX_PERIOD}"))

        # Bollinger Bands derived values
        bb_upper = safe(last.get("BBU_20_2.0_2.0"))
        bb_mid   = safe(last.get("BBM_20_2.0_2.0"))
        bb_lower = safe(last.get("BBL_20_2.0_2.0"))
        bb_width = safe(last.get("BBB_20_2.0_2.0"))   # band width % (volatility squeeze)
        bb_pct   = safe(last.get("BBP_20_2.0_2.0"))   # %B: 0=at lower, 1=at upper

        # Stochastic RSI
        stochrsi_k = safe(last.get("STOCHRSIk_14_14_3_3"))
        stochrsi_d = safe(last.get("STOCHRSId_14_14_3_3"))
        ema_9 = safe(last.get("EMA_9"))
        ema_21 = safe(last.get("EMA_21"))
        ema_50 = safe(last.get("EMA_50"))
        session_vwap = safe(last.get("session_vwap"))

        candle_range = float(last["high"]) - float(last["low"])
        body_size = abs(float(last["close"]) - float(last["open"]))
        upper_wick = float(last["high"]) - max(float(last["open"]), float(last["close"]))
        lower_wick = min(float(last["open"]), float(last["close"])) - float(last["low"])
        body_to_range_ratio = round(body_size / candle_range, 4) if candle_range > 0 else None
        close_location = round((float(last["close"]) - float(last["low"])) / candle_range, 4) if candle_range > 0 else None
        upper_wick_ratio = round(upper_wick / candle_range, 4) if candle_range > 0 else None
        lower_wick_ratio = round(lower_wick / candle_range, 4) if candle_range > 0 else None
        ema_stack_spread_pct = None
        if None not in (ema_9, ema_21, ema_50) and close_price and close_price > 0:
            ema_stack_spread_pct = round(
                ((abs(ema_9 - ema_21) + abs(ema_21 - ema_50)) / close_price) * 100.0,
                4,
            )
        vwap_distance_pct = None
        if session_vwap is not None and close_price and close_price > 0:
            vwap_distance_pct = round(((close_price - session_vwap) / close_price) * 100.0, 4)
        bb_squeeze = bb_width is not None and bb_width <= 6.0

        result = {
            "rsi": safe(last.get(f"RSI_{settings.RSI_PERIOD}")),
            "macd": safe(last.get(f"MACD_{settings.MACD_FAST}_{settings.MACD_SLOW}_{settings.MACD_SIGNAL}")),
            "macd_signal": safe(last.get(f"MACDs_{settings.MACD_FAST}_{settings.MACD_SLOW}_{settings.MACD_SIGNAL}")),
            "macd_hist": safe(last.get(f"MACDh_{settings.MACD_FAST}_{settings.MACD_SLOW}_{settings.MACD_SIGNAL}")),
            "atr": atr,
            "atr_pct": atr_pct,
            "adx": adx,
            "volume_change_pct": round(volume_change_pct, 2),
            "volume_vs_avg_pct": round(volume_vs_avg_pct, 2),
            "session_vwap": session_vwap,
            "vwap_distance_pct": vwap_distance_pct,
            "bb_squeeze": bb_squeeze,
            # Bollinger Bands
            "bb_upper": bb_upper,
            "bb_mid": bb_mid,
            "bb_lower": bb_lower,
            "bb_width": bb_width,   # узкий < 5% = сжатие перед движением
            "bb_pct": bb_pct,       # < 0.2 = у нижней полосы, > 0.8 = у верхней
            # Stochastic RSI
            "stochrsi_k": stochrsi_k,
            "stochrsi_d": stochrsi_d,
            "body_to_range_ratio": body_to_range_ratio,
            "close_location": close_location,
            "upper_wick_ratio": upper_wick_ratio,
            "lower_wick_ratio": lower_wick_ratio,
            "ema_stack_spread_pct": ema_stack_spread_pct,
        }

        # Add each EMA period
        for period in settings.EMA_PERIODS:
            result[f"ema_{period}"] = safe(last.get(f"EMA_{period}"))

        logger.debug(
            "indicators_calculated",
            rsi=result["rsi"],
            atr=result["atr"],
        )
        return result

    def _empty_indicators(self) -> dict:
        return {
            "rsi": None,
            "macd": None,
            "macd_signal": None,
            "macd_hist": None,
            "atr": None,
            "atr_pct": None,
            "adx": None,
            "volume_change_pct": None,
            "volume_vs_avg_pct": None,
            "session_vwap": None,
            "vwap_distance_pct": None,
            "bb_squeeze": None,
            "ema_9": None,
            "ema_21": None,
            "ema_50": None,
            "bb_upper": None,
            "bb_mid": None,
            "bb_lower": None,
            "bb_width": None,
            "bb_pct": None,
            "stochrsi_k": None,
            "stochrsi_d": None,
            "body_to_range_ratio": None,
            "close_location": None,
            "upper_wick_ratio": None,
            "lower_wick_ratio": None,
            "ema_stack_spread_pct": None,
        }

    def get_trend_description(self, indicators: dict) -> str:
        """
        Return a human-readable trend description based on EMA alignment.
        Used for enriching the LLM prompt.
        """
        ema_9 = indicators.get("ema_9")
        ema_21 = indicators.get("ema_21")
        ema_50 = indicators.get("ema_50")

        if None in (ema_9, ema_21, ema_50):
            return "unknown"

        if ema_9 > ema_21 > ema_50:
            return "strong_uptrend"
        elif ema_9 < ema_21 < ema_50:
            return "strong_downtrend"
        elif ema_9 > ema_21 and ema_21 < ema_50:
            return "potential_reversal_up"
        elif ema_9 < ema_21 and ema_21 > ema_50:
            return "potential_reversal_down"
        else:
            return "ranging"
