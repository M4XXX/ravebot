"""Coverage guard for the admin history (spec behaviours 8 and 9).

Every admin right, owner-only command and state-changing admin page route is a key of the
registry (``bot/services/history_actions.py``). A key that is not exempt must be recorded by
the code; an exempt key must not be, and every exempt key needs a reason.

Discord keys: an AST scan of ``bot/`` finds the keys passed to ``record_for_user`` (third
argument) and to ``record_history`` (second argument). Supported shapes: a string literal; the
f-string patterns listed in ``DYNAMIC_KEYS``; ``record[0]`` where ``record`` is a parameter
whose callers pass a ``(key, text)`` tuple literal. Any other shape fails the scan, so a key
passed in a way the scan cannot read never passes silently.

Admin page keys are not scanned: the route handlers record through ``record_change`` with the
key taken from the route. ``tests/web/test_history_recording.py`` proves per route that each
recorded web key writes one entry (``test_every_recorded_web_key_has_a_case`` keeps that case
list complete); here the registry is compared with the router.
"""
from __future__ import annotations

import ast
import pathlib

import bot
from bot.services.admin_rights import OWNER_ONLY_COMMANDS, RIGHTS
from bot.services.history_actions import ACTIONS

ROOT = pathlib.Path(bot.__file__).parent

# The functions that forward a key they were given; their own calls are not recording sites.
WRAPPERS = {"record_for_user", "record_history"}
# f-string keys: (source path under bot/, unparsed argument) -> the keys it can produce.
DYNAMIC_KEYS: dict[tuple[str, str], frozenset[str]] = {
    ("cogs/announcements_cog.py", "f'announcements {kind}'"): frozenset(
        {"announcements general", "announcements start"}
    ),
}


class UnsupportedShape(Exception):
    """A recording call whose key the scan cannot read."""


def _key_argument(call: ast.Call) -> ast.expr | None:
    name = call.func.id if isinstance(call.func, ast.Name) else getattr(call.func, "attr", None)
    index = {"record_for_user": 2, "record_history": 1}.get(name or "")
    if index is None:
        return None
    for kw in call.keywords:
        if kw.arg == "action":
            return kw.value
    if len(call.args) > index:
        return call.args[index]
    raise UnsupportedShape(f"{name} call without a readable key at line {call.lineno}")


def _tuple_keys_passed_to(tree: ast.AST, function: str) -> set[str]:
    keys: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == function:
            for arg in [*node.args, *(k.value for k in node.keywords)]:
                if (
                    isinstance(arg, ast.Tuple)
                    and arg.elts
                    and isinstance(arg.elts[0], ast.Constant)
                    and isinstance(arg.elts[0].value, str)
                ):
                    keys.add(arg.elts[0].value)
    return keys


def recorded_keys(sources: dict[str, str]) -> set[str]:
    """The registry keys recorded by the given sources (path under bot/ -> text)."""
    found: set[str] = set()
    for path, text in sources.items():
        tree = ast.parse(text)
        parents: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node

        def enclosing(node: ast.AST) -> ast.AST | None:
            while node in parents:
                node = parents[node]
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    return node
            return None

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            arg = _key_argument(node)
            if arg is None:
                continue
            function = enclosing(node)
            if getattr(function, "name", None) in WRAPPERS:
                continue
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.add(arg.value)
            elif (shown := (path, ast.unparse(arg))) in DYNAMIC_KEYS:
                found |= DYNAMIC_KEYS[shown]
            elif (
                isinstance(arg, ast.Subscript)
                and isinstance(arg.value, ast.Name)
                and isinstance(arg.slice, ast.Constant)
                and arg.slice.value == 0
                and function is not None
                and (passed := _tuple_keys_passed_to(tree, function.name))
            ):
                found |= passed
            else:
                raise UnsupportedShape(
                    f"{path}:{node.lineno}: cannot read the key {ast.unparse(arg)}"
                )
    return found


def _bot_sources() -> dict[str, str]:
    return {
        p.relative_to(ROOT).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(ROOT.rglob("*.py"))
    }


def _discord_keys() -> set[str]:
    return {r.key for r in RIGHTS} | set(OWNER_ONLY_COMMANDS)


def _non_web() -> set[str]:
    return {k for k in ACTIONS if not k.startswith("web:")}


# --- the registry matches the rights and the router ----------------------------------


def test_every_right_and_owner_command_is_an_action() -> None:
    assert _discord_keys() <= set(ACTIONS)


def test_every_non_web_action_is_a_right_or_owner_only_command() -> None:
    assert _non_web() == _discord_keys()


def test_web_keys_match_the_router() -> None:
    """Every non-GET admin page route has a registry key, and no key is stale."""
    from bot.web.app import create_app

    app = create_app(object(), "x")
    routes = {
        f"web:{r.method} {r.resource.canonical}"
        for r in app.router.routes()
        if r.method not in ("GET", "HEAD") and r.resource is not None
    }
    assert routes == {k for k in ACTIONS if k.startswith("web:")}


# --- recording ------------------------------------------------------------------------


def test_every_exempt_entry_has_a_reason() -> None:
    for key, action in ACTIONS.items():
        assert action.exempt is None or action.exempt.strip(), key


def test_every_non_exempt_discord_action_is_recorded() -> None:
    recorded = recorded_keys(_bot_sources())
    missing = {k for k in _non_web() if ACTIONS[k].exempt is None} - recorded
    assert not missing, f"registered but never recorded: {sorted(missing)}"


def test_no_exempt_action_is_recorded() -> None:
    """Keeps the exempt list free of stale entries."""
    recorded = recorded_keys(_bot_sources())
    stale = {k for k, a in ACTIONS.items() if a.exempt is not None} & recorded
    assert not stale, f"exempt but recorded: {sorted(stale)}"


def test_every_recorded_key_is_registered() -> None:
    unknown = recorded_keys(_bot_sources()) - set(ACTIONS)
    assert not unknown, f"recorded but not in the registry: {sorted(unknown)}"


# --- the scanner itself ---------------------------------------------------------------


def test_scanner_reads_literal_dynamic_and_tuple_keys() -> None:
    src = (
        "async def a(ctx, inter):\n"
        "    await record_for_user(ctx, inter.author, 'dj add', 'x')\n"
        "    await ctx.record_history(actor, 'dj edit', 'x')\n"
        "async def _call(ctx, record=None):\n"
        "    await record_for_user(ctx, u, record[0], 'x')\n"
        "async def b(ctx):\n"
        "    await _call(ctx, ('button:poster-review', 'accepted'))\n"
    )
    assert recorded_keys({"x.py": src}) == {"dj add", "dj edit", "button:poster-review"}


def test_scanner_ignores_the_forwarding_wrappers() -> None:
    src = (
        "async def record_for_user(ctx, user, action, summary):\n"
        "    await ctx.record_history(actor, action, summary)\n"
    )
    assert recorded_keys({"x.py": src}) == set()


def test_scanner_fails_on_an_unknown_shape() -> None:
    import pytest

    src = "async def a(ctx):\n    await record_for_user(ctx, u, name_of(x), 's')\n"
    with pytest.raises(UnsupportedShape):
        recorded_keys({"x.py": src})


def test_a_missing_record_call_is_detected() -> None:
    """A registered action whose code never records it is reported as missing."""
    src = "async def a(ctx):\n    await record_for_user(ctx, u, 'dj add', 's')\n"
    recorded = recorded_keys({"x.py": src})
    assert {"dj add", "dj edit"} - recorded == {"dj edit"}
