"""Migration 0034: one dj_channel_lineup_posts row per message."""
import importlib.util
from pathlib import Path
from unittest.mock import patch

_FILE = Path(__file__).parent.parent / "migrations/versions/0034_lineup_posts_per_message.py"


def test_upgrade_and_downgrade() -> None:
    spec = importlib.util.spec_from_file_location("m0034", _FILE)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert (m.revision, m.down_revision) == ("0034", "0033")
    with patch.object(m, "op") as op:
        m.upgrade()
        up = " ".join(c.args[0] for c in op.execute.call_args_list)
        op.reset_mock()
        m.downgrade()
        down = " ".join(c.args[0] for c in op.execute.call_args_list)
    assert "PRIMARY KEY (message_id)" in up and "ADD COLUMN snapshot" in up
    assert "PRIMARY KEY (channel_id)" in down and "DROP COLUMN snapshot" in down
