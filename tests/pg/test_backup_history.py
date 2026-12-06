"""A restore keeps the admin history (spec call 10, real PostgreSQL).

The current history rows stay; only an empty history takes the backup's rows. A backup
without the table restores without touching the history. The "restored a backup" entry
is written by the web route after the restore, never by the restore itself.
"""
import gzip
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg

from bot.backup import restore
from bot.backup.export import export_database
from bot.db import history as db_history
from bot.db import pool as db_pool
from bot.services.history import OWNER, HistoryService
from bot.ui import texts
from tests.pg import URL, run_alembic

GUILD = 1


def _ctx(pool):  # noqa: ANN001, ANN202
    return SimpleNamespace(
        db=pool, maintenance=None, sync_problem=None, notion_client=None, sync_cycle=None,
        admins=SimpleNamespace(load=AsyncMock()), config=SimpleNamespace(postgres_url=URL),
    )


async def _add(pool, summary: str, actor_kind: str = "admin") -> int:  # noqa: ANN001
    return await db_history.insert(
        pool, guild_id=GUILD, actor_kind=actor_kind, actor_id=2, actor_name="Alice",
        area="config", action="set", summary=summary, old_value="a", new_value="b", count=None,
    )


async def _hold_exists(pool) -> bool:  # noqa: ANN001
    return await pool.fetchval("SELECT to_regclass('public.admin_history_hold')") is not None


async def _history(pool) -> list[dict]:  # noqa: ANN001
    return [dict(r) for r in await pool.fetch("SELECT * FROM admin_history ORDER BY id")]


def _doc(data: bytes) -> dict:
    return json.loads(gzip.decompress(data))


def _pack(doc: dict) -> bytes:
    return gzip.compress(json.dumps(doc).encode())


async def _backup_with_history(pool, *summaries: str) -> bytes:  # noqa: ANN001
    """A backup holding the given history rows; the database history is empty afterwards."""
    await pool.execute("INSERT INTO djs (discord_user_id, dj_name) VALUES (5, 'Eve')")
    for summary in summaries:
        await _add(pool, summary)
    data = await export_database(pool)
    await pool.execute("TRUNCATE admin_history RESTART IDENTITY")
    await pool.execute("DELETE FROM djs")
    return data


