"""Migration 0031: admin_history."""
import importlib.util
import pathlib
from unittest.mock import patch

_PATH = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"


def _load():
    spec = importlib.util.spec_from_file_location("m0031", _PATH / "0031_admin_history.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sql(op) -> str:
    return "\n".join(" ".join(c.args[0].split()) for c in op.execute.call_args_list)


def test_chain() -> None:
    m = _load()
    assert (m.revision, m.down_revision) == ("0031", "0030")


def test_upgrade_creates_table_and_index() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.upgrade()
    sql = _sql(op)
    assert "CREATE TABLE admin_history (" in sql
    assert "id BIGSERIAL PRIMARY KEY" in sql
    assert "at TIMESTAMPTZ NOT NULL DEFAULT now()" in sql
    assert "guild_id BIGINT NOT NULL" in sql
    assert "actor_kind TEXT NOT NULL CHECK (actor_kind IN ('admin', 'owner'))" in sql
    assert "actor_id BIGINT" in sql and "actor_name TEXT NOT NULL" in sql
    assert "area TEXT NOT NULL" in sql and "action TEXT NOT NULL" in sql
    assert "summary TEXT NOT NULL" in sql
    assert "old_value TEXT" in sql and "new_value TEXT" in sql and "count INTEGER" in sql
    assert "CREATE INDEX admin_history_at ON admin_history (at)" in sql


def test_downgrade_drops_table() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.downgrade()
    assert "DROP TABLE admin_history" in _sql(op)
