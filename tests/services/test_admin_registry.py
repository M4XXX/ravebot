"""Tests for bot/services/admin_registry.py."""
from unittest.mock import AsyncMock, patch

import pytest

from bot.services.admin_registry import AdminRegistry

DB = object()


@pytest.fixture(autouse=True)
def _empty_rights():
    """DB is a bare object here: the rights loaders return empty data unless a test patches them."""
    with patch("bot.services.admin_registry.load_defaults", AsyncMock(return_value={})), \
         patch("bot.services.admin_registry.load_custom", AsyncMock(return_value={})):
        yield


def _registry(owners=frozenset({30, 10})) -> AdminRegistry:
    return AdminRegistry(owners, DB)


def test_owners_listed_first_and_sorted() -> None:
    r = _registry()
    assert r.all_ids() == [10, 30]
    assert r.owners == frozenset({10, 30})
    assert r.added == frozenset()
    assert r.is_owner(10) and r.is_admin(30) and not r.is_admin(99)


@pytest.mark.asyncio
async def test_load_reads_the_table() -> None:
    r = _registry()
    with patch("bot.services.admin_registry.list_web_admins", AsyncMock(return_value=[7, 5])):
        await r.load()
    assert r.all_ids() == [10, 30, 7, 5]
    assert r.added == frozenset({7, 5})


@pytest.mark.asyncio
async def test_first_load_failure_keeps_owners_only_and_does_not_raise() -> None:
    r = _registry()
    with patch(
        "bot.services.admin_registry.list_web_admins", AsyncMock(side_effect=RuntimeError("db"))
    ):
        await r.load()
    assert r.all_ids() == [10, 30]


@pytest.mark.asyncio
async def test_add_owner_or_duplicate_returns_false_without_db_call() -> None:
    r = _registry()
    with patch("bot.services.admin_registry.add_web_admin", AsyncMock(return_value=True)) as add:
        assert await r.add(10) is False
        assert await r.add(7) is True
        add.reset_mock()
        assert await r.add(7) is False
        add.assert_not_awaited()


@pytest.mark.asyncio
async def test_add_caches_after_success_and_is_admin_immediately() -> None:
    r = _registry()
    with patch("bot.services.admin_registry.add_web_admin", AsyncMock(return_value=True)) as add:
        assert await r.add(7) is True
    add.assert_awaited_once_with(DB, 7)
    assert r.is_admin(7) and not r.is_owner(7)
    assert r.all_ids() == [10, 30, 7]


@pytest.mark.asyncio
async def test_add_db_error_leaves_cache_unchanged_and_propagates() -> None:
    r = _registry()
    with patch(
        "bot.services.admin_registry.add_web_admin", AsyncMock(side_effect=RuntimeError("db"))
    ):
        with pytest.raises(RuntimeError):
            await r.add(7)
    assert not r.is_admin(7) and r.added == frozenset()


@pytest.mark.asyncio
async def test_remove_owner_or_unknown_returns_false_without_db_call() -> None:
    r = _registry()
    with patch(
        "bot.services.admin_registry.remove_web_admin", AsyncMock(return_value=True)
    ) as rm:
        assert await r.remove(10) is False
        assert await r.remove(99) is False
        rm.assert_not_awaited()


@pytest.mark.asyncio
async def test_remove_added_admin_deletes_and_updates_cache() -> None:
    r = _registry()
    with patch("bot.services.admin_registry.add_web_admin", AsyncMock(return_value=True)):
        await r.add(7)
    with patch(
        "bot.services.admin_registry.remove_web_admin", AsyncMock(return_value=True)
    ) as rm:
        assert await r.remove(7) is True
    rm.assert_awaited_once_with(DB, 7)
    assert not r.is_admin(7)


@pytest.mark.asyncio
async def test_remove_db_error_propagates_and_keeps_cache() -> None:
    r = _registry()
    with patch("bot.services.admin_registry.add_web_admin", AsyncMock(return_value=True)):
        await r.add(7)
    with patch(
        "bot.services.admin_registry.remove_web_admin", AsyncMock(side_effect=RuntimeError("db"))
    ):
        with pytest.raises(RuntimeError):
            await r.remove(7)
    assert r.is_admin(7)


@pytest.mark.asyncio
async def test_loaded_flag_and_ensure_loaded() -> None:
    r = _registry()
    assert r.loaded is False
    failing = AsyncMock(side_effect=RuntimeError("db"))
    with patch("bot.services.admin_registry.list_web_admins", failing):
        await r.load()
        assert r.loaded is False
        await r.ensure_loaded()
        assert failing.await_count == 2
        assert r.loaded is False
    with patch("bot.services.admin_registry.list_web_admins", AsyncMock(return_value=[7])):
        await r.ensure_loaded()
    assert r.loaded is True and r.added == frozenset({7})
    again = AsyncMock(return_value=[8])
    with patch("bot.services.admin_registry.list_web_admins", again):
        await r.ensure_loaded()
    again.assert_not_awaited()
    assert r.added == frozenset({7})


