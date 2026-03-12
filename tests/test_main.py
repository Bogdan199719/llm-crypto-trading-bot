from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.main import _ensure_bot_state, _run_migrations
from app.models.bot_state import BotState
from app.utils.enums import TradingMode


@pytest.mark.asyncio
async def test_run_migrations_raises_on_failure():
    failed = SimpleNamespace(returncode=1, stdout="", stderr="boom")
    with patch("subprocess.run", return_value=failed):
        with pytest.raises(RuntimeError, match="Database migrations failed"):
            await _run_migrations()


class _EnsureBotStateSession:
    def __init__(self, bot_state: BotState):
        self.bot_state = bot_state
        self.commits = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, model, pk):
        return self.bot_state

    def add(self, obj):
        self.bot_state = obj

    async def commit(self):
        self.commits += 1


@pytest.mark.asyncio
async def test_ensure_bot_state_syncs_mode_from_settings():
    bot_state = BotState(id=1, mode=TradingMode.DRY_RUN.value)
    session = _EnsureBotStateSession(bot_state)

    class _Factory:
        def __call__(self):
            return session

    settings = SimpleNamespace(TRADING_MODE=TradingMode.LIVE)

    with patch("app.database.get_session_factory", return_value=_Factory()):
        await _ensure_bot_state(settings)

    assert bot_state.mode == TradingMode.LIVE.value
    assert session.commits == 1
