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
    last = conn.executed[-1][0]
    assert "setval" in last and "max(id)" in last


async def test_a_backup_without_the_history_table_leaves_it_alone() -> None:
    conn = _Conn(history_rows=0)
    await restore._write(conn, _converted(with_history=False), SEQUENCES)  # type: ignore[arg-type]
    assert "admin_history" not in conn.truncated()
    assert "admin_history" not in conn.inserted
    assert conn.set_sequences() == ['public."guest_dj_id_seq"']
    assert not any("admin_history" in sql for sql, _ in conn.executed)


async def test_the_restore_itself_adds_no_history_entry() -> None:
    """The "restored a backup" entry is written by the web route after the restore."""
    conn = _Conn(history_rows=2)
    await restore._write(conn, _converted(), SEQUENCES)  # type: ignore[arg-type]
    assert not any(
        "INSERT INTO" in sql and "admin_history" in sql for sql, _ in conn.executed
    )
