"""Shared pytest fixtures for all RaveBot tests.

Fixtures are added here as stories are implemented. Import in individual
test files is automatic via pytest conftest discovery.
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.config import Config


@pytest.fixture(autouse=True)
def _no_guild_id():
    """GUILD_ID is process-wide (bot/guild.py): every test starts and ends without it."""
    from bot import guild

    guild.configure(None)
    yield
    guild.configure(None)


@pytest.fixture(autouse=True)
def no_stored_roles():
    """Role settings are unset by default (old role names are the fallback).

    Tests that need stored role ids patch the same target themselves.
    """
    with patch("bot.services.roles.get_value", AsyncMock(return_value=None)):
        yield


def allow_all(registry: object) -> None:
    """Mark the registry rights as loaded, every right allowed in the defaults (no database)."""
    from bot.services.admin_rights import RIGHTS

    registry._defaults = {r.key: True for r in RIGHTS}  # type: ignore[attr-defined]
    registry._custom = {}  # type: ignore[attr-defined]
    registry._rights_loaded = True  # type: ignore[attr-defined]


def command_data(qualified_name: str, **values: object) -> object:
    """Real disnake interaction data for a slash command leaf, e.g. "book dj slot".

    The words after the first are sub-command groups and the sub-command; `values` are the
    leaf's filled options (strings).
    """
    import disnake

    parts = qualified_name.split()
    options: list[dict] = [{"name": k, "type": 3, "value": v} for k, v in values.items()]
    for depth in range(len(parts) - 1, 0, -1):
        kind = 1 if depth == len(parts) - 1 else 2  # sub command, sub command group
        options = [{"name": parts[depth], "type": kind, "options": options}]
    payload = {"id": "1", "name": parts[0], "type": 1, "options": options}
    return disnake.ApplicationCommandInteractionData(
        data=payload,  # type: ignore[arg-type]
        parent=MagicMock(),
    )


def make_real_ctx(db: object = None) -> object:
    """Return a real BotContext so get_user_lock() works correctly.

    Used in Story 2.x tests that exercise per-user lock behaviour.
    """
    from bot.context import BotContext

    cfg = MagicMock(spec=Config)
    return BotContext(config=cfg, db=db)


@pytest.fixture
def mock_config() -> Config:
    """Minimal valid Config for unit tests — no real DB or Discord connections."""
    return Config(
        discord_bot_token="test_token",
        postgres_url="postgresql://localhost/test",
        notion_api_key="secret_test",
        notion_parent_page_id="test-parent-page-id",
        admin_user_ids=frozenset({111}),
        log_level="INFO",
        db_pool_min=2,
        db_pool_max=5,
    )


@pytest.fixture(autouse=True)
def _bot_is_active(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Most tests exercise the active bot: report the activation state as active.

    Tests of the activation logic itself (test_activation) use the real functions;
    idle behaviour is tested by overriding these patches in the test.
    """
    if request.module.__name__.endswith(("test_activation", "test_cog_bot")):
        return
    from unittest.mock import AsyncMock

    from bot.cogs.onboarding import OnboardingCog

    # disnake does not set cog.bot; main.py does. Give directly built cogs a bot.
    monkeypatch.setattr(OnboardingCog, "bot", MagicMock(), raising=False)

    from bot.services import activation

    monkeypatch.setattr(activation, "is_active", AsyncMock(return_value=True))
    monkeypatch.setattr(activation, "bot_is_active", AsyncMock(return_value=True))


@pytest.fixture(autouse=True)
def _fake_event_reads(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Event reads come from Postgres: seed them through tests.fake_events.fake_events.

    Tests of the repository itself (db, pg, sync) use the real functions.
    """
    folder = request.path.parent
    if folder.name in ("db", "pg", "sync") and folder.parent.name == "tests":
        return
    from bot.db import events as db_events
    from tests.fake_events import fake_events

    fake_events.reset()

    async def list_events(db: object, *, include_past: bool = False):
        return await fake_events.list_events(db)

    monkeypatch.setattr(db_events, "list_events", list_events)
    monkeypatch.setattr(db_events, "get_event", fake_events.get_event)


@pytest.fixture(autouse=True)
def _builtin_event_name(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """No default event name is stored; real-SQL tests read the database. A test sets
    another one by patching `bot.services.event_names.get_value` itself."""
    if request.node.get_closest_marker("pg") is not None:
        return

    async def get_value(db, guild_id, key):
        return None

    async def without_bot(db):
        return "Rave Night"

    monkeypatch.setattr("bot.services.event_names.get_value", get_value)
    monkeypatch.setattr("bot.sync.intake.default_name_without_bot", without_bot)