@pytest.mark.asyncio
async def test_add_existing_row_still_caches_but_returns_false() -> None:
    r = _registry()
    with patch("bot.services.admin_registry.add_web_admin", AsyncMock(return_value=False)):
        assert await r.add(55) is False
    assert r.is_admin(55)


@pytest.mark.asyncio
async def test_add_existing_row_keeps_the_cached_custom_set() -> None:
    r = _registry()
    r._custom = {55: {"setup": False}}
    with patch("bot.services.admin_registry.add_web_admin", AsyncMock(return_value=False)):
        assert await r.add(55) is False
    assert r._custom == {55: {"setup": False}}
    with patch("bot.services.admin_registry.add_web_admin", AsyncMock(return_value=True)):
        assert await r.add(56) is True


class _SlowDb:
    """list_web_admins replacement: returns the snapshot taken at call time, after a delay."""

    def __init__(self, rows: list[int]) -> None:
        self.rows = rows
        self.calls = 0

    async def __call__(self, db):
        import asyncio

        self.calls += 1
        snapshot = list(self.rows)
        await asyncio.sleep(0.05)
        return snapshot


@pytest.mark.asyncio
async def test_concurrent_ensure_loaded_loads_once() -> None:
    import asyncio

    r = _registry()
    slow = _SlowDb([7])
    with patch("bot.services.admin_registry.list_web_admins", slow):
        await asyncio.gather(r.ensure_loaded(), r.ensure_loaded())
    assert slow.calls == 1
    assert r.added == frozenset({7})


@pytest.mark.asyncio
async def test_concurrent_loads_do_not_overwrite_newer_with_older() -> None:
    import asyncio

    r = _registry()
    slow = _SlowDb([7])

    async def change_rows() -> None:
        await asyncio.sleep(0.02)
        slow.rows = [7, 8]

    with patch("bot.services.admin_registry.list_web_admins", slow):
        await asyncio.gather(r.load(), change_rows(), r.load())
    # the second load ran after the first finished and saw the newer rows
    assert r.added == frozenset({7, 8})


@pytest.mark.asyncio
async def test_add_during_a_load_is_not_lost() -> None:
    import asyncio

    r = _registry()
    slow = _SlowDb([7])
    with patch("bot.services.admin_registry.list_web_admins", slow), \
         patch("bot.services.admin_registry.add_web_admin", AsyncMock(return_value=True)):
        await asyncio.gather(r.load(), r.add(9))
    assert r.added == frozenset({7, 9})


# ---- rights cache ----

P = "bot.services.admin_registry"


def _patch_rights(defaults=None, custom=None, admins=(7,)):
    from contextlib import ExitStack

    stack = ExitStack()
    stack.enter_context(patch(f"{P}.list_web_admins", AsyncMock(return_value=list(admins))))
    stack.enter_context(patch(f"{P}.load_defaults", AsyncMock(return_value=defaults or {})))
    stack.enter_context(patch(f"{P}.load_custom", AsyncMock(return_value=custom or {})))
    return stack


def test_owner_can_before_any_load_and_admin_cannot() -> None:
    r = _registry()
    r._added = [7]
    assert r.rights_loaded is False
    assert r.can(10, "setup") is True
    assert r.can(7, "setup") is False
    assert r.can(99, "setup") is False


@pytest.mark.asyncio
async def test_load_reads_defaults_and_customs_and_custom_beats_defaults() -> None:
    r = _registry()
    with _patch_rights({"setup": True, "config show": True}, {7: {"setup": False}}, [7, 8]):
        await r.load()
    assert r.rights_loaded is True and r.loaded is True
    assert r.can(7, "setup") is False
    assert r.can(7, "config show") is False
    assert r.can(8, "setup") is True
    assert r.defaults() == {"setup": True, "config show": True}
    assert r.custom(7) == {"setup": False}
    assert r.custom(8) is None


@pytest.mark.asyncio
async def test_set_defaults_is_live_for_admin_without_custom_set() -> None:
    r = _registry()
    with _patch_rights({}, {}, [7]):
        await r.load()
    assert r.can(7, "setup") is False
    save = AsyncMock()
    with patch(f"{P}.save_defaults", save):
        await r.set_defaults({"setup": True})
    save.assert_awaited_once_with(DB, {"setup": True})
    assert r.can(7, "setup") is True


