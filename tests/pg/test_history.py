"""Admin history storage against real Postgres."""
import datetime

import asyncpg
import pytest

from bot.db import history as h

G = 10


async def _add(pool, n: int = 1, guild: int = G) -> list[int]:
    return [
        await h.insert(
            pool, guild_id=guild, actor_kind="admin", actor_id=7, actor_name="Alice",
            area="config", action="set", summary=f"change {i}", old_value="a",
            new_value="b", count=None,
        )
        for i in range(n)
    ]


async def test_list_page_newest_first_and_limit(pool) -> None:
    ids = await _add(pool, 5)
    page = await h.list_page(pool, G, None, 3)
    assert [e.id for e in page] == ids[::-1][:3]
    assert page[0].summary == "change 4" and page[0].actor_name == "Alice"
    assert page[0].old_value == "a" and page[0].count is None


async def test_before_id_excludes_that_id_and_newer(pool) -> None:
    ids = await _add(pool, 4)
    page = await h.list_page(pool, G, ids[2])
    assert [e.id for e in page] == [ids[1], ids[0]]


async def test_26_rows_give_25_then_1(pool) -> None:
    await _add(pool, 26)
    first = await h.list_page(pool, G, None)
    assert len(first) == 25
    second = await h.list_page(pool, G, first[-1].id)
    assert len(second) == 1
    assert {e.id for e in first}.isdisjoint(e.id for e in second)


async def test_insert_between_pages_does_not_shift_the_next_page(pool) -> None:
    await _add(pool, 26)
    first = await h.list_page(pool, G, None)
    await _add(pool, 1)
    second = await h.list_page(pool, G, first[-1].id)
    assert len(second) == 1
    assert second[0].id not in {e.id for e in first}


async def test_list_is_per_guild(pool) -> None:
    await _add(pool, 2)
    await _add(pool, 3, guild=99)
    assert len(await h.list_page(pool, G, None)) == 2
    assert await h.count(pool, G) == 2 and await h.count(pool, 99) == 3


async def test_delete_older_than(pool) -> None:
    ids = await _add(pool, 3)
    old = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
    await pool.execute("UPDATE admin_history SET at = $1 WHERE id = ANY($2)", old, ids[:2])
    cutoff = datetime.datetime(2021, 1, 1, tzinfo=datetime.UTC)
    assert await h.delete_older_than(pool, cutoff) == 2
    assert [e.id for e in await h.list_page(pool, G, None)] == [ids[2]]
    assert await h.delete_older_than(pool, cutoff) == 0


async def test_latest_and_count(pool) -> None:
    assert await h.latest(pool, G) is None and await h.count(pool, G) == 0
    ids = await _add(pool, 3)
    latest = await h.latest(pool, G)
    assert latest is not None and latest.id == ids[-1]
    assert await h.count(pool, G) == 3


async def test_actor_kind_check_rejects_other_values(pool) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await h.insert(
            pool, guild_id=G, actor_kind="bot", actor_id=None, actor_name="x", area="a",
            action="b", summary="s", old_value=None, new_value=None, count=None,
        )
