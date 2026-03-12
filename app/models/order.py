from sqlalchemy import Float, ForeignKey, Index, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class Order(Base, TimestampMixin):
    """Represents a single order placed (or simulated) on the exchange."""
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    decision_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("trade_decisions.id", ondelete="CASCADE"), nullable=False
    )

    # Exchange info
    exchange_order_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)
    side: Mapped[str] = mapped_column(String(10), nullable=False)    # BUY / SELL
    order_type: Mapped[str] = mapped_column(String(10), nullable=False)  # MARKET / LIMIT
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # PENDING/FILLED/CANCELLED/FAILED

    # Quantities and prices
    qty: Mapped[float] = mapped_column(Float, nullable=False)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)        # Requested price
    filled_price: Mapped[float | None] = mapped_column(Float, nullable=True)  # Actual fill
    filled_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    fee_usd: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Trading mode at time of execution
    mode: Mapped[str] = mapped_column(String(20), nullable=False)

    # Raw exchange response for debugging
    raw_response: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)

    __table_args__ = (
        Index("ix_orders_symbol_created", "symbol", "created_at"),
        Index("ix_orders_exchange_id", "exchange_order_id"),
    )
