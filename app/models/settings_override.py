from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class SettingsOverride(Base, TimestampMixin):
    """Runtime configuration overrides that take effect without restart."""
    __tablename__ = "settings_overrides"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    set_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
