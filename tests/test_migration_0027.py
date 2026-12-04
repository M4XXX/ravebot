"""Migration 0027: poster_presets and the preset columns of poster_templates."""
import importlib.util
import pathlib
from unittest.mock import patch

_PATH = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"


def _load():
    spec = importlib.util.spec_from_file_location("m0027", _PATH / "0027_poster_presets.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sql(op) -> str:
    """Every executed statement with runs of whitespace collapsed."""
    return "\n".join(" ".join(c.args[0].split()) for c in op.execute.call_args_list)


def test_chain() -> None:
    m = _load()
    assert (m.revision, m.down_revision) == ("0027", "0026")


def test_0027_upgrade() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.upgrade()
    sql = _sql(op)
    assert "CREATE TABLE poster_presets (" in sql
    assert "name TEXT NOT NULL" in sql and "template TEXT NOT NULL" in sql
    assert "guild_id BIGINT NOT NULL" in sql
    assert "updated_at TIMESTAMPTZ NOT NULL DEFAULT now()" in sql
    assert (
        "CREATE UNIQUE INDEX poster_presets_name ON poster_presets (guild_id, lower(name))"
    ) in sql
    assert "ADD COLUMN preset_ref TEXT NOT NULL DEFAULT ''" in sql
    assert "ADD COLUMN preset_name TEXT NOT NULL DEFAULT ''" in sql


def test_0027_downgrade() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.downgrade()
    sql = _sql(op)
    assert "DROP COLUMN preset_ref" in sql and "DROP COLUMN preset_name" in sql
    assert "DROP TABLE poster_presets" in sql