@pytest.mark.asyncio
async def test_set_custom_and_clear_custom() -> None:
    r = _registry()
    with _patch_rights({"setup": True}, {}, [7]):
        await r.load()
    with patch(f"{P}.save_custom", AsyncMock(return_value=True)) as save:
        assert await r.set_custom(7, {"setup": False}) is True
    save.assert_awaited_once_with(DB, 7, {"setup": False})
    assert r.can(7, "setup") is False
    with patch(f"{P}.clear_custom", AsyncMock()) as clear:
        await r.clear_custom(7)
    clear.assert_awaited_once_with(DB, 7)
    assert r.custom(7) is None
    assert r.can(7, "setup") is True


@pytest.mark.asyncio
async def test_set_custom_false_leaves_cache_untouched() -> None:
    r = _registry()
    with _patch_rights({"setup": True}, {7: {"setup": False}}, [7]):
        await r.load()
    with patch(f"{P}.save_custom", AsyncMock(return_value=False)):
        assert await r.set_custom(7, {"setup": True}) is False
    assert r.custom(7) == {"setup": False}


@pytest.mark.asyncio
async def test_remove_and_readd_has_no_old_custom_set() -> None:
    r = _registry()
    with _patch_rights({"setup": True}, {7: {"setup": False}}, [7]):
        await r.load()
    with patch(f"{P}.remove_web_admin", AsyncMock(return_value=True)):
        await r.remove(7)
    assert r.custom(7) is None
    with patch(f"{P}.add_web_admin", AsyncMock(return_value=True)):
        await r.add(7)
    assert r.custom(7) is None
    assert r.can(7, "setup") is True


@pytest.mark.asyncio
async def test_rights_failure_keeps_admins_and_next_ensure_retries_only_rights() -> None:
    r = _registry()
    admins = AsyncMock(return_value=[7])
    with patch(f"{P}.list_web_admins", admins), \
         patch(f"{P}.load_defaults", AsyncMock(side_effect=RuntimeError("db"))), \
         patch(f"{P}.load_custom", AsyncMock(return_value={})):
        await r.load()
    assert r.is_admin(7) and r.loaded is True
    assert r.can(7, "setup") is False and r.rights_loaded is False
    admins.reset_mock()
    with patch(f"{P}.list_web_admins", admins), \
         patch(f"{P}.load_defaults", AsyncMock(return_value={"setup": True})), \
         patch(f"{P}.load_custom", AsyncMock(return_value={})):
        await r.ensure_loaded()
    assert r.rights_loaded is True and r.can(7, "setup") is True


@pytest.mark.asyncio
async def test_rights_failure_on_reload_keeps_previous_rights_cache() -> None:
    r = _registry()
    with _patch_rights({"setup": True}, {7: {"setup": False}}, [7]):
        await r.load()
    with patch(f"{P}.list_web_admins", AsyncMock(return_value=[7, 8])), \
         patch(f"{P}.load_defaults", AsyncMock(side_effect=RuntimeError("db"))), \
         patch(f"{P}.load_custom", AsyncMock(return_value={})):
        await r.load()
    assert r.added == frozenset({7, 8})
    assert r.defaults() == {"setup": True}
    assert r.custom(7) == {"setup": False}
    assert r.can(8, "setup") is True


@pytest.mark.asyncio
async def test_admin_list_failure_keeps_previous_added_while_rights_load() -> None:
    r = _registry()
    with _patch_rights({"setup": True}, {}, [7]):
        await r.load()
    with patch(f"{P}.list_web_admins", AsyncMock(side_effect=RuntimeError("db"))), \
         patch(f"{P}.load_defaults", AsyncMock(return_value={"setup": False})), \
         patch(f"{P}.load_custom", AsyncMock(return_value={})):
        await r.load()
    assert r.added == frozenset({7})
    assert r.defaults() == {"setup": False} and r.rights_loaded is True


@pytest.mark.asyncio
async def test_first_admin_list_failure_then_ensure_retries() -> None:
    r = _registry()
    with patch(f"{P}.list_web_admins", AsyncMock(side_effect=RuntimeError("db"))):
        await r.load()
    assert r.loaded is False and r.rights_loaded is True
    with _patch_rights({}, {}, [7]):
        await r.ensure_loaded()
    assert r.loaded and r.is_admin(7)


@pytest.mark.asyncio
async def test_failed_admin_list_keeps_previous_added() -> None:
    r = _registry()
    with _patch_rights({}, {}, [7]):
        await r.load()
    with patch(f"{P}.list_web_admins", AsyncMock(side_effect=RuntimeError("db"))):
        await r.load()
    assert r.added == frozenset({7})
    assert r.loaded is True


def test_allow_all_helper_marks_rights_loaded_and_allows_admins() -> None:
    from bot.services.admin_rights import RIGHTS
    from tests.conftest import allow_all

    r = _registry()
    r._added = [7]
    allow_all(r)
    assert r.rights_loaded is True
    assert all(r.can(7, x.key) for x in RIGHTS)
    assert not r.can(99, "setup")
