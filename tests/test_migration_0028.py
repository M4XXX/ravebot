"""Migration 0028: the Discord user name of a guest DJ (djs.discord_name)."""
import importlib.util
import pathlib
from unittest.mock import patch

_PATH = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"


def _load():
    spec = importlib.util.spec_from_file_location("m0028", _PATH / "0028_dj_discord_name.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sql(op) -> str:
    """Every executed statement with runs of whitespace collapsed."""
    return "\n".join(" ".join(c.args[0].split()) for c in op.execute.call_args_list)


def test_chain() -> None:
    m = _load()
    assert (m.revision, m.down_revision) == ("0028", "0027")


def test_0028_upgrade() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.upgrade()
    sql = _sql(op)
    assert "ALTER TABLE djs ADD COLUMN discord_name TEXT NULL" in sql
    assert "CREATE UNIQUE INDEX ux_djs_discord_name ON djs (lower(discord_name))" in sql


def test_0028_downgrade() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.downgrade()
    sql = _sql(op)
    assert "DROP INDEX IF EXISTS ux_djs_discord_name" in sql
    assert "ALTER TABLE djs DROP COLUMN discord_name" in sql
