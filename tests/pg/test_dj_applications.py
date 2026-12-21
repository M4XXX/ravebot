"""DJ application storage against real Postgres."""
import asyncio

import asyncpg
import pytest

from bot.db import dj_applications as d

G, U = 10, 20


async def test_open_twice_returns_the_same_row(pool) -> None:
    first, created = await d.open_application(pool, G, U)
    second, created_again = await d.open_application(pool, G, U)
    assert created is True and created_again is False
    assert first.id == second.id and first.status == "open"
    assert await d.active_for(pool, G, U) == first
    assert await d.get(pool, first.id) == first


async def test_concurrent_opens_create_one_row(pool) -> None:
    results = await asyncio.gather(*(d.open_application(pool, G, U) for _ in range(5)))
    assert len({app.id for app, _ in results}) == 1
    assert sum(1 for _, created in results if created) == 1
    assert await pool.fetchval("SELECT count(*) FROM dj_applications") == 1


async def test_decide_only_from_open(pool) -> None:
    app, _ = await d.open_application(pool, G, U)
    assert await d.decide(pool, app.id, "declined", 7) is True
    assert await d.decide(pool, app.id, "approved", 8) is False
    row = await d.get(pool, app.id)
    assert row is not None and row.status == "declined" and row.decided_by == 7


async def test_close_from_declined_frees_the_member(pool) -> None:
    app, _ = await d.open_application(pool, G, U)
    await d.decide(pool, app.id, "declined", 7)
    again, created = await d.open_application(pool, G, U)
    assert created is False and again.id == app.id and again.status == "declined"
    assert await d.close(pool, app.id, "open") is False
    assert await d.close(pool, app.id, "declined") is True
    assert await d.close(pool, app.id, "declined") is False
    fresh, created = await d.open_application(pool, G, U)
    assert created is True and fresh.id != app.id


async def test_lists_counts_and_message_lookup(pool) -> None:
    a, _ = await d.open_application(pool, G, 1)
    b, _ = await d.open_application(pool, G, 2)
    c, _ = await d.open_application(pool, G, 3)
    await d.open_application(pool, G + 1, 1)
    await d.decide(pool, b.id, "declined", 7)
    await d.decide(pool, c.id, "approved", 7)
    await d.set_review_message(pool, a.id, 55, 66)
    assert [x.id for x in await d.list_open(pool, G)] == [a.id]
    assert [x.id for x in await d.list_declined(pool, G)] == [b.id]
    assert await d.count_open(pool, G) == 1
    found = await d.by_message(pool, 66)
    assert found is not None and found.id == a.id and found.review_channel_id == 55
    assert await d.by_message(pool, 67) is None


async def test_the_index_rejects_a_second_active_row(pool) -> None:
    await pool.execute(
        "INSERT INTO dj_applications (guild_id, user_id, status) VALUES (1, 2, 'open')"
    )
    for status in ("open", "declined"):
        with pytest.raises(asyncpg.UniqueViolationError):
            await pool.execute(
                "INSERT INTO dj_applications (guild_id, user_id, status) VALUES (1, 2, $1)",
                status,
            )
    await pool.execute("UPDATE dj_applications SET status = 'closed'")
    await pool.execute(
        "INSERT INTO dj_applications (guild_id, user_id, status) VALUES (1, 2, 'closed')"
    )
    await pool.execute(
        "INSERT INTO dj_applications (guild_id, user_id, status) VALUES (1, 2, 'open')"
    )
    with pytest.raises(asyncpg.CheckViolationError):
        await pool.execute(
            "INSERT INTO dj_applications (guild_id, user_id, status) VALUES (1, 3, 'bogus')"
        )


async def test_answers_are_stored_with_the_application(pool) -> None:
    answers = {"about": "Zeile 1\n\"Zitat\" \U0001f3a7", "genres": "Techno"}
    app, _ = await d.open_application(pool, G, U, answers)
    assert app.answers == answers
    assert (await d.list_open(pool, G))[0].answers == answers
    plain, _ = await d.open_application(pool, G, U + 1)
    assert plain.answers == {}
