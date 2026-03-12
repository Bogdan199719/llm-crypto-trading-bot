"""
Assembles a structured MarketSnapshot dict from raw market data + indicators.
This dict is both stored in the DB and sent to the LLM as the user message.
"""
from datetime import datetime, timezone

import pandas as pd

from app.services.indicator_service import IndicatorService
from app.services.exchange_service import ExchangeService
from app.utils.logging_config import get_logger

logger = get_logger(__name__)


class SignalBuilder:
    def __init__(self, indicator_service: IndicatorService):
        self._indicators = indicator_service

    def build_snapshot(
        self,
        symbol: str,
        ohlcv_df: pd.DataFrame,
        indicators: dict,
        ticker: dict,
        active_positions: list[dict] | None = None,
        current_symbol_position: dict | None = None,
        higher_timeframe_context: dict[str, dict] | None = None,
        derivatives_context: dict | None = None,
        news_macro_context: dict | None = None,
        reflection_context: dict | None = None,
        open_positions_count: int = 0,
        daily_trade_count: int = 0,
        balance_usdt: float = 0.0,
        mode: str = "DRY_RUN",
    ) -> dict:
        """
        Build a complete market snapshot dict.
        This is the single source of truth fed to both DB and DeepSeek.
        """
        last = ohlcv_df.iloc[-1]

        # Last 5 candles for pattern context (OHLCV as list of dicts)
        recent = (
            ohlcv_df.tail(5)
            .reset_index()
        )
        first_col = recent.columns[0]
        recent = recent.rename(columns={first_col: "time"})[["time", "open", "high", "low", "close", "volume"]]
        recent["time"] = recent["time"].astype(str)
        recent_candles = recent.to_dict("records")

        # Trend context from EMAs
        trend = self._indicators.get_trend_description(indicators)

        # RSI zone interpretation
        rsi = indicators.get("rsi")
        rsi_zone = "neutral"
        if rsi is not None:
            if rsi >= 70:
                rsi_zone = "overbought"
            elif rsi <= 30:
                rsi_zone = "oversold"

        snapshot = {
            "meta": {
                "symbol": symbol,
                "mode": mode,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "candle_time": str(ohlcv_df.index[-1]),
            },
            "price": {
                "current": ticker.get("last", float(last["close"])),
                "bid": ticker.get("bid"),
                "ask": ticker.get("ask"),
                "spread_pct": round(
                    ExchangeService.compute_spread_pct(
                        float(ticker.get("last") or float(last["close"])),
                        float(ticker.get("bid") or 0.0),
                        float(ticker.get("ask") or 0.0),
                    ),
                    4,
                ),
                "open": float(last["open"]),
                "high": float(last["high"]),
                "low": float(last["low"]),
                "close": float(last["close"]),
                "volume": float(last["volume"]),
                "change_24h_pct": ticker.get("change_pct"),
            },
            "indicators": {
                **indicators,
                "trend": trend,
                "rsi_zone": rsi_zone,
                "market_regime": self._infer_market_regime(
                    trend,
                    indicators.get("atr_pct"),
                    indicators.get("adx"),
                    indicators.get("ema_stack_spread_pct"),
                ),
            },
            "derivatives": derivatives_context or {},
            "news_macro": news_macro_context or {},
            "higher_timeframes": higher_timeframe_context or {},
            "reflection": reflection_context or {},
            "recent_candles": recent_candles,
            "portfolio": {
                "balance_usdt": round(balance_usdt, 2),
                "open_positions": open_positions_count,
                "active_positions": active_positions or [],
                "current_symbol_position": current_symbol_position,
                "symbol_position_open": any(
                    str((pos or {}).get("symbol") or "").upper() == symbol.upper()
                    for pos in (active_positions or [])
                ),
                "daily_trade_count": daily_trade_count,
            },
        }

        logger.debug(
            "snapshot_built",
            symbol=symbol,
            price=snapshot["price"]["current"],
            trend=trend,
            rsi=rsi,
        )
        return snapshot

    def _infer_market_regime(
        self,
        trend: str,
        atr_pct: float | None,
        adx: float | None,
        ema_stack_spread_pct: float | None,
    ) -> str:
        if atr_pct is not None and atr_pct >= 5.0:
            return "high_volatility"
        if adx is not None and adx < 16 and (ema_stack_spread_pct or 0.0) < 0.12:
            return "range"
        if trend in {"strong_uptrend", "strong_downtrend"}:
            if adx is not None and adx < 17 and (ema_stack_spread_pct or 0.0) < 0.18:
                return "range"
            return "trend"
        if adx is not None and adx < 15:
            return "range"
        if trend == "unknown":
            return "unknown"
        return "range"
