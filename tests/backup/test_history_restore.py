"""Unit checks of how a restore treats the admin history (spec call 10), with a fake
connection that records the SQL: the current history is kept unless it is empty."""
from typing import Any

from bot.backup import restore

HISTORY_COLUMNS = ["id", "guild_id", "actor_kind", "actor_name", "area", "action", "summary"]
BACKUP_ROW = [9, 1, "admin", "Alice", "config", "set", "from the backup"]


class _Conn:
    """Answers the restore's queries; the current history has ``history_rows`` rows."""

    def __init__(self, history_rows: int) -> None:
        self.history_rows = history_rows
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.inserted: dict[str, list[list[object]]] = {}

    async def fetch(self, sql: str, *args: Any) -> list[Any]:
        return []  # no foreign keys

    async def fetchval(self, sql: str, *args: Any) -> object:
        assert "admin_history" in sql, sql
        return self.history_rows > 0

    async def execute(self, sql: str, *args: Any) -> str:
        self.executed.append((sql, args))
        return ""

    async def executemany(self, sql: str, rows: list[list[object]]) -> None:
        table = sql.split("public.")[1].split(" ")[0].strip('"')
        self.inserted[table] = rows

    def truncated(self) -> str:
        return next(sql for sql, _ in self.executed if sql.startswith("TRUNCATE"))

    def set_sequences(self) -> list[object]:
        return [args[0] for sql, args in self.executed if sql.startswith("SELECT setval($1")]


def _converted(with_history: bool = True) -> dict[str, tuple[list[str], list[list[object]]]]:
    tables: dict[str, tuple[list[str], list[list[object]]]] = {"djs": (["id"], [[1]])}
    if with_history:
        tables["admin_history"] = (HISTORY_COLUMNS, [BACKUP_ROW])
    return tables


SEQUENCES = {
    "guest_dj_id_seq": {"last_value": 4, "is_called": True},
    "admin_history_id_seq": {"last_value": 9, "is_called": True},
}


async def test_current_history_with_rows_is_kept() -> None:
    conn = _Conn(history_rows=3)
    await restore._write(conn, _converted(), SEQUENCES)  # type: ignore[arg-type]
    assert "admin_history" not in conn.truncated()
    assert '"djs"' in conn.truncated()
    assert "admin_history" not in conn.inserted and conn.inserted["djs"] == [[1]]
    # The backup's sequence state would hand out ids the kept rows already use.
    assert conn.set_sequences() == ['public."guest_dj_id_seq"']
    # No history row is added between the check and the restore's commit.
    assert any("LOCK TABLE public.admin_history" in sql for sql, _ in conn.executed)


async def test_empty_history_takes_the_backup_rows_and_moves_the_sequence() -> None:
    conn = _Conn(history_rows=0)
    await restore._write(conn, _converted(), SEQUENCES)  # type: ignore[arg-type]
    assert '"admin_history"' in conn.truncated()
    assert conn.inserted["admin_history"] == [BACKUP_ROW]
    assert 'public."admin_history_id_seq"' in conn.set_sequences()
    # After the backup's sequence state, the next id is moved past the highest row.
    sqls = [sql for sql, _ in conn.executed]
    file_state = next(
        i for i, (sql, args) in enumerate(conn.executed)
        if sql.startswith("SELECT setval($1") and args[0] == 'public."admin_history_id_seq"'
    )
    past_rows = [i for i, sql in enumerate(sqls) if "setval" in sql and "max(id)" in sql]
    assert past_rows and past_rows[0] > file_state


async def test_a_backup_without_the_history_table_leaves_it_alone() -> None:
    conn = _Conn(history_rows=0)
    await restore._write(conn, _converted(with_history=False), SEQUENCES)  # type: ignore[arg-type]
    assert "admin_history" not in conn.truncated()
    assert "admin_history" not in conn.inserted
    assert conn.set_sequences() == ['public."guest_dj_id_seq"']
    assert not any("admin_history" in sql for sql, _ in conn.executed)


class _Tx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _ImportConn(_Conn):
    """``_Conn`` with the transaction and the holding-table query of the import path."""

    def transaction(self) -> _Tx:
        return _Tx()

    async def fetchval(self, sql: str, *args: Any) -> object:
        if sql.startswith("SELECT to_regclass"):
            return None  # no holding table
        return await super().fetchval(sql, *args)


