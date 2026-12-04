"""Built-in poster layout presets and the rules for custom preset names. Pure, no I/O."""

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, replace

from bot.poster.template import Template, default_template

MAX_PRESET_NAME = 40
MAX_PRESETS = 20

PRESET_NAME_LENGTH = "The preset name must be 1 to 40 characters."
PRESET_NAME_CONTROL = "The preset name must not contain control characters."
PRESET_NAME_BUILTIN = "This name belongs to a built-in preset. Choose another name."
PRESET_NAME_TAKEN = "A preset with this name already exists."
PRESET_LIMIT = "There are already 20 presets. Delete one first."
PRESET_UNKNOWN = "This preset no longer exists."

_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})


@dataclass(frozen=True)
class BuiltinPreset:
    key: str
    name: str
    template: Template


# Task 2 adds the four traced presets in front of the standard one.
BUILTIN_PRESETS: tuple[BuiltinPreset, ...] = (
    BuiltinPreset("standard", "Standard", default_template()),
)
BUILTIN_NAMES: tuple[str, ...] = tuple(p.name for p in BUILTIN_PRESETS)


def builtin_preset(key: str) -> BuiltinPreset | None:
    return next((p for p in BUILTIN_PRESETS if p.key == key), None)


def preset_name_error(name: str, taken: Iterable[str]) -> str | None:
    """The refusal text for a custom preset name, or None when it is usable."""
    name = name.strip()
    if not 1 <= len(name) <= MAX_PRESET_NAME:
        return PRESET_NAME_LENGTH
    if any(unicodedata.category(c) in _FORBIDDEN_CATEGORIES for c in name):
        return PRESET_NAME_CONTROL
    folded = name.casefold()
    if folded in {n.casefold() for n in BUILTIN_NAMES}:
        return PRESET_NAME_BUILTIN
    if folded in {n.casefold() for n in taken}:
        return PRESET_NAME_TAKEN
    return None


def without_images(t: Template) -> Template:
    """The template with every image reference removed (presets never carry images)."""
    return replace(t, elements=tuple(replace(e, asset=0) for e in t.elements))
