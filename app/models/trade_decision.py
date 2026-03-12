from sqlalchemy import Float, ForeignKey, Index, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class TradeDecision(Base, TimestampMixin):
    """Records the final decision after risk manager evaluation."""
    __tablename__ = "trade_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    signal_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("llm_signals.id", ondelete="CASCADE"), nullable=False
    )
    symbol: Mapped[str] = mapped_column(String(20), nullable=False)

    # Decision outcome
    action: Mapped[str] = mapped_column(String(10), nullable=False)  # EXECUTE / REJECT
    reject_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # Trade parameters (populated on EXECUTE)
    side: Mapped[str | None] = mapped_column(String(10), nullable=True)  # BUY / SELL
    entry_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_loss: Mapped[float | None] = mapped_column(Float, nullable=True)
    take_profit: Mapped[float | None] = mapped_column(Float, nullable=True)
    position_size_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    position_size_base: Mapped[float | None] = mapped_column(Float, nullable=True)

    # All risk check results stored as JSON for auditability
    risk_checks: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    __table_args__ = (
        Index("ix_trade_decisions_symbol_created", "symbol", "created_at"),
    )
