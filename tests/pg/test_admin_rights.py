"""Admin rights storage against real Postgres."""
import asyncpg
import pytest

from bot.db.admin_rights import (
    clear_custom,
    load_custom,
    load_defaults,
    save_custom,
    save_defaults,
)
from bot.db.web_admins import add_web_admin, remove_web_admin
from bot.services.admin_rights import RIGHTS


async def test_defaults_are_seeded_and_replaced(pool) -> None:
    defaults = await load_defaults(pool)
    assert len(defaults) == len(RIGHTS) and all(defaults.values())
    await save_defaults(pool, {"setup": False, "dj add": True})
    assert await load_defaults(pool) == {"setup": False, "dj add": True}


async def test_custom_set_saved_reloaded_and_cleared(pool) -> None:
    await add_web_admin(pool, 7)
    assert await save_custom(pool, 7, {"setup": False, "dj add": True}) is True
    assert await load_custom(pool) == {7: {"setup": False, "dj add": True}}
    assert await save_custom(pool, 7, {"dj edit": False}) is True
    assert await load_custom(pool) == {7: {"dj edit": False}}
    await clear_custom(pool, 7)
    assert await load_custom(pool) == {}


async def test_removing_the_admin_deletes_the_custom_set(pool) -> None:
    await add_web_admin(pool, 7)
    await save_custom(pool, 7, {"setup": False})
    assert await remove_web_admin(pool, 7) is True
    assert await load_custom(pool) == {}
    await add_web_admin(pool, 7)
    assert await load_custom(pool) == {}


async def test_save_custom_for_a_removed_admin_writes_nothing(pool) -> None:
    assert await save_custom(pool, 9, {"setup": False}) is False
    assert await load_custom(pool) == {}


async def test_foreign_key_rejects_unknown_admin(pool) -> None:
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await pool.execute(
            "INSERT INTO admin_rights (discord_user_id, right_key, allowed) VALUES (9, 'x', TRUE)"
        )
