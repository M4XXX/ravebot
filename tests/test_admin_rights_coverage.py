"""Every slash command leaf is a right or owner-only, and every right maps to something real."""

from bot.services.admin_rights import BUTTON_RIGHTS, OWNER_ONLY_COMMANDS, RIGHTS
from tests.test_security_guard import _build, _cog_classes, _ctx


def _leaves(commands_) -> set[str]:
    found: set[str] = set()
    for command in commands_:
        children = getattr(command, "children", None)
        if children:
            found |= _leaves(children.values())
        else:
            found.add(command.qualified_name)
    return found


def _all_leaves() -> set[str]:
    ctx = _ctx()
    leaves: set[str] = set()
    for cls in _cog_classes():
        leaves |= _leaves(_build(cls, ctx).get_slash_commands())
    return leaves


def test_every_slash_command_leaf_is_a_right_or_owner_only() -> None:
    leaves = _all_leaves()
    assert len(leaves) >= 30
    command_rights = {r.key for r in RIGHTS if r.kind == "command"}
    assert not command_rights & OWNER_ONLY_COMMANDS
    for leaf in sorted(leaves):
        assert (leaf in command_rights) != (leaf in OWNER_ONLY_COMMANDS), (
            f"command '{leaf}' is not exactly one of a right and owner-only: add the right to "
            "bot/services/admin_rights.py, its default and its docs (or list it as owner-only)"
        )
    for key in sorted(command_rights | OWNER_ONLY_COMMANDS):
        assert key in leaves, f"'{key}' in the rights registry is not a real command"


def test_every_button_right_is_used() -> None:
    used = set(BUTTON_RIGHTS.values())
    all_keys = {r.key for r in RIGHTS}
    assert used <= all_keys, f"unknown rights in BUTTON_RIGHTS: {sorted(used - all_keys)}"
    for right in RIGHTS:
        if right.kind == "button":
            assert right.key in used, f"button right '{right.key}' is used by no view"
