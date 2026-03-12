"""
Execution Engine: routes trade execution to the appropriate mode.
DRY_RUN: instant simulation, no exchange interaction.
PAPER: simulated fill with realistic tracking.
LIVE: actual order placement via Bybit API.
"""
from datetime import datetime, timezone
from tenacity import RetryError

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order
from app.models.position import Position
from app.models.trade import Trade
from app.models.trade_decision import TradeDecision
from app.services.exchange_service import ExchangeService
from app.utils.enums import OrderStatus, OrderType, TradingMode, TradeStatus
from app.utils.exceptions import ExecutionError
from app.utils.logging_config import get_logger

logger = get_logger(__name__)


class ExecutionEngine:
    async def execute(
        self,
        decision: TradeDecision,
        mode: TradingMode,
        exchange: ExchangeService,
        db: AsyncSession,
        use_testnet: bool | None = None,
        leverage: float = 1.0,
        entry_context: dict | None = None,
    ) -> Order:
        if mode == TradingMode.DRY_RUN:
            return await self._dry_run(decision, db, leverage=leverage, entry_context=entry_context)
        if mode == TradingMode.PAPER:
            return await self._paper(decision, db, leverage=leverage, entry_context=entry_context)
        if mode == TradingMode.LIVE:
            return await self._live(decision, exchange, db, use_testnet=use_testnet, leverage=leverage, entry_context=entry_context)
        raise ExecutionError(f"Unknown trading mode: {mode}")

    async def _dry_run(self, decision: TradeDecision, db: AsyncSession, leverage: float = 1.0, entry_context: dict | None = None) -> Order:
        order = Order(
            decision_id=decision.id,
            symbol=decision.symbol,
            side=decision.side,
            order_type=OrderType.MARKET.value,
            status=OrderStatus.FILLED.value,
            qty=decision.position_size_base or 0.0,
            price=decision.entry_price,
            filled_price=decision.entry_price,
            filled_qty=decision.position_size_base,
            fee_usd=0.0,
            mode=TradingMode.DRY_RUN.value,
            raw_response={
                "mode": "DRY_RUN",
                "simulated": True,
                "leverage": leverage,
                "margin_used_usd": (decision.risk_checks or {}).get("capital_allocation", {}).get("margin_used_usd"),
                "risk_amount_usd": (decision.risk_checks or {}).get("risk_budget", {}).get("value"),
                "trade_plan": (decision.risk_checks or {}).get("llm_trade_plan"),
            },
        )
        db.add(order)
        await db.flush()

        trade, position = self._create_trade_and_position(decision, order, entry_context=entry_context)
        db.add(trade)
        await db.flush()
        position.trade_id = trade.id
        db.add(position)

        logger.info(
            "dry_run_order",
            symbol=decision.symbol,
            side=decision.side,
            qty=order.qty,
            price=order.filled_price,
        )
        return order

    async def _paper(self, decision: TradeDecision, db: AsyncSession, leverage: float = 1.0, entry_context: dict | None = None) -> Order:
        order = Order(
            decision_id=decision.id,
            symbol=decision.symbol,
            side=decision.side,
            order_type=OrderType.MARKET.value,
            status=OrderStatus.FILLED.value,
            qty=decision.position_size_base or 0.0,
            price=decision.entry_price,
            filled_price=decision.entry_price,
            filled_qty=decision.position_size_base,
            fee_usd=(decision.position_size_usd or 0.0) * 0.0006,
            mode=TradingMode.PAPER.value,
            raw_response={
                "mode": "PAPER",
                "simulated": True,
                "leverage": leverage,
                "margin_used_usd": (decision.risk_checks or {}).get("capital_allocation", {}).get("margin_used_usd"),
                "risk_amount_usd": (decision.risk_checks or {}).get("risk_budget", {}).get("value"),
                "trade_plan": (decision.risk_checks or {}).get("llm_trade_plan"),
            },
        )
        db.add(order)
        await db.flush()

        trade, position = self._create_trade_and_position(decision, order, entry_context=entry_context)
        db.add(trade)
        await db.flush()
        position.trade_id = trade.id
        db.add(position)

        logger.info(
            "paper_order",
            symbol=decision.symbol,
            side=decision.side,
            qty=order.qty,
            price=order.filled_price,
            fee_usd=order.fee_usd,
        )
        return order

    async def _live(
        self,
        decision: TradeDecision,
        exchange: ExchangeService,
        db: AsyncSession,
        use_testnet: bool | None = None,
        leverage: float = 1.0,
        entry_context: dict | None = None,
    ) -> Order:
        try:
            leverage_response = await exchange.set_leverage(
                symbol=decision.symbol,
                leverage=leverage,
                use_testnet=use_testnet,
            )
            response = await exchange.place_market_order(
                symbol=decision.symbol,
                side=decision.side,
                qty=round(decision.position_size_base or 0.0, 4),
                use_testnet=use_testnet,
            )

            result = response.get("result", {})
            exchange_order_id = result.get("orderId", "")
            filled_price = float(result.get("avgPrice", decision.entry_price or 0.0))
            filled_qty = float(result.get("qty", decision.position_size_base or 0.0))

            order = Order(
                decision_id=decision.id,
                exchange_order_id=exchange_order_id,
                symbol=decision.symbol,
                side=decision.side,
                order_type=OrderType.MARKET.value,
                status=OrderStatus.FILLED.value,
                qty=decision.position_size_base or 0.0,
                price=decision.entry_price,
                filled_price=filled_price,
                filled_qty=filled_qty,
                fee_usd=(filled_price * filled_qty) * 0.0006,
                mode=TradingMode.LIVE.value,
                raw_response={
                    **result,
                    "_meta": {
                        "leverage": leverage,
                        "margin_used_usd": (decision.risk_checks or {}).get("capital_allocation", {}).get("margin_used_usd"),
                        "risk_amount_usd": (decision.risk_checks or {}).get("risk_budget", {}).get("value"),
                        "trade_plan": (decision.risk_checks or {}).get("llm_trade_plan"),
                        "leverage_response": leverage_response.get("result", {}),
                    },
                },
            )
            db.add(order)
            await db.flush()

            if decision.take_profit and decision.stop_loss:
                try:
                    stop_response = await exchange.set_trading_stop(
                        symbol=decision.symbol,
                        take_profit=decision.take_profit,
                        stop_loss=decision.stop_loss,
                        side=decision.side,
                        use_testnet=use_testnet,
                    )
                    order.raw_response = {
                        **(order.raw_response or {}),
                        "_meta": {
                            **((order.raw_response or {}).get("_meta") or {}),
                            "trading_stop_response": stop_response.get("result", {}),
                        },
                    }
                except Exception as stop_error:
                    order.raw_response = {
                        **(order.raw_response or {}),
                        "_meta": {
                            **((order.raw_response or {}).get("_meta") or {}),
                            "trading_stop_error": str(stop_error)[:500],
                        },
                    }
                    logger.error(
                        "live_trading_stop_failed",
                        symbol=decision.symbol,
                        side=decision.side,
                        exchange_order_id=exchange_order_id,
                        error=str(stop_error),
                    )
                    try:
                        emergency_close = await exchange.close_position_market(
                            symbol=decision.symbol,
                            side=decision.side,
                            qty=filled_qty,
                            use_testnet=use_testnet,
                        )
                        order.raw_response = {
                            **(order.raw_response or {}),
                            "_meta": {
                                **((order.raw_response or {}).get("_meta") or {}),
                                "emergency_close_response": emergency_close.get("result", {}),
                            },
                        }
                    except Exception as close_error:
                        order.raw_response = {
                            **(order.raw_response or {}),
                            "_meta": {
                                **((order.raw_response or {}).get("_meta") or {}),
                                "emergency_close_error": str(close_error)[:500],
                            },
                        }
                        raise ExecutionError(
                            "Protective stop placement failed and emergency close failed: "
                            f"{close_error}"
                        ) from close_error
                    raise ExecutionError(
                        "Protective stop placement failed; opened position was closed immediately"
                    ) from stop_error

            # Note: trade/position use order.filled_price directly — no need to mutate decision
            trade, position = self._create_trade_and_position(decision, order, entry_context=entry_context)
            db.add(trade)
            await db.flush()
            position.trade_id = trade.id
            db.add(position)

            logger.info(
                "live_order_placed",
                symbol=decision.symbol,
                side=decision.side,
                exchange_order_id=exchange_order_id,
                filled_price=filled_price,
                filled_qty=filled_qty,
            )
            return order

        except Exception as e:
            root_error = e
            if isinstance(e, RetryError) and e.last_attempt:
                try:
                    root_error = e.last_attempt.exception()
                except Exception:
                    root_error = e

            error_message = str(root_error or e)
            order = Order(
                decision_id=decision.id,
                symbol=decision.symbol,
                side=decision.side,
                order_type=OrderType.MARKET.value,
                status=OrderStatus.FAILED.value,
                qty=decision.position_size_base or 0.0,
                mode=TradingMode.LIVE.value,
                error_message=error_message[:500],
            )
            db.add(order)
            await db.flush()

            logger.error(
                "live_order_failed",
                symbol=decision.symbol,
                side=decision.side,
                qty=decision.position_size_base,
                leverage=leverage,
                notional_usd=decision.position_size_usd,
                error=str(e),
                root_error=error_message,
            )
            raise ExecutionError(f"Live order failed: {error_message}") from root_error

    def _create_trade_and_position(
        self, decision: TradeDecision, order: Order, entry_context: dict | None = None
    ) -> tuple[Trade, Position]:
        now = datetime.now(timezone.utc)

        trade = Trade(
            entry_order_id=order.id,
            symbol=decision.symbol,
            side=decision.side,
            entry_price=order.filled_price or decision.entry_price or 0.0,
            qty=order.filled_qty or order.qty,
            remaining_qty=order.filled_qty or order.qty,
            status=TradeStatus.OPEN.value,
            stop_loss=decision.stop_loss or 0.0,
            take_profit=decision.take_profit or 0.0,
            opened_at=now,
            mode=order.mode,
            entry_context=entry_context,
            realized_pnl_usd=0.0,
            partial_exit_count=0,
        )

        position = Position(
            symbol=decision.symbol,
            side=decision.side,
            entry_price=order.filled_price or decision.entry_price or 0.0,
            current_price=order.filled_price or decision.entry_price or 0.0,
            qty=order.filled_qty or order.qty,
            unrealized_pnl=0.0,
            unrealized_pnl_pct=0.0,
            stop_loss=decision.stop_loss or 0.0,
            take_profit=decision.take_profit or 0.0,
            is_open=True,
            mode=order.mode,
        )

        return trade, position
