"""
Collects additional market context beyond candles/indicators.
The goal is to give the LLM a richer view of derivatives positioning and crowd state.
"""
from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request

from app.config import Settings
from app.utils.logging_config import get_logger

logger = get_logger(__name__)


class MarketContextService:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._base_url = "https://api.bybit.com"

    @staticmethod
    def _safe_float(value, default: float = 0.0) -> float:
        try:
            if value in (None, ""):
                return default
            return float(value)
        except (TypeError, ValueError):
            return default

    def _fetch_json(self, path: str, params: dict[str, str]) -> dict:
        url = f"{self._base_url}{path}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    async def _fetch_json_async(self, path: str, params: dict[str, str]) -> dict:
        return await asyncio.to_thread(self._fetch_json, path, params)

    def _build_orderbook_metrics(self, payload: dict) -> dict:
        result = payload.get("result", {}) or {}
        bids = result.get("b") or result.get("bids") or []
        asks = result.get("a") or result.get("asks") or []

        def _aggregate(levels: list, limit: int) -> tuple[float, float]:
            total_size = 0.0
            total_notional = 0.0
            for level in levels[:limit]:
                if not isinstance(level, (list, tuple)) or len(level) < 2:
                    continue
                price = self._safe_float(level[0])
                size = self._safe_float(level[1])
                total_size += size
                total_notional += price * size
            return total_size, total_notional

        bid_size_5, bid_notional_5 = _aggregate(bids, 5)
        ask_size_5, ask_notional_5 = _aggregate(asks, 5)
        total_size_5 = bid_size_5 + ask_size_5
        total_notional_5 = bid_notional_5 + ask_notional_5
        best_bid = self._safe_float(bids[0][0]) if bids else 0.0
        best_ask = self._safe_float(asks[0][0]) if asks else 0.0
        mid_price = (best_bid + best_ask) / 2 if best_bid > 0 and best_ask > 0 else 0.0
        spread_bps = ((best_ask - best_bid) / mid_price * 10000) if mid_price > 0 else 0.0
        imbalance_top5 = ((bid_size_5 - ask_size_5) / total_size_5) if total_size_5 > 0 else 0.0

        return {
            "best_bid": round(best_bid, 8),
            "best_ask": round(best_ask, 8),
            "spread_bps": round(spread_bps, 4),
            "bid_size_top5": round(bid_size_5, 6),
            "ask_size_top5": round(ask_size_5, 6),
            "depth_notional_usd_top5": round(total_notional_5, 2),
            "imbalance_top5": round(imbalance_top5, 4),
        }

    def _build_trade_flow_metrics(self, payload: dict) -> dict:
        trades = (payload.get("result", {}) or {}).get("list", []) or []
        buy_size = 0.0
        sell_size = 0.0
        buy_notional = 0.0
        sell_notional = 0.0
        for trade in trades[:50]:
            side = str(trade.get("side") or "").upper()
            size = self._safe_float(trade.get("size"))
            price = self._safe_float(trade.get("price"))
            notional = size * price
            if side == "BUY":
                buy_size += size
                buy_notional += notional
            elif side == "SELL":
                sell_size += size
                sell_notional += notional
        total_size = buy_size + sell_size
        buy_ratio = buy_size / total_size if total_size > 0 else 0.5
        imbalance = ((buy_size - sell_size) / total_size) if total_size > 0 else 0.0
        return {
            "buy_ratio": round(buy_ratio, 4),
            "sell_ratio": round(1.0 - buy_ratio, 4),
            "imbalance": round(imbalance, 4),
            "buy_notional_usd": round(buy_notional, 2),
            "sell_notional_usd": round(sell_notional, 2),
            "sample_size": min(len(trades), 50),
        }

    async def get_derivatives_context(self, symbol: str) -> dict:
        """
        Returns a compact derivatives context block for the LLM.
        Failures are tolerated and converted into an empty payload.
        """
        try:
            oi_payload, funding_payload, ratio_payload, premium_payload, ticker_payload, orderbook_payload, trades_payload = await asyncio.gather(
                self._fetch_json_async(
                    "/v5/market/open-interest",
                    {"category": "linear", "symbol": symbol, "intervalTime": "5min", "limit": "2"},
                ),
                self._fetch_json_async(
                    "/v5/market/funding/history",
                    {"category": "linear", "symbol": symbol, "limit": "3"},
                ),
                self._fetch_json_async(
                    "/v5/market/account-ratio",
                    {"category": "linear", "symbol": symbol, "period": "5min", "limit": "3"},
                ),
                self._fetch_json_async(
                    "/v5/market/premium-index-price-kline",
                    {"category": "linear", "symbol": symbol, "interval": "5", "limit": "3"},
                ),
                self._fetch_json_async(
                    "/v5/market/tickers",
                    {"category": "linear", "symbol": symbol},
                ),
                self._fetch_json_async(
                    "/v5/market/orderbook",
                    {"category": "linear", "symbol": symbol, "limit": "50"},
                ),
                self._fetch_json_async(
                    "/v5/market/recent-trade",
                    {"category": "linear", "symbol": symbol, "limit": "50"},
                ),
            )

            oi = oi_payload.get("result", {}).get("list", [])
            funding = funding_payload.get("result", {}).get("list", [])
            ratio = ratio_payload.get("result", {}).get("list", [])
            premium = premium_payload.get("result", {}).get("list", [])
            ticker = (ticker_payload.get("result", {}) or {}).get("list", [])
            ticker_row = ticker[0] if ticker else {}
            orderbook_metrics = self._build_orderbook_metrics(orderbook_payload)
            trade_flow = self._build_trade_flow_metrics(trades_payload)

            latest_oi = float((oi[0] or {}).get("openInterest", 0.0)) if oi else 0.0
            prev_oi = float((oi[1] or {}).get("openInterest", 0.0)) if len(oi) > 1 else 0.0
            oi_change_pct = ((latest_oi - prev_oi) / prev_oi * 100) if prev_oi > 0 else 0.0

            latest_ratio = ratio[0] if ratio else {}
            latest_funding = funding[0] if funding else {}
            latest_premium = premium[0] if premium else []
            premium_close = float(latest_premium[4]) if len(latest_premium) >= 5 else 0.0
            mark_price = self._safe_float(ticker_row.get("markPrice"))
            index_price = self._safe_float(ticker_row.get("indexPrice"))
            last_price = self._safe_float(ticker_row.get("lastPrice"))
            basis_pct = ((mark_price - index_price) / index_price * 100) if index_price > 0 else 0.0
            premium_vs_mark_pct = ((premium_close / mark_price) * 100) if mark_price > 0 else 0.0
            funding_rate = self._safe_float(latest_funding.get("fundingRate"))
            crowd_buy_ratio = self._safe_float(latest_ratio.get("buyRatio"))
            crowd_sell_ratio = self._safe_float(latest_ratio.get("sellRatio"))

            context = {
                "oi_change_5m_pct": round(oi_change_pct, 4),
                "crowd_buy_ratio": round(crowd_buy_ratio, 4),
                "crowd_sell_ratio": round(crowd_sell_ratio, 4),
                "funding_rate": round(funding_rate, 6),
                "premium_close": round(premium_close, 6),
                "premium_vs_mark_pct": round(premium_vs_mark_pct, 6),
                "mark_price": round(mark_price, 8),
                "index_price": round(index_price, 8),
                "last_price": round(last_price, 8),
                "basis_pct": round(basis_pct, 5),
                "orderbook_imbalance_top5": orderbook_metrics["imbalance_top5"],
                "orderbook_depth_usd_top5": orderbook_metrics["depth_notional_usd_top5"],
                "orderbook_spread_bps": orderbook_metrics["spread_bps"],
                "taker_buy_ratio": trade_flow["buy_ratio"],
                "taker_sell_ratio": trade_flow["sell_ratio"],
                "taker_flow_imbalance": trade_flow["imbalance"],
                "recent_trade_buy_notional_usd": trade_flow["buy_notional_usd"],
                "recent_trade_sell_notional_usd": trade_flow["sell_notional_usd"],
                "open_interest": {
                    "current": round(latest_oi, 4),
                    "change_pct_5m": round(oi_change_pct, 4),
                },
                "crowd": {
                    "buy_ratio": round(crowd_buy_ratio, 4),
                    "sell_ratio": round(crowd_sell_ratio, 4),
                },
                "funding": {
                    "last_rate": round(funding_rate, 6),
                },
                "premium": {
                    "close": round(premium_close, 6),
                    "vs_mark_pct": round(premium_vs_mark_pct, 6),
                },
                "prices": {
                    "mark": round(mark_price, 8),
                    "index": round(index_price, 8),
                    "last": round(last_price, 8),
                    "basis_pct": round(basis_pct, 5),
                },
                "orderbook": orderbook_metrics,
                "trade_flow": trade_flow,
                "source": {
                    "exchange": "bybit",
                    "api": "v5",
                },
            }
            logger.debug("derivatives_context_built", symbol=symbol, context=context)
            return context
        except Exception as e:
            logger.warning("derivatives_context_failed", symbol=symbol, error=str(e))
            return {}
