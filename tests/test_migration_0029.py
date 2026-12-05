"""Migration 0029: admin_right_defaults and admin_rights."""
import importlib.util
import pathlib
from unittest.mock import patch

_PATH = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions"

# Literal copy on purpose: the migration must not change when the registry does.
_KEYS = [
    "setup",
    "config show",
    "schedule show",
    "schedule default",
    "schedule apply",
    "schedule rule add",
    "schedule rule edit",
    "schedule rule remove",
    "create event",
    "edit event",
    "cancel event",
    "post lineup update",
    "button:lineup-info",
    "button:log-reply",
    "book dj slot",
    "cancel dj slot",
    "automatic dj booking",
    "list all djs",
    "dj add",
    "dj edit",
    "dj remove",
    "poster show",
    "poster enable",
    "poster disable",
    "poster channel",
    "button:poster-review",
    "announcements show",
    "announcements channel",
    "announcements general",
    "announcements start",
    "announcements publish",
    "announcements poster",
    "announcements rule add",
    "announcements rule edit",
    "announcements rule remove",
]


def _load():
    spec = importlib.util.spec_from_file_location("m0029", _PATH / "0029_admin_rights.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sql(op) -> str:
    return "\n".join(" ".join(c.args[0].split()) for c in op.execute.call_args_list)


def test_chain() -> None:
    m = _load()
    assert (m.revision, m.down_revision) == ("0029", "0028")


def test_0029_upgrade_creates_both_tables() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.upgrade()
    sql = _sql(op)
    assert (
        "CREATE TABLE admin_right_defaults (right_key TEXT PRIMARY KEY, "
        "allowed BOOLEAN NOT NULL)" in sql
    )
    assert "CREATE TABLE admin_rights (" in sql
    assert (
        "discord_user_id BIGINT NOT NULL REFERENCES web_admins(discord_user_id) "
        "ON DELETE CASCADE" in sql
    )
    assert "PRIMARY KEY (discord_user_id, right_key)" in sql


def test_0029_upgrade_seeds_every_key_allowed() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.upgrade()
    sql = _sql(op)
    assert len(_KEYS) == 35
    for key in _KEYS:
        assert f"('{key}', TRUE)" in sql
    assert sql.count(", TRUE)") == len(_KEYS)


def test_0029_downgrade_drops_both_tables() -> None:
    m = _load()
    with patch.object(m, "op") as op:
        m.downgrade()
    sql = _sql(op)
    assert "DROP TABLE admin_rights" in sql
    assert "DROP TABLE admin_right_defaults" in sql
