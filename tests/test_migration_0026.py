"""Migration 0026: the image kind of poster_assets."""
import importlib.util
import pathlib
from unittest.mock import patch

_PATH = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"


def _load():
    spec = importlib.util.spec_from_file_location("m0026", _PATH / "0026_poster_images.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sql(op) -> str:
    """Every executed statement with runs of whitespace collapsed."""
    return "\n".join(" ".join(c.args[0].split()) for c in op.execute.call_args_list)


def test_chain() -> None:
    m = _load()
    assert (m.revision, m.down_revision) == ("0026", "0025")


def test_0026_upgrade() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.upgrade()
    sql = _sql(op)
    assert "ALTER TABLE poster_assets DROP CONSTRAINT poster_assets_kind_check" in sql
    assert (
        "ADD CONSTRAINT poster_assets_kind_check "
        "CHECK (kind IN ('club_logo', 'qr', 'font', 'image'))"
    ) in sql


def test_0026_downgrade() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.downgrade()
    sql = _sql(op)
    delete = "DELETE FROM poster_assets WHERE kind = 'image'"
    restored = "CHECK (kind IN ('club_logo', 'qr', 'font'))"
    assert delete in sql and restored in sql
    assert sql.index(delete) < sql.index(restored)
