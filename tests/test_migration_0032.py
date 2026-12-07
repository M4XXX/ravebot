"""Migration 0032: admin_right_announced."""
import importlib.util
from pathlib import Path
from unittest.mock import patch

_PATH = Path(__file__).parent.parent / "migrations" / "versions"


def _load():  # noqa: ANN202
    spec = importlib.util.spec_from_file_location("m0032", _PATH / "0032_admin_right_announced.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_upgrade_and_downgrade() -> None:
    m = _load()
    assert (m.revision, m.down_revision) == ("0032", "0031")
    with patch.object(m, "op") as op:
        m.upgrade()
        m.downgrade()
    sql = [c.args[0] for c in op.execute.call_args_list]
    assert sql[0].startswith("CREATE TABLE admin_right_announced (")
    assert sql[1] == "DROP TABLE admin_right_announced"
