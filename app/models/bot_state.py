from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class BotState(Base, TimestampMixin):
    """
    Singleton row (id=1) tracking global bot runtime state.
    Always read fresh from DB at the start of each pipeline run.
    """
    __tablename__ = "bot_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    mode: Mapped[str] = mapped_column(String(20), default="DRY_RUN")
    is_paused: Mapped[bool] = mapped_column(Boolean, default=False)
    is_safe_mode: Mapped[bool] = mapped_column(Boolean, default=False)

    # Daily counters (reset at midnight UTC)
    daily_trade_count: Mapped[int] = mapped_column(Integer, default=0)
    daily_loss_usd: Mapped[float] = mapped_column(Float, default=0.0)
    daily_reset_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )

    # Health tracking
    last_heartbeat: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )
    last_pipeline_run: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
