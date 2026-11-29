"""Migration 0024: poster tables and the poster columns of announcement_posts."""
import importlib.util
import pathlib
from unittest.mock import patch

_PATH = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"
_TABLES = (
    "poster_templates",
    "poster_assets",
    "poster_backgrounds",
    "posters",
    "poster_votes",
)


def _load():
    spec = importlib.util.spec_from_file_location(
        "m0024", _PATH / "0024_event_posters.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sql(op) -> str:
    """Every executed statement with runs of whitespace collapsed."""
    return "\n".join(" ".join(c.args[0].split()) for c in op.execute.call_args_list)


def test_chain() -> None:
    m = _load()
    assert (m.revision, m.down_revision) == ("0024", "0023")


def test_0024_upgrade() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.upgrade()
    sql = _sql(op)
    for table in _TABLES:
        assert f"CREATE TABLE {table} (" in sql
    assert "guild_id BIGINT PRIMARY KEY" in sql
    assert "template TEXT NOT NULL" in sql
    assert "CHECK (kind IN ('club_logo', 'qr', 'font'))" in sql
    assert (
        "CREATE UNIQUE INDEX poster_assets_single ON poster_assets (guild_id, kind) "
        "WHERE kind IN ('club_logo', 'qr')"
    ) in sql
    assert "attachment_id BIGINT PRIMARY KEY" in sql
    assert "state TEXT NOT NULL DEFAULT 'ok' CHECK (state IN ('ok', 'rejected', 'removed'))" in sql
    assert "last_used_at TIMESTAMPTZ," in sql or "last_used_at TIMESTAMPTZ )" in sql
    assert "background BYTEA," in sql
    assert "image BYTEA," in sql
    assert "review_channel_id BIGINT," in sql
    assert "review_message_id BIGINT," in sql
    assert "review_closed BOOLEAN NOT NULL DEFAULT false" in sql
    assert "UNIQUE (event_id, version)" in sql
    assert "poster_id INTEGER NOT NULL REFERENCES posters (id) ON DELETE CASCADE" in sql
    assert "CHECK (vote IN ('accept', 'block'))" in sql
    assert "PRIMARY KEY (poster_id, admin_id)" in sql
    assert "ADD COLUMN with_poster BOOLEAN NOT NULL DEFAULT false" in sql
    assert "ADD COLUMN poster_id INTEGER" in sql


def test_0024_downgrade() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.downgrade()
    sql = _sql(op)
    assert "DROP COLUMN with_poster" in sql
    assert "DROP COLUMN poster_id" in sql
    for table in _TABLES:
        assert f"DROP TABLE {table}" in sql
    assert sql.index("DROP TABLE poster_votes") < sql.index("DROP TABLE posters")
