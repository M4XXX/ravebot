"""Migration 0025: the discord_events table."""
import importlib.util
import pathlib
from unittest.mock import patch

_PATH = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"


def _load():
    spec = importlib.util.spec_from_file_location(
        "m0025", _PATH / "0025_discord_events.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sql(op) -> str:
    """Every executed statement with runs of whitespace collapsed."""
    return "\n".join(" ".join(c.args[0].split()) for c in op.execute.call_args_list)


def test_chain() -> None:
    m = _load()
    assert (m.revision, m.down_revision) == ("0025", "0024")


def test_0025_upgrade() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.upgrade()
    sql = _sql(op)
    assert "CREATE TABLE discord_events (" in sql
    assert "event_id TEXT PRIMARY KEY" in sql
    assert "discord_event_id BIGINT," in sql
    assert "state TEXT NOT NULL DEFAULT 'claimed'" in sql
    assert "digest TEXT NOT NULL DEFAULT ''" in sql
    assert "poster_id INTEGER," in sql
    assert "created_at TIMESTAMPTZ NOT NULL DEFAULT now()" in sql


def test_0025_downgrade() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.downgrade()
    assert "DROP TABLE discord_events" in _sql(op)
