"""
FastAPI dependency injection helpers.
"""
from app.config import Settings, get_settings
from app.database import get_db  # re-export for convenience

__all__ = ["get_settings", "get_db", "Settings"]
