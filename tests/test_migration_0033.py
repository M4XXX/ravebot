"""Migration 0033: discord_events.cover_font."""
import importlib.util
from pathlib import Path
from unittest.mock import patch

_PATH = Path(__file__).parent.parent / "migrations" / "versions"


def _load():  # noqa: ANN202
    path = _PATH / "0033_discord_event_cover_font.py"
    spec = importlib.util.spec_from_file_location("m0033", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_upgrade_and_downgrade() -> None:
    m = _load()
    assert (m.revision, m.down_revision) == ("0033", "0032")
    with patch.object(m, "op") as op:
        m.upgrade()
        m.downgrade()
    sql = [c.args[0] for c in op.execute.call_args_list]
    assert sql == [
        "ALTER TABLE discord_events ADD COLUMN cover_font TEXT",
        "ALTER TABLE discord_events DROP COLUMN cover_font",
    ]
