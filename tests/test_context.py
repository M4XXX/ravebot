"""Tests for bot/context.py — BotContext dataclass."""

import pytest

from bot.config import Config
from bot.context import BotContext


def make_config(monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "tok")
    monkeypatch.setenv("POSTGRES_URL", "postgresql://localhost/test")
    monkeypatch.setenv("NOTION_API_KEY", "secret_key")
    monkeypatch.setenv("NOTION_PARENT_PAGE_ID", "test-parent-id")
    monkeypatch.setenv("ADMIN_USER_IDS", "1,2")
    return Config.from_env()


class TestBotContext:
    def test_user_locks_initialised_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """user_locks starts as an empty dict."""
        ctx = BotContext(config=make_config(monkeypatch))
        assert ctx.user_locks == {}

    def test_db_defaults_to_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """db pool is None until Story 1.2 initialises it."""
        ctx = BotContext(config=make_config(monkeypatch))
        assert ctx.db is None

    def test_get_user_lock_creates_lock(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """get_user_lock() creates a new FlowLock for unknown user_id."""
        from bot.context import FlowLock

        ctx = BotContext(config=make_config(monkeypatch))
        lock = ctx.get_user_lock(42)
        assert isinstance(lock, FlowLock)

    def test_get_user_lock_returns_same_lock(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """get_user_lock() returns the same lock object on repeated calls."""
        ctx = BotContext(config=make_config(monkeypatch))
        lock_a = ctx.get_user_lock(42)
        lock_b = ctx.get_user_lock(42)
        assert lock_a is lock_b

    def test_get_user_lock_isolates_per_user(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Different user_ids get different locks."""
        ctx = BotContext(config=make_config(monkeypatch))
        lock_a = ctx.get_user_lock(1)
        lock_b = ctx.get_user_lock(2)
        assert lock_a is not lock_b

    def test_user_locks_persisted_in_dict(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """After get_user_lock(), the lock appears in user_locks dict."""
        ctx = BotContext(config=make_config(monkeypatch))
        ctx.get_user_lock(99)
        assert 99 in ctx.user_locks

    def test_config_accessible(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Config is stored and accessible on the context."""
        config = make_config(monkeypatch)
        ctx = BotContext(config=config)
        assert ctx.config is config


class TestAdminAccess:
    def test_is_admin_falls_back_to_config_without_registry(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ctx = BotContext(config=make_config(monkeypatch))
        assert ctx.admins is None
        assert ctx.is_admin(1) and ctx.is_admin(2) and not ctx.is_admin(3)
        assert ctx.admin_ids() == [1, 2]

    def test_registry_wins_when_set(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from bot.services.admin_registry import AdminRegistry

        ctx = BotContext(config=make_config(monkeypatch))
        registry = AdminRegistry(frozenset({2}), None)
        registry._added = [9]
        ctx.admins = registry
        assert ctx.is_admin(9) and ctx.is_admin(2) and not ctx.is_admin(1)
        assert ctx.admin_ids() == [2, 9]

    def test_can_without_registry_is_owner_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        ctx = BotContext(config=make_config(monkeypatch))
        assert ctx.can(1, "setup") is True
        assert ctx.can(3, "setup") is False

    def test_can_with_registry_uses_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from bot.services.admin_registry import AdminRegistry
        from tests.conftest import allow_all

        ctx = BotContext(config=make_config(monkeypatch))
        registry = AdminRegistry(frozenset({2}), None)
        registry._added = [9]
        ctx.admins = registry
        assert ctx.can(2, "setup") is True
        assert ctx.can(9, "setup") is False
        allow_all(registry)
        assert ctx.can(9, "setup") is True
        assert ctx.can(1, "setup") is False


class TestFlowLock:
    async def test_acquire_release_and_tokens(self) -> None:
        from bot.context import FlowLock

        lock = FlowLock()
        assert not lock.locked() and lock.token == 0
        await lock.acquire()
        first = lock.token
        assert lock.locked() and lock.owns(first)
        with pytest.raises(RuntimeError):
            await lock.acquire()
        assert lock.release_if(first) and not lock.locked()
        await lock.acquire()
        second = lock.token
        assert second != first
        assert not lock.release_if(first)  # an old flow cannot free the new one
        assert not lock.owns(first) and lock.locked()
        lock.release()
        assert not lock.locked()

    async def test_abandoned_flow_expires(self) -> None:
        from bot.context import FlowLock

        now = [0.0]
        lock = FlowLock(ttl=10, clock=lambda: now[0])
        await lock.acquire()
        token = lock.token
        now[0] = 11
        assert not lock.locked() and not lock.owns(token)
        await lock.acquire()  # a new flow may start
        assert lock.locked() and lock.token != token

    def test_free_locks_are_dropped_when_the_dict_grows(self, monkeypatch) -> None:
        ctx = BotContext(config=make_config(monkeypatch))
        for uid in range(1002):
            ctx.get_user_lock(uid)
        assert len(ctx.user_locks) < 10


def test_attach_notion_hands_the_client_to_the_mirror(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    ctx = BotContext(config=make_config(monkeypatch))
    assert ctx.mirror is None
    ctx.mirror = SimpleNamespace(notion_client=None)
    client = object()
    ctx.attach_notion(client)
    assert ctx.mirror.notion_client is client


class TestMenuAfterFlow:
    async def test_release_of_a_held_lock_schedules_the_menu(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from unittest.mock import MagicMock

        ctx = BotContext(config=make_config(monkeypatch))
        ctx.menu_service = MagicMock()
        lock = ctx.get_user_lock(42)
        lock.release()  # not held: nothing
        ctx.menu_service.schedule.assert_not_called()

        await lock.acquire()
        lock.release()
        ctx.menu_service.schedule.assert_called_once_with(42)

    async def test_release_if_notifies_unless_told_not_to(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from unittest.mock import MagicMock

        ctx = BotContext(config=make_config(monkeypatch))
        ctx.menu_service = MagicMock()
        lock = ctx.get_user_lock(42)
        await lock.acquire()
        assert lock.release_if(lock.token, notify=False)
        ctx.menu_service.schedule.assert_not_called()
        await lock.acquire()
        assert lock.release_if(lock.token)
        ctx.menu_service.schedule.assert_called_once_with(42)

    async def test_stale_token_does_not_notify(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from unittest.mock import MagicMock

        ctx = BotContext(config=make_config(monkeypatch))
        ctx.menu_service = MagicMock()
        lock = ctx.get_user_lock(42)
        await lock.acquire()
        assert not lock.release_if(lock.token + 5)
        ctx.menu_service.schedule.assert_not_called()

    async def test_no_menu_service_is_fine(self, monkeypatch: pytest.MonkeyPatch) -> None:

        ctx = BotContext(config=make_config(monkeypatch))
        lock = ctx.get_user_lock(42)
        await lock.acquire()
        lock.release()


def test_poster_intent_is_off_by_default() -> None:
    from unittest.mock import MagicMock

    from bot.context import BotContext

    assert BotContext(config=MagicMock()).poster_intent is False


def test_every_maintenance_start_is_counted() -> None:
    from unittest.mock import MagicMock

    from bot.context import BotContext

    ctx = BotContext(config=MagicMock())
    assert ctx.maintenance is None and ctx.maintenance_starts == 0
    ctx.maintenance = "import"
    assert ctx.maintenance == "import" and ctx.maintenance_starts == 1
    ctx.maintenance = None
    assert ctx.maintenance is None and ctx.maintenance_starts == 1
    ctx.maintenance = "restore"
    ctx.maintenance = "restore again"  # set while paused: counted as well
    assert ctx.maintenance_starts == 3

