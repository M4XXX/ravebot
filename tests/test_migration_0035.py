"""Migration 0035: event names."""
import importlib.util
from pathlib import Path
from unittest.mock import patch

_FILE = Path(__file__).parent.parent / "migrations/versions/0035_event_names.py"


def test_upgrade_and_downgrade() -> None:
    spec = importlib.util.spec_from_file_location("m0035", _FILE)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert (m.revision, m.down_revision) == ("0035", "0034")
    with patch.object(m, "op") as op:
        m.upgrade()
        up = " ".join(c.args[0] for c in op.execute.call_args_list)
        op.reset_mock()
        m.downgrade()
        down = " ".join(c.args[0] for c in op.execute.call_args_list)
    for column in ("name_by_hand", "cover_title"):
        assert f"ADD COLUMN {column}" in up and f"DROP COLUMN {column}" in down
