"""
Exchange service: CCXT for market data, pybit for order execution.
All ccxt calls are sync — wrapped in run_in_executor to avoid blocking the event loop.
"""
import asyncio
import math
from typing import Optional

import ccxt
import pandas as pd
from pybit.unified_trading import HTTP
from tenacity import retry, stop_after_attempt, wait_exponential

from app.config import Settings
from app.utils.exceptions import ExchangeConnectionError, ExchangeError
from app.utils.logging_config import get_logger

logger = get_logger(__name__)


class ExchangeService:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._ccxt_exchange: ccxt.Exchange | None = None
        self._pybit: Optional[HTTP] = None
        self._current_testnet: bool | None = None
        self._configure_clients(settings.BYBIT_TESTNET)

    def _configure_clients(self, use_testnet: bool) -> None:
        self._ccxt_exchange = ccxt.bybit(
            {
                "apiKey": self._settings.BYBIT_API_KEY,
                "secret": self._settings.BYBIT_API_SECRET,
                "enableRateLimit": True,
                "options": {"defaultType": "linear"},
            }
        )

        self._pybit = None
        if self._settings.BYBIT_API_KEY and self._settings.BYBIT_API_SECRET:
            self._pybit = HTTP(
                testnet=use_testnet,
                api_key=self._settings.BYBIT_API_KEY,
                api_secret=self._settings.BYBIT_API_SECRET,
            )

        self._current_testnet = use_testnet
        logger.info(
            "exchange_clients_configured",
            bybit_testnet=use_testnet,
            market_data_source="bybit_public_mainnet",
        )

    def _ensure_runtime(self, use_testnet: bool | None = None) -> None:
        desired = self._settings.BYBIT_TESTNET if use_testnet is None else use_testnet
        if self._ccxt_exchange is None or self._current_testnet != desired:
            self._configure_clients(desired)

    def _get_loop(self) -> asyncio.AbstractEventLoop:
        return asyncio.get_event_loop()

    async def _run_sync(self, func, *args, **kwargs):
        loop = self._get_loop()
        return await loop.run_in_executor(None, lambda: func(*args, **kwargs))

    async def _fetch_positions_raw(self, **params) -> dict:
        return await self._run_sync(self._pybit.get_positions, **params)

    @staticmethod
    def _safe_float(value, default: float = 0.0) -> float:
        try:
            if value in (None, ""):
                return default
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def is_position_absent_error(error: Exception | str) -> bool:
        message = str(error).lower()
        absent_tokens = (
            "position is zero",
            "position not exists",
            "position not exist",
            "current position is zero",
            "no position",
            "not enough position",
            "reduce-only rule not satisfied",
            "cannot set tp/sl",
            "position status error",
        )
        return any(token in message for token in absent_tokens)

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    async def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "15m",
        limit: int = 100,
        use_testnet: bool | None = None,
    ) -> pd.DataFrame:
        self._ensure_runtime(use_testnet)
        try:
            raw = await self._run_sync(
                self._ccxt_exchange.fetch_ohlcv, symbol, timeframe, limit=limit
            )
            df = pd.DataFrame(
                raw, columns=["timestamp", "open", "high", "low", "close", "volume"]
            )
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
            df = df.set_index("timestamp")
            logger.debug("ohlcv_fetched", symbol=symbol, timeframe=timeframe, candles=len(df))
            return df
        except ccxt.NetworkError as e:
            raise ExchangeConnectionError(f"Network error fetching OHLCV for {symbol}: {e}") from e
        except ccxt.ExchangeError as e:
            raise ExchangeError(f"Exchange error fetching OHLCV for {symbol}: {e}") from e

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    async def fetch_ticker(self, symbol: str, use_testnet: bool | None = None) -> dict:
        self._ensure_runtime(use_testnet)
        try:
            ticker = await self._run_sync(self._ccxt_exchange.fetch_ticker, symbol)
            return {
                "symbol": symbol,
                "last": ticker.get("last", 0.0),
                "bid": ticker.get("bid", 0.0),
                "ask": ticker.get("ask", 0.0),
                "volume": ticker.get("baseVolume", 0.0),
                "change_pct": ticker.get("percentage", 0.0),
            }
        except ccxt.NetworkError as e:
            raise ExchangeConnectionError(f"Network error fetching ticker for {symbol}: {e}") from e
        except ccxt.ExchangeError as e:
            raise ExchangeError(f"Exchange error fetching ticker for {symbol}: {e}") from e

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    async def get_balance(
        self,
        mode: str,
        dry_run_balance: float,
        use_testnet: bool | None = None,
    ) -> dict[str, float]:
        if mode == "DRY_RUN":
            return {"USDT": dry_run_balance}

        self._ensure_runtime(use_testnet)
        if self._pybit is None:
            return {"USDT": 0.0}

        try:
            response = await self._run_sync(
                self._pybit.get_wallet_balance, accountType="UNIFIED"
            )
            result = {}
            for item in response.get("result", {}).get("list", []):
                account_type = item.get("accountType", "UNKNOWN")
                total_available_balance = self._safe_float(item.get("totalAvailableBalance"))
                for coin_data in item.get("coin", []):
                    coin = coin_data.get("coin", "")
                    available = self._safe_float(coin_data.get("availableToWithdraw"))
                    if available <= 0:
                        # Bybit deprecated `availableToWithdraw` for UNIFIED accounts in 2025.
                        # Fall back to wallet/equity values so runtime risk checks can still work.
                        available = self._safe_float(coin_data.get("walletBalance"))
                    if available <= 0:
                        available = self._safe_float(coin_data.get("equity"))
                    if available <= 0 and coin == "USDT" and total_available_balance > 0:
                        available = total_available_balance
                    result[coin] = available
                logger.debug(
                    "wallet_balance_loaded",
                    account_type=account_type,
                    coins=len(item.get("coin", [])),
                )
            return result
        except Exception as e:
            raise ExchangeError(f"Failed to fetch balance: {e}") from e

    @retry(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, min=2, max=5))
    async def place_market_order(
        self,
        symbol: str,
        side: str,
        qty: float,
        use_testnet: bool | None = None,
        reduce_only: bool = False,
        position_idx: int | None = None,
    ) -> dict:
        self._ensure_runtime(use_testnet)
        if self._pybit is None:
            raise ExchangeError("pybit client not initialized — missing API keys")

        params = {
            "category": "linear",
            "symbol": symbol,
            "side": side.capitalize(),
            "orderType": "Market",
            "qty": str(qty),
            "timeInForce": "IOC",
            "reduceOnly": reduce_only,
        }
        if position_idx is not None:
            params["positionIdx"] = position_idx

        try:
            response = await self._run_sync(self._pybit.place_order, **params)
            logger.info(
                "order_placed",
                symbol=symbol,
                side=side,
                qty=qty,
                reduce_only=reduce_only,
                position_idx=position_idx,
                response=response.get("result", {}),
            )
            return response
        except Exception as e:
            message = str(e)
            if "position idx not match position mode" in message.lower():
                fallback_position_idx = 0 if position_idx is not None else (1 if side.upper() == "BUY" else 2)
                params["positionIdx"] = fallback_position_idx
                response = await self._run_sync(self._pybit.place_order, **params)
                logger.info(
                    "order_placed_with_position_idx_retry",
                    symbol=symbol,
                    side=side,
                    qty=qty,
                    reduce_only=reduce_only,
                    position_idx=fallback_position_idx,
                    response=response.get("result", {}),
                )
                return response
            raise ExchangeError(f"Failed to place order {side} {qty} {symbol}: {e}") from e

    async def close_position_market(
        self,
        symbol: str,
        side: str,
        qty: float,
        use_testnet: bool | None = None,
    ) -> dict:
        close_side = "SELL" if side == "BUY" else "BUY"
        return await self.place_market_order(
            symbol=symbol,
            side=close_side,
            qty=qty,
            use_testnet=use_testnet,
            reduce_only=True,
        )

    async def set_trading_stop(
        self,
        symbol: str,
        take_profit: float,
        stop_loss: float,
        side: str,
        use_testnet: bool | None = None,
    ) -> dict:
        self._ensure_runtime(use_testnet)
        if self._pybit is None:
            raise ExchangeError("pybit client not initialized — missing API keys")

        position_idx = 1 if side.upper() == "BUY" else 2
        params = {
            "category": "linear",
            "symbol": symbol,
            "tpslMode": "Full",
            "positionIdx": position_idx,
            "takeProfit": str(take_profit),
            "stopLoss": str(stop_loss),
            "tpTriggerBy": "MarkPrice",
            "slTriggerBy": "MarkPrice",
        }
        try:
            response = await self._run_sync(
                self._pybit.set_trading_stop,
                **params,
            )
            logger.info(
                "trading_stop_set",
                symbol=symbol,
                side=side,
                position_idx=position_idx,
                take_profit=take_profit,
                stop_loss=stop_loss,
                response=response.get("result", {}),
            )
            return response
        except Exception as e:
            message = str(e)
            if self.is_position_absent_error(e):
                logger.warning(
                    "trading_stop_skipped_position_missing",
                    symbol=symbol,
                    side=side,
                    take_profit=take_profit,
                    stop_loss=stop_loss,
                    error=message,
                )
                return {"result": {"symbol": symbol, "status": "position_missing"}}
            if "position idx(1) not match position mode(0)" in message.lower() or "position idx(2) not match position mode(0)" in message.lower():
                params["positionIdx"] = 0
                response = await self._run_sync(
                    self._pybit.set_trading_stop,
                    **params,
                )
                logger.info(
                    "trading_stop_set_with_position_idx_retry",
                    symbol=symbol,
                    side=side,
                    position_idx=0,
                    take_profit=take_profit,
                    stop_loss=stop_loss,
                    response=response.get("result", {}),
                )
                return response
            raise ExchangeError(f"Failed to set trading stop for {symbol}: {e}") from e

    async def set_leverage(
        self,
        symbol: str,
        leverage: float,
        use_testnet: bool | None = None,
    ) -> dict:
        self._ensure_runtime(use_testnet)
        if self._pybit is None:
            raise ExchangeError("pybit client not initialized — missing API keys")

        normalized = max(1.0, float(leverage))
        try:
            response = await self._run_sync(
                self._pybit.set_leverage,
                category="linear",
                symbol=symbol,
                buyLeverage=str(normalized),
                sellLeverage=str(normalized),
            )
            logger.info(
                "leverage_set",
                symbol=symbol,
                leverage=normalized,
                response=response.get("result", {}),
            )
            return response
        except Exception as e:
            message = str(e)
            # Bybit may return a non-fatal error when leverage is already set to the requested value.
            benign_tokens = (
                "same to the current one",
                "110043",
                "not modified",
            )
            if any(token in message.lower() for token in benign_tokens):
                logger.info("leverage_already_set", symbol=symbol, leverage=normalized, error=message)
                return {"result": {"symbol": symbol, "leverage": normalized, "status": "unchanged"}}
            raise ExchangeError(f"Failed to set leverage {normalized}x for {symbol}: {e}") from e

    async def get_open_positions_exchange(
        self, symbol: str, use_testnet: bool | None = None
    ) -> list[dict]:
        positions_by_symbol = await self.get_all_open_positions_exchange(
            symbols=[symbol],
            use_testnet=use_testnet,
        )
        return positions_by_symbol.get(symbol, [])

    async def get_all_open_positions_exchange(
        self,
        symbols: list[str] | set[str] | tuple[str, ...] | None = None,
        use_testnet: bool | None = None,
    ) -> dict[str, list[dict]]:
        self._ensure_runtime(use_testnet)
        if self._pybit is None:
            return {}

        symbol_filter = {str(symbol) for symbol in (symbols or [])}
        cursor = None
        collected: dict[str, list[dict]] = {}

        try:
            while True:
                params = {
                    "category": "linear",
                    "settleCoin": "USDT",
                }
                if cursor:
                    params["cursor"] = cursor
                response = await self._fetch_positions_raw(**params)
                result = response.get("result", {}) or {}
                positions = result.get("list", []) or []
                for pos in positions:
                    symbol = str(pos.get("symbol") or "")
                    if symbol_filter and symbol not in symbol_filter:
                        continue
                    if float(pos.get("size") or 0.0) <= 0:
                        continue
                    collected.setdefault(symbol, []).append(pos)

                next_cursor = result.get("nextPageCursor")
                if not next_cursor or next_cursor == cursor:
                    break
                cursor = next_cursor
        except Exception as e:
            logger.warning("failed_to_fetch_exchange_positions", error=str(e))
            collected = {}

        # Bybit can occasionally return an empty settleCoin snapshot even when a position is open.
        # Probe requested symbols directly before treating the snapshot as unavailable.
        if symbol_filter and not collected:
            for symbol in sorted(symbol_filter):
                try:
                    response = await self._fetch_positions_raw(
                        category="linear",
                        symbol=symbol,
                    )
                    positions = ((response.get("result", {}) or {}).get("list", []) or [])
                    for pos in positions:
                        if str(pos.get("symbol") or "") != symbol:
                            continue
                        if float(pos.get("size") or 0.0) <= 0:
                            continue
                        collected.setdefault(symbol, []).append(pos)
                except Exception as e:
                    logger.debug("exchange_position_symbol_probe_failed", symbol=symbol, error=str(e))

        return collected

    async def get_symbol_lot_info(self, symbol: str, use_testnet: bool | None = None) -> dict:
        """
        Return lot constraints for the given symbol from exchange market info.
        qty_step: the minimum increment (e.g. 1.0 for DOGE, 0.001 for ETH).
        Returns {"min_qty": float, "qty_step": float, "min_notional": float}; defaults to 0.0 if unavailable.
        """
        self._ensure_runtime(use_testnet)
        try:
            if self._pybit is not None:
                response = await self._run_sync(
                    self._pybit.get_instruments_info,
                    category="linear",
                    symbol=symbol,
                )
                instruments = response.get("result", {}).get("list", [])
                if instruments:
                    lot_size_filter = (instruments[0] or {}).get("lotSizeFilter") or {}
                    min_qty = self._safe_float(lot_size_filter.get("minOrderQty"))
                    qty_step = self._safe_float(lot_size_filter.get("qtyStep"))
                    min_notional = self._safe_float(lot_size_filter.get("minNotionalValue"))
                    if min_qty > 0 or qty_step > 0 or min_notional > 0:
                        return {
                            "min_qty": min_qty,
                            "qty_step": qty_step,
                            "min_notional": min_notional,
                        }
        except Exception as e:
            logger.debug("lot_info_fetch_failed_pybit", symbol=symbol, error=str(e))
        try:
            markets = await self._run_sync(self._ccxt_exchange.load_markets)
            # ccxt uses "BASE/QUOTE" format (e.g. "DOGE/USDT"); pybit uses "DOGEUSDT"
            market = markets.get(symbol) or markets.get(symbol.replace("USDT", "/USDT"))
            if market:
                limits = market.get("limits") or {}
                market_info = market.get("info") or {}
                lot_size_filter = market_info.get("lotSizeFilter") or {}
                min_qty = self._safe_float(
                    lot_size_filter.get("minOrderQty"),
                    self._safe_float((limits.get("amount") or {}).get("min")),
                )
                min_notional = self._safe_float(
                    lot_size_filter.get("minNotionalValue"),
                    self._safe_float((limits.get("cost") or {}).get("min")),
                )
                qty_step = self._safe_float(lot_size_filter.get("qtyStep"))
                if qty_step <= 0:
                    precision_amount = (market.get("precision") or {}).get("amount")
                    if isinstance(precision_amount, int) and precision_amount >= 0:
                        qty_step = pow(10, -precision_amount)
                    else:
                        qty_step = self._safe_float(precision_amount)
                return {"min_qty": min_qty, "qty_step": qty_step, "min_notional": min_notional}
        except Exception as e:
            logger.debug("lot_info_fetch_failed", symbol=symbol, error=str(e))
        return {"min_qty": 0.0, "qty_step": 0.0, "min_notional": 0.0}

    async def ping(self, use_testnet: bool | None = None) -> bool:
        self._ensure_runtime(use_testnet)
        try:
            await self._run_sync(self._ccxt_exchange.fetch_time)
            return True
        except Exception:
            return False

    async def load_markets(self, use_testnet: bool | None = None) -> dict:
        self._ensure_runtime(use_testnet)
        return await self._run_sync(self._ccxt_exchange.load_markets)

    async def fetch_all_tickers(self, use_testnet: bool | None = None) -> dict:
        self._ensure_runtime(use_testnet)
        return await self._run_sync(self._ccxt_exchange.fetch_tickers)

    @staticmethod
    def compute_spread_pct(last: float, bid: float, ask: float) -> float:
        if last <= 0 or bid <= 0 or ask <= 0:
            return 0.0
        return abs(ask - bid) / last * 100

    @staticmethod
    def compute_range_pct(last: float, high: float, low: float) -> float:
        if last <= 0 or high <= 0 or low <= 0:
            return 0.0
        return abs(high - low) / last * 100

    @staticmethod
    def compute_candidate_score(volume_usd: float, range_pct: float, change_pct: float, spread_pct: float) -> float:
        liquidity = math.log10(max(volume_usd, 1.0))
        volatility = min(max(range_pct, abs(change_pct)), 25.0)
        spread_penalty = min(spread_pct, 2.0) * 3
        return round(liquidity * 2 + volatility - spread_penalty, 4)