async def test_current_history_is_kept_and_backup_rows_are_not_taken(  # noqa: ANN001
    pool, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    data = await _backup_with_history(pool, "old one", "old two", "old three")
    await _add(pool, "current one")
    await _add(pool, "current two")
    before = await _history(pool)
    result = await restore.import_database(_ctx(pool), data)
    assert result.ok, result.message
    assert await _history(pool) == before  # the restore itself adds no entry
    assert await pool.fetchval("SELECT dj_name FROM djs") == "Eve"
    # New entries do not collide with the kept rows (the backup's sequence is not used).
    new_id = await _add(pool, "after")
    assert new_id > max(r["id"] for r in before)


async def test_the_web_route_adds_exactly_one_entry_after_the_restore(  # noqa: ANN001
    pool, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    data = await _backup_with_history(pool, "old one")
    await _add(pool, "current one")
    before = await _history(pool)
    result = await restore.import_database(_ctx(pool), data)
    assert result.ok and result.change is not None
    # What bot/web/app.py record_change does with the result after the restore.
    service = HistoryService(pool, lambda: GUILD)
    await service.record(
        OWNER, "web:POST /backup/import", result.change.summary, count=result.change.count
    )
    after = await _history(pool)
    assert after[: len(before)] == before and len(after) == len(before) + 1
    assert after[-1]["summary"] == "restored a backup"
    assert after[-1]["actor_kind"] == "owner"
    assert after[-1]["count"] == len(_doc(data)["tables"])


async def test_empty_history_takes_the_backup_rows(pool, tmp_path, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    await pool.execute("INSERT INTO djs (discord_user_id, dj_name) VALUES (5, 'Eve')")
    for summary in ("one", "two", "three"):
        await _add(pool, summary)
    await pool.execute("DELETE FROM admin_history WHERE summary = 'one'")  # a gap in the ids
    backup_rows = await _history(pool)
    data = await export_database(pool)
    await pool.execute("TRUNCATE admin_history")
    await pool.execute("ALTER SEQUENCE admin_history_id_seq RESTART")
    result = await restore.import_database(_ctx(pool), data)
    assert result.ok, result.message
    assert await _history(pool) == backup_rows  # same ids, same values
    new_id = await _add(pool, "after")
    assert new_id > max(r["id"] for r in backup_rows)


async def test_empty_history_and_a_backup_sequence_behind_its_rows(  # noqa: ANN001
    pool, tmp_path, monkeypatch
) -> None:
    """The sequence is moved past the highest restored id even when the file says less."""
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    data = await _backup_with_history(pool, "one", "two")
    doc = _doc(data)
    doc["sequences"]["admin_history_id_seq"] = {"last_value": 1, "is_called": False}
    result = await restore.import_database(_ctx(pool), _pack(doc))
    assert result.ok, result.message
    assert [r["summary"] for r in await _history(pool)] == ["one", "two"]
    assert await _add(pool, "after") == 3


async def test_a_backup_without_the_table_leaves_the_history(  # noqa: ANN001
    pool, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    doc = _doc(await _backup_with_history(pool, "old one"))
    del doc["tables"]["admin_history"]  # a file made before revision 0031 has no table
    await _add(pool, "current one")
    await _add(pool, "current two")
    before = await _history(pool)
    result = await restore.import_database(_ctx(pool), _pack(doc))
    assert result.ok, result.message
    assert await _history(pool) == before
    assert await _add(pool, "after") > max(r["id"] for r in before)
    # Also into an empty history: it stays empty.
    await pool.execute("TRUNCATE admin_history")
    assert (await restore.import_database(_ctx(pool), _pack(doc))).ok
    assert await _history(pool) == []


async def test_a_failed_restore_leaves_the_history(pool, tmp_path, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    doc = _doc(await _backup_with_history(pool, "old one"))
    doc["tables"]["djs"]["rows"].append(doc["tables"]["djs"]["rows"][0])  # duplicate key
    await _add(pool, "current one")
    before = await _history(pool)
    result = await restore.import_database(_ctx(pool), _pack(doc))
    assert result == restore.ActionResult(False, texts.IMPORT_DB_ERROR)
    assert await _history(pool) == before
    # An empty history stays empty when the restore fails after taking the backup's rows.
    await pool.execute("TRUNCATE admin_history")
    assert not (await restore.import_database(_ctx(pool), _pack(doc))).ok
    assert await _history(pool) == []


async def test_bad_history_rows_fail_the_restore_like_other_tables(  # noqa: ANN001
    pool, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    doc = _doc(await _backup_with_history(pool, "old one"))
    table = doc["tables"]["admin_history"]
    names = [c["name"] for c in table["columns"]]
    table["rows"][0][names.index("actor_kind")] = "robot"
    result = await restore.import_database(_ctx(pool), _pack(doc))
    assert result == restore.ActionResult(False, texts.IMPORT_DB_ERROR)
    assert await _history(pool) == [] and await pool.fetchval("SELECT count(*) FROM djs") == 0
    # A row without a required column fails the same way.
    doc = _doc(await _backup_with_history(pool, "old one"))
    table = doc["tables"]["admin_history"]
    drop = [c["name"] for c in table["columns"]].index("summary")
    del table["columns"][drop]
    for row in table["rows"]:
        del row[drop]
    result = await restore.import_database(_ctx(pool), _pack(doc))
    assert result == restore.ActionResult(False, texts.IMPORT_DB_ERROR)
    assert await _history(pool) == []


async def test_round_trip_keeps_the_history(pool, tmp_path, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    await pool.execute("INSERT INTO djs (discord_user_id, dj_name) VALUES (5, 'Eve')")
    await _add(pool, "one")
    await _add(pool, "two", actor_kind="owner")
    before = await _history(pool)
    data = await export_database(pool)
    result = await restore.import_database(_ctx(pool), data)
    assert result.ok, result.message
    assert await _history(pool) == before
    assert await _add(pool, "three") > max(r["id"] for r in before)


async def test_an_older_backup_without_the_table_keeps_the_history(  # noqa: ANN001
    schema, tmp_path, monkeypatch
) -> None:
    """A file of a revision before the table goes down and up again (the table is dropped
    and created on the way); the current history rows come back after the restore."""
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    order = db_pool.revision_order()
    before_table = order[order.index("0031") - 1]
    try:
        run_alembic("downgrade", "base")
        run_alembic("upgrade", before_table)
        pool = await asyncpg.create_pool(URL, min_size=1, max_size=4)
        try:
            await pool.execute("INSERT INTO djs (discord_user_id, dj_name) VALUES (5, 'Eve')")
            data = await export_database(pool)
        finally:
            await pool.close()
        run_alembic("upgrade", "head")
        pool = await asyncpg.create_pool(URL, min_size=1, max_size=4)
        try:
            await _add(pool, "current one")
            await _add(pool, "current two", actor_kind="owner")
            before = await _history(pool)
            result = await restore.import_database(_ctx(pool), data)
            assert result.ok and result.message == texts.IMPORT_DONE_MIGRATED, result.message
            assert await _history(pool) == before
            assert await pool.fetchval("SELECT dj_name FROM djs") == "Eve"
            assert await _add(pool, "after") > max(r["id"] for r in before)
            assert await _hold_exists(pool) is False  # dropped in the final transaction
        finally:
            await pool.close()
    finally:
        run_alembic("upgrade", "head")


async def test_a_leftover_hold_table_breaks_neither_export_nor_import(  # noqa: ANN001
    pool, tmp_path, monkeypatch
) -> None:
    """A holding table left by a failed restore is not exported and is dropped by the
    next import in its final transaction."""
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    await _add(pool, "current one")
    await pool.execute(
        "CREATE TABLE admin_history_hold AS SELECT * FROM admin_history"
    )
    before = await _history(pool)
    data = await export_database(pool)
    assert "admin_history_hold" not in _doc(data)["tables"]
    result = await restore.import_database(_ctx(pool), data)
    assert result.ok, result.message
    assert await _history(pool) == before
    assert await _hold_exists(pool) is False


async def test_an_older_backup_whose_final_step_fails_keeps_the_held_rows(  # noqa: ANN001
    schema, tmp_path, monkeypatch
) -> None:
    """The history waits in the holding table, not in memory: when the final transaction
    fails the rows are still in the database; the next import drops the table."""
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    order = db_pool.revision_order()
    before_table = order[order.index("0031") - 1]
    try:
        run_alembic("downgrade", "base")
        run_alembic("upgrade", before_table)
        pool = await asyncpg.create_pool(URL, min_size=1, max_size=4)
        try:
            data = await export_database(pool)
        finally:
            await pool.close()
        run_alembic("upgrade", "head")
        pool = await asyncpg.create_pool(URL, min_size=1, max_size=4)
        try:
            await _add(pool, "current one")
            before = await _history(pool)

            async def broken(conn):  # noqa: ANN001, ANN202
                raise asyncpg.PostgresError("the final step failed")

            monkeypatch.setattr(restore, "_put_back_history", broken)
            result = await restore.import_database(_ctx(pool), data)
            assert result == restore.ActionResult(False, texts.IMPORT_DB_ERROR)
            held = [dict(r) for r in await pool.fetch(
                "SELECT * FROM admin_history_hold ORDER BY id"
            )]
            assert held == before
            monkeypatch.undo()
            monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
            assert (await restore.import_database(_ctx(pool), await export_database(pool))).ok
            assert await _hold_exists(pool) is False
        finally:
            await pool.close()
    finally:
        run_alembic("upgrade", "head")