class _Pool:
    def __init__(self, conn: _ImportConn, revision: str) -> None:
        self.conn, self.revision = conn, revision

    async def fetchval(self, sql: str, *args: Any) -> object:
        assert "alembic_version" in sql
        return self.revision

    def acquire(self) -> "_Pool":
        return self

    async def __aenter__(self) -> _ImportConn:
        return self.conn

    async def __aexit__(self, *exc: object) -> bool:
        return False


def _backup_file() -> bytes:
    import gzip
    import json

    doc = {
        "format": "ravebot-backup", "version": 1, "alembic_revision": "0033",
        "created_at": "2026-12-01T00:00:00+00:00",
        "tables": {
            "djs": {"columns": [{"name": "id", "type": "bigint"}], "rows": [[1]]},
            "admin_history": {
                "columns": [{"name": c, "type": "text"} for c in HISTORY_COLUMNS],
                "rows": [[str(v) for v in BACKUP_ROW]],
            },
        },
        "sequences": {},
    }
    return gzip.compress(json.dumps(doc).encode())


async def test_import_database_returns_the_entry_and_records_none_itself(monkeypatch) -> None:
    """The "restored a backup" entry is the route's (from ``change``); the import itself
    records nothing and keeps the current history rows."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from bot.results import Change

    monkeypatch.setattr(restore, "write_safety_export", AsyncMock(return_value="/safe.gz"))
    monkeypatch.setattr(restore, "_check_schema", AsyncMock())
    conn = _ImportConn(history_rows=2)
    ctx = SimpleNamespace(
        db=_Pool(conn, "0033"), maintenance=None, sync_problem=None, notion_client=None,
        sync_cycle=None, admins=None, record_history=AsyncMock(),
    )
    result = await restore.import_database(ctx, _backup_file())
    assert result.ok, result.message
    assert result.change == Change("restored a backup", count=2)
    ctx.record_history.assert_not_awaited()
    assert "admin_history" not in conn.inserted and conn.inserted["djs"] == [[1]]
    # A leftover holding table of an earlier failed restore is dropped in the same commit.
    assert any("DROP TABLE IF EXISTS public.admin_history_hold" in sql for sql, _ in conn.executed)


# --- the holding table of a migrating restore ------------------------------------------


class _HoldConn(_ImportConn):
    def __init__(self, history_rows: int, hold: bool) -> None:
        super().__init__(history_rows)
        self.hold = hold

    async def fetchval(self, sql: str, *args: Any) -> object:
        if sql.startswith("SELECT to_regclass"):
            if args[0] == "public.admin_history_hold":
                return "admin_history_hold" if self.hold else None
            return "admin_history"
        return await super().fetchval(sql, *args)

    async def fetch(self, sql: str, *args: Any) -> list[Any]:
        if "information_schema.columns" in sql:
            assert args == ("admin_history_hold",)
            return [{"column_name": c} for c in HISTORY_COLUMNS]
        return []


async def test_hold_copies_the_history_after_dropping_a_leftover() -> None:
    conn = _HoldConn(history_rows=2, hold=False)
    assert await restore._hold_history(_Pool(conn, "x"))
    sqls = [sql for sql, _ in conn.executed]
    assert sqls == [
        "DROP TABLE IF EXISTS public.admin_history_hold",
        "CREATE TABLE public.admin_history_hold AS SELECT * FROM public.admin_history",
    ]


async def test_put_back_fills_an_empty_history_from_the_hold_and_drops_it() -> None:
    conn = _HoldConn(history_rows=0, hold=True)
    await restore._put_back_history(conn)  # type: ignore[arg-type]
    sqls = [sql for sql, _ in conn.executed]
    insert = next(sql for sql in sqls if sql.startswith("INSERT INTO public.admin_history "))
    assert "SELECT" in insert and "FROM public.admin_history_hold" in insert
    assert '"summary"' in insert and "OVERRIDING SYSTEM VALUE" in insert
    assert any("max(id)" in sql for sql in sqls)
    assert "DROP TABLE IF EXISTS public.admin_history_hold" in sqls


async def test_put_back_keeps_a_filled_history_and_still_drops_the_hold() -> None:
    conn = _HoldConn(history_rows=3, hold=True)
    await restore._put_back_history(conn)  # type: ignore[arg-type]
    assert [sql for sql, _ in conn.executed] == [
        "DROP TABLE IF EXISTS public.admin_history_hold"
    ]


async def test_put_back_without_a_hold_does_nothing() -> None:
    conn = _HoldConn(history_rows=0, hold=False)
    await restore._put_back_history(conn)  # type: ignore[arg-type]
    assert conn.executed == []
