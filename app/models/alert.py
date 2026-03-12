from sqlalchemy import Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class Alert(Base, TimestampMixin):
    """Log of Telegram alerts sent."""
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)  # INFO/WARNING/ERROR/CRITICAL
    category: Mapped[str] = mapped_column(String(50), nullable=False)  # trade_opened, error, etc.
    message: Mapped[str] = mapped_column(Text, nullable=False)
    symbol: Mapped[str | None] = mapped_column(String(20), nullable=True)
    sent_ok: Mapped[bool | None] = mapped_column(default=None, nullable=True)

    __table_args__ = (
        Index("ix_alerts_created", "created_at"),
    )
