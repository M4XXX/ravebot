"""Outcome of an admin action (admin page, sync decisions): ok flag and the message to show.

``change`` says what the action really changed, for the admin history: the admin page
route records it after the action (see ``bot.web.app.record_change``). It is None when
nothing changed (a refusal, a save without changes), so nothing is recorded. It never
holds secrets or file contents, only names and that something changed.
"""
from collections.abc import Iterable
from dataclasses import dataclass, field

__all__ = ["ActionResult", "Change", "field_change", "settings_change", "state"]


@dataclass(frozen=True)
class Change:
    """One admin history entry: the summary, old and new value, how many things."""

    summary: str
    old: object | None = None
    new: object | None = None
    count: int | None = None


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    message: str
    warnings: tuple[str, ...] = ()
    change: Change | None = field(default=None, compare=False)


def state(on: bool) -> str:
    return "on" if on else "off"


def _value(value: object) -> str:
    if value is None or value == "":
        return "none"
    if isinstance(value, bool):
        return state(value)
    return str(value)


def _changed(items: Iterable[tuple[str, object, object]]) -> list[tuple[str, object, object]]:
    return [(label, old, new) for label, old, new in items if old != new]


def _join(labels: list[str]) -> str:
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]


def field_change(items: Iterable[tuple[str, object, object]], subject: str) -> Change | None:
    """An edit of ``subject``: ``changed genre, note of <subject>``; old and new only when
    one field changed. ``items`` are (label, old, new); None when no value changed."""
    changed = _changed(items)
    if not changed:
        return None
    summary = f"changed {', '.join(c[0] for c in changed)} of {subject}"
    if len(changed) == 1:
        return Change(summary, _value(changed[0][1]), _value(changed[0][2]))
    return Change(summary)


def settings_change(items: Iterable[tuple[str, object, object]]) -> Change | None:
    """A settings save: ``changed the announcement channel`` with its old and new value;
    several settings in one entry, each value named. ``items`` are (label with "the",
    old, new); a bool is shown as on or off. None when no value changed."""
    changed = _changed(items)
    if not changed:
        return None
    summary = "changed " + _join([c[0] for c in changed])
    if len(changed) == 1:
        return Change(summary, _value(changed[0][1]), _value(changed[0][2]))

    def values(index: int) -> str:
        return "; ".join(f"{c[0].removeprefix('the ')}: {_value(c[index])}" for c in changed)

    return Change(summary, values(1), values(2))
