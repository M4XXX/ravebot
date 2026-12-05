from bot.services import admin_rights as ar
from bot.services.admin_rights import OWNER_ONLY_COMMANDS, RIGHTS, resolve

DEFAULTS = {"setup": True, "dj add": False}


def _r(**kw):
    base = {
        "is_owner": False,
        "is_admin": True,
        "custom": None,
        "defaults": DEFAULTS,
        "key": "setup",
    }
    base.update(kw)
    return resolve(**base)


def test_resolve_owner_always_true() -> None:
    assert _r(is_owner=True, is_admin=False, key="nope")
    assert _r(is_owner=True, custom={"setup": False})


def test_resolve_non_admin_false() -> None:
    assert not _r(is_admin=False)


def test_custom_set_ignores_defaults() -> None:
    assert not _r(custom={"setup": False})
    assert _r(custom={"dj add": True}, key="dj add")


def test_no_custom_follows_defaults() -> None:
    assert _r()
    assert not _r(key="dj add")


def test_missing_value_is_off_even_with_custom_set() -> None:
    assert not _r(custom={}, key="setup")
    assert not _r(defaults={}, key="setup")


def test_unknown_key_false_for_admin() -> None:
    assert not _r(key="no such right")


def test_every_right_has_label_and_known_group() -> None:
    groups = {name for name, _ in ar.GROUPS}
    assert [n for n, _ in ar.GROUPS] == [
        "Setup", "Schedule", "Events", "DJs", "Posters", "Announcements",
    ]
    for right in RIGHTS:
        assert right.label.strip()
        assert right.group in groups


def test_keys_unique_and_no_owner_only_command_is_a_right() -> None:
    keys = [r.key for r in RIGHTS]
    assert len(keys) == len(set(keys)) == len(ar.RIGHT_KEYS)
    assert not set(keys) & OWNER_ONLY_COMMANDS


def test_rights_version_changes_when_keys_change(monkeypatch) -> None:
    before = ar.rights_version()
    assert before == ar.rights_version()
    monkeypatch.setattr(ar, "RIGHTS", ar.RIGHTS[:-1])
    assert ar.rights_version() != before
