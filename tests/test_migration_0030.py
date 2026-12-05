"""Migration 0030: dj_applications."""
import importlib.util
import pathlib
from unittest.mock import patch

_PATH = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"


def _load():
    spec = importlib.util.spec_from_file_location("m0030", _PATH / "0030_dj_applications.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sql(op) -> str:
    return "\n".join(" ".join(c.args[0].split()) for c in op.execute.call_args_list)


def test_chain() -> None:
    m = _load()
    assert (m.revision, m.down_revision) == ("0030", "0029")


def test_upgrade_creates_table_and_indexes() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.upgrade()
    sql = _sql(op)
    assert "CREATE TABLE dj_applications (" in sql
    assert "id BIGSERIAL PRIMARY KEY" in sql
    assert "guild_id BIGINT NOT NULL" in sql and "user_id BIGINT NOT NULL" in sql
    assert "CHECK (status IN ('open', 'approved', 'declined', 'closed'))" in sql
    assert "review_channel_id BIGINT" in sql and "review_message_id BIGINT" in sql
    assert "decided_by BIGINT" in sql
    assert "created_at TIMESTAMPTZ NOT NULL DEFAULT now()" in sql
    assert "updated_at TIMESTAMPTZ NOT NULL DEFAULT now()" in sql
    assert (
        "CREATE UNIQUE INDEX dj_applications_active ON dj_applications (guild_id, user_id) "
        "WHERE status IN ('open', 'declined')" in sql
    )
    assert "CREATE INDEX dj_applications_message ON dj_applications (review_message_id)" in sql


def test_downgrade_drops_table() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.downgrade()
    assert "DROP TABLE dj_applications" in _sql(op)
