from sqlalchemy import Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class ErrorLog(Base, TimestampMixin):
    """Structured error log for debugging and alerting."""
    __tablename__ = "error_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    component: Mapped[str] = mapped_column(String(100), nullable=False)  # exchange, llm, pipeline, etc.
    error_type: Mapped[str] = mapped_column(String(100), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    symbol: Mapped[str | None] = mapped_column(String(20), nullable=True)
    context: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    traceback: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_error_logs_created", "created_at"),
        Index("ix_error_logs_component", "component"),
    )
