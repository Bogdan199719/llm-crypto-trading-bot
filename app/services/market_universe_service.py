from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models.bot_state import BotState
from app.models.trade import Trade
from app.services.exchange_service import ExchangeService
from app.services.runtime_settings import get_runtime_settings, set_override
from app.utils.enums import TradingMode
from app.utils.logging_config import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class UniverseCandidate:
    symbol: str
    volume_usd: float
    spread_pct: float
    range_pct: float
    change_pct: float
    min_executable_notional: float
    execution_headroom: float
    score: float


class MarketUniverseService:
    def __init__(self, exchange: ExchangeService):
        self._exchange = exchange

    @staticmethod
    def _dynamic_target_count(settings: Settings, mode: str, balance_usdt: float) -> int:
        max_open_positions = (
            settings.LIVE_MAX_OPEN_POSITIONS
            if mode == TradingMode.LIVE.value
            else settings.MAX_OPEN_POSITIONS
        )
        min_universe = min(int(settings.AUTO_PAIR_COUNT), max(int(max_open_positions) + 2, 4))
        balance_based = max(0, int(balance_usdt // 300))
        target = min_universe + balance_based
        return max(min_universe, min(int(settings.AUTO_PAIR_COUNT), target))

    async def _momentum_bonus(
        self,
        settings: Settings,
        symbol: str,
    ) -> float:
        fetch_ohlcv = getattr(self._exchange, "fetch_ohlcv", None)
        if fetch_ohlcv is None:
            return 0.0
        try:
            candles = await fetch_ohlcv(
                symbol,
                timeframe=settings.CANDLE_TIMEFRAME,
                limit=12,
                use_testnet=settings.BYBIT_TESTNET,
            )
        except Exception as exc:
            logger.debug("market_universe_momentum_fetch_failed", symbol=symbol, error=str(exc))
            return 0.0

        if len(candles) < 8:
            return 0.0

        analysis = candles.iloc[:-1].copy()
        if len(analysis) < 6:
            return 0.0

        closes = analysis["close"].astype(float)
        volumes = analysis["volume"].astype(float)
        first_close = float(closes.iloc[-6])
        last_close = float(closes.iloc[-1])
        if first_close <= 0 or last_close <= 0:
            return 0.0

        move_pct = abs((last_close / first_close - 1.0) * 100.0)
        diffs = closes.diff().dropna()
        if diffs.empty:
            return 0.0

        dominant_sign = 1 if last_close >= first_close else -1
        aligned_steps = sum(1 for value in diffs.iloc[-5:] if value * dominant_sign > 0)
        consistency = aligned_steps / min(5, len(diffs.iloc[-5:]))
        avg_volume = float(volumes.iloc[:-1].mean()) if len(volumes) > 1 else float(volumes.iloc[-1])
        last_volume = float(volumes.iloc[-1])
        volume_ratio = (last_volume / avg_volume) if avg_volume > 0 else 1.0

        move_component = min(move_pct, 4.0) * 2.2
        consistency_component = consistency * 5.0
        volume_component = min(max(volume_ratio - 1.0, 0.0), 1.5) * 4.0
        return round(move_component + consistency_component + volume_component, 4)

    @staticmethod
    def _execution_limits(settings: Settings, mode: str) -> tuple[float, float]:
        max_position_pct = (
            settings.LIVE_MAX_POSITION_SIZE_PCT
            if mode == TradingMode.LIVE.value
            else settings.MAX_POSITION_SIZE_PCT
        )
        max_leverage = (
            settings.MAX_DYNAMIC_LEVERAGE
            if settings.AUTO_LEVERAGE_ENABLED
            else settings.TRADING_LEVERAGE
        )
        return float(max_position_pct), max(1.0, float(max_leverage))

    async def select_pairs(self, settings: Settings, mode: str, balance_usdt: float) -> list[UniverseCandidate]:
        return await self._select_pairs(settings, mode, balance_usdt, candidate_multiplier=1)

    async def _select_pairs(
        self,
        settings: Settings,
        mode: str,
        balance_usdt: float,
        candidate_multiplier: int = 1,
    ) -> list[UniverseCandidate]:
        markets = await self._exchange.load_markets(use_testnet=settings.BYBIT_TESTNET)
        tickers = await self._exchange.fetch_all_tickers(use_testnet=settings.BYBIT_TESTNET)
        excluded = set(settings.AUTO_PAIR_EXCLUDE)
        allowed = set(settings.AUTO_PAIR_ALLOWLIST)
        candidates: list[UniverseCandidate] = []
        max_position_pct, max_leverage = self._execution_limits(settings, mode)
        max_possible_notional = balance_usdt * max_position_pct * max_leverage
        required_headroom = max(1.0, float(settings.AUTO_PAIR_MIN_EXECUTION_HEADROOM))
        preferred_volume = float(settings.AUTO_PAIR_MIN_VOLUME_USD)
        absolute_volume_floor = min(preferred_volume, 5_000_000.0)

        for market_symbol, market in markets.items():
            if not market.get("active", True):
                continue
            if not market.get("contract") or not market.get("linear"):
                continue
            if market.get("quote") != "USDT":
                continue

            raw_symbol = str(market.get("id") or "").upper()
            if not raw_symbol or raw_symbol in excluded:
                continue
            if allowed and raw_symbol not in allowed:
                continue

            ticker = tickers.get(market_symbol) or tickers.get(raw_symbol)
            if not ticker:
                continue

            last = self._exchange._safe_float(ticker.get("last"))
            bid = self._exchange._safe_float(ticker.get("bid"))
            ask = self._exchange._safe_float(ticker.get("ask"))
            high = self._exchange._safe_float(ticker.get("high"))
            low = self._exchange._safe_float(ticker.get("low"))
            quote_volume = self._exchange._safe_float(ticker.get("quoteVolume"))
            if quote_volume <= 0:
                quote_volume = self._exchange._safe_float((ticker.get("info") or {}).get("turnover24h"))
            change_pct = self._exchange._safe_float(ticker.get("percentage"))
            spread_pct = self._exchange.compute_spread_pct(last, bid, ask)
            range_pct = self._exchange.compute_range_pct(last, high, low)

            if last <= 0:
                continue
            if quote_volume < absolute_volume_floor:
                continue
            if spread_pct > settings.AUTO_PAIR_MAX_SPREAD_PCT:
                continue
            lot_info = await self._exchange.get_symbol_lot_info(
                raw_symbol,
                use_testnet=settings.BYBIT_TESTNET,
            )
            min_executable_notional = max(
                float(lot_info.get("min_notional") or 0.0),
                float(lot_info.get("min_qty") or 0.0) * last,
            )
            execution_headroom = (
                max_possible_notional / min_executable_notional
                if min_executable_notional > 0 else 99.0
            )
            if min_executable_notional > 0 and execution_headroom < required_headroom:
                logger.debug(
                    "market_universe_symbol_skipped_untradable",
                    symbol=raw_symbol,
                    balance_usdt=round(balance_usdt, 4),
                    min_executable_notional=round(min_executable_notional, 4),
                    max_possible_notional=round(max_possible_notional, 4),
                    execution_headroom=round(execution_headroom, 4),
                )
                continue

            market_score = self._exchange.compute_candidate_score(
                volume_usd=quote_volume,
                range_pct=range_pct,
                change_pct=change_pct,
                spread_pct=spread_pct,
            )
            if quote_volume < preferred_volume:
                liquidity_gap = 1.0 - max(0.0, quote_volume / preferred_volume)
                market_score -= liquidity_gap * 8.0
            headroom_bonus = min(max(execution_headroom - 1.0, 0.0), 4.0) * 12.5
            score = market_score + headroom_bonus
            candidates.append(
                UniverseCandidate(
                    symbol=raw_symbol,
                    volume_usd=quote_volume,
                    spread_pct=spread_pct,
                    range_pct=range_pct,
                    change_pct=change_pct,
                    min_executable_notional=round(min_executable_notional, 6),
                    execution_headroom=round(execution_headroom, 4),
                    score=score,
                )
            )

        candidates.sort(key=lambda item: item.score, reverse=True)
        shortlist = candidates[: max(self._dynamic_target_count(settings, mode, balance_usdt) * 3, 8)]
        enriched: list[UniverseCandidate] = []
        for candidate in shortlist:
            bonus = await self._momentum_bonus(settings, candidate.symbol)
            enriched.append(
                UniverseCandidate(
                    symbol=candidate.symbol,
                    volume_usd=candidate.volume_usd,
                    spread_pct=candidate.spread_pct,
                    range_pct=candidate.range_pct,
                    change_pct=candidate.change_pct,
                    min_executable_notional=candidate.min_executable_notional,
                    execution_headroom=candidate.execution_headroom,
                    score=round(candidate.score + bonus, 4),
                )
            )
        remainder = candidates[len(shortlist):]
        candidates = enriched + remainder
        candidates.sort(key=lambda item: item.score, reverse=True)
        target_count = self._dynamic_target_count(settings, mode, balance_usdt)
        return candidates[: max(target_count, target_count * max(1, candidate_multiplier))]

    async def _performance_bonus(self, db: AsyncSession, symbol: str) -> float:
        result = await db.execute(
            select(
                func.count(Trade.id),
                func.avg(case((Trade.pnl_usd > 0, 1), else_=0)),
                func.sum(Trade.pnl_usd),
            )
            .where(Trade.symbol == symbol, Trade.closed_at.is_not(None))
        )
        closed_count, winrate, total_pnl = result.one()
        closed_count = int(closed_count or 0)
        if closed_count < 2:
            return 0.0

        winrate = float(winrate or 0.0)
        total_pnl = float(total_pnl or 0.0)
        sample_factor = min(closed_count, 4) / 4.0
        bonus = (winrate - 0.45) * 18.0 * sample_factor
        if total_pnl < 0 and winrate <= 0.25:
            bonus -= 6.0 * sample_factor
        elif total_pnl > 0 and winrate >= 0.5:
            bonus += 4.0 * sample_factor
        return round(max(min(bonus, 12.0), -12.0), 4)

    async def refresh_runtime_pairs(
        self,
        db: AsyncSession,
        actor: str = "system:auto_pairs",
    ) -> tuple[Settings, list[str]]:
        runtime_settings = await get_runtime_settings(db)
        if not runtime_settings.AUTO_PAIR_SELECTION:
            return runtime_settings, runtime_settings.TRADING_PAIRS

        bot_state = await db.get(BotState, 1)
        current_mode = bot_state.mode if bot_state else runtime_settings.TRADING_MODE.value
        balance = await self._exchange.get_balance(
            mode=current_mode,
            dry_run_balance=runtime_settings.DRY_RUN_BALANCE,
            use_testnet=runtime_settings.BYBIT_TESTNET,
        )
        balance_usdt = float(balance.get("USDT", runtime_settings.DRY_RUN_BALANCE))
        target_count = self._dynamic_target_count(runtime_settings, current_mode, balance_usdt)
        candidates = await self._select_pairs(runtime_settings, current_mode, balance_usdt, candidate_multiplier=3)
        rescored: list[UniverseCandidate] = []
        for candidate in candidates:
            perf_bonus = await self._performance_bonus(db, candidate.symbol)
            rescored.append(
                UniverseCandidate(
                    symbol=candidate.symbol,
                    volume_usd=candidate.volume_usd,
                    spread_pct=candidate.spread_pct,
                    range_pct=candidate.range_pct,
                    change_pct=candidate.change_pct,
                    min_executable_notional=candidate.min_executable_notional,
                    execution_headroom=candidate.execution_headroom,
                    score=round(candidate.score + perf_bonus, 4),
                )
            )
        rescored.sort(key=lambda item: item.score, reverse=True)
        selected = [item.symbol for item in rescored[:target_count]]
        if not selected:
            logger.warning(
                "market_universe_empty_fallback",
                fallback=runtime_settings.TRADING_PAIRS,
                mode=current_mode,
                balance_usdt=round(balance_usdt, 4),
            )
            return runtime_settings, runtime_settings.TRADING_PAIRS

        await set_override(
            db,
            "TRADING_PAIRS_RAW",
            ",".join(selected),
            set_by=actor,
            description="Автоматически выбранные ликвидные Bybit пары.",
        )
        await db.commit()

        refreshed = await get_runtime_settings(db)
        logger.info(
            "market_universe_refreshed",
            symbols=selected,
            count=len(selected),
            mode=current_mode,
            balance_usdt=round(balance_usdt, 4),
            target_count=target_count,
        )
        return refreshed, selected
