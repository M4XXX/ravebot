"""Built-in poster layout presets and the rules for custom preset names. Pure, no I/O."""

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, replace

from bot.poster.template import Element, LineupPart, LineupStyle, Template, default_template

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


def _logo_column() -> Template:
    """Title top centre, badge top-right, stacked time/name/genre with a logo column,
    big club logo bottom-left, QR bottom-right, a line above the footer."""
    return Template(
        elements=(
            # Header: title and date centred, empty badge image in the top-right corner.
            Element("title", "title", 180, 56, 720, 120, text="{title}", font="audiowide",
                    size=96),
            Element("badge", "image", 912, 40, 136, 136),
            Element("date", "date", 180, 188, 720, 56, text="{date} · {start_time}", size=40,
                    color="#FFD23F"),
            # Lineup.
            Element("lineup", "lineup", 40, 300, 1000, 1200),
            # Bottom block: line, club logo, location between logo and QR, footer.
            Element("rule", "line", 40, 1520, 1000, 24, thickness=3),
            Element("club_logo", "club_logo", 40, 1560, 270, 270),
            Element("subtitle", "subtitle", 330, 1640, 500, 52, text="{location}", size=36),
            Element("qr", "qr", 850, 1630, 190, 190),
            Element("footer", "footer", 40, 1856, 1000, 48, text="Lineup subject to change",
                    size=30, color="#BBBBBB"),
        ),
        lineup=LineupStyle(
            name_font="russo_one",
            max_name_size=60,
            two_column_above=6,
            parts=(
                LineupPart("time", 0, 78, color="#FFD23F", place="above"),
                LineupPart("name", 0, 78),
                LineupPart("genre", 0, 78, color="#BBBBBB", place="below"),
                LineupPart("logo", 80, 20, align="right"),
            ),
        ),
        darken=35,
    )


def _centred_columns() -> Template:
    """Club logo and title on top, a centred heading between two lines, names
    right-aligned against a time column, a notes block, location and QR at the bottom."""
    return Template(
        elements=(
            # Header: club logo centred, title and date below.
            Element("club_logo", "club_logo", 440, 36, 200, 200),
            Element("title", "title", 40, 248, 1000, 104, text="{title}", font="orbitron",
                    size=84),
            Element("date", "date", 40, 358, 1000, 50, text="{date} · {start_time}", size=36),
            # Heading between two lines.
            Element("rule_left", "line", 60, 426, 330, 40, thickness=3, color="#E040FB"),
            Element("heading", "text", 400, 416, 280, 60, text="Lineup", font="orbitron",
                    size=44, color="#E040FB"),
            Element("rule_right", "line", 690, 426, 330, 40, thickness=3, color="#E040FB"),
            # Lineup.
            Element("lineup", "lineup", 40, 500, 1000, 1060),
            # Bottom block: notes, location, QR.
            Element("notes", "text", 60, 1586, 960, 64, text="{notes}", font="russo_one",
                    size=34, color="#DDDDDD"),
            Element("subtitle", "subtitle", 40, 1660, 1000, 40, enabled=False,
                    text="{genre}"),
            Element("footer", "footer", 40, 1754, 790, 60, text="{location}", size=40),
            Element("qr", "qr", 860, 1700, 180, 180),
        ),
        lineup=LineupStyle(
            name_font="orbitron",
            max_name_size=80,
            two_column_above=12,
            parts=(
                LineupPart("name", 0, 50, align="right"),
                LineupPart("time", 54, 26, color="#E040FB"),
                LineupPart("genre", 54, 26, enabled=False),
                LineupPart("logo", 84, 16, align="right"),
            ),
        ),
        darken=30,
    )


def _time_and_genre() -> Template:
    """Wide title, date and timezone, lines between the blocks, a time column in
    alternating colours, names with the genre below, notes and footer at the bottom."""
    return Template(
        elements=(
            # Title block.
            Element("title", "title", 40, 60, 1000, 150, text="{title}", size=110),
            Element("date", "date", 40, 220, 1000, 56, text="{date} · {timezone}", size=40),
            Element("subtitle", "subtitle", 40, 284, 1000, 48, text="{location}", size=34,
                    color="#CCCCCC"),
            Element("rule_top", "line", 40, 350, 1000, 20),
            # Lineup.
            Element("lineup", "lineup", 40, 390, 1000, 1170),
            # Bottom block: line, club logo, notes and footer, QR.
            Element("rule_bottom", "line", 40, 1580, 1000, 20),
            Element("club_logo", "club_logo", 40, 1650, 190, 190),
            Element("notes", "text", 250, 1670, 580, 64, text="{notes}", font="russo_one",
                    size=34),
            Element("footer", "footer", 250, 1756, 580, 52, text="Lineup subject to change",
                    size=30, color="#CCCCCC"),
            Element("qr", "qr", 850, 1650, 190, 190),
        ),
        lineup=LineupStyle(
            max_name_size=64,
            two_column_above=12,
            parts=(
                LineupPart("time", 0, 21),
                LineupPart("name", 24, 58),
                LineupPart("genre", 24, 58, place="below"),
                LineupPart("logo", 84, 16, align="right"),
            ),
            time_colors=("#FF3355", "#33AAFF"),
            time_run=3,
            genre_follows_time=True,
        ),
        darken=30,
    )


_PINK, _CYAN = "#FF2BD6", "#22E6FF"


def _framed_boxes() -> Template:
    """Neon frames with glow around title, tagline, location, date, lineup and footer."""
    return Template(
        elements=(
            # Title in a frame.
            Element("frame_title", "frame", 40, 50, 1000, 160, color=_PINK, radius=24,
                    glow=14),
            Element("title", "title", 64, 74, 952, 112, text="{title}", font="audiowide",
                    size=90, glow=10, glow_color=_PINK),
            # Tagline in a narrow rounded frame.
            Element("frame_tagline", "frame", 290, 230, 500, 76, color=_CYAN, radius=38,
                    glow=12),
            Element("tagline", "text", 320, 240, 440, 56, text="Live DJ sets", size=40,
                    color=_CYAN, glow=8),
            # Location and date side by side.
            Element("frame_subtitle", "frame", 40, 326, 490, 84, color=_CYAN, radius=16,
                    glow=12),
            Element("subtitle", "subtitle", 76, 342, 418, 52, text="{location}",
                    font="russo_one", size=36, glow=8, glow_color=_CYAN),
            Element("frame_date", "frame", 550, 326, 490, 84, color=_CYAN, radius=16, glow=12),
            Element("date", "date", 586, 342, 418, 52, text="{date}", font="russo_one",
                    size=36, glow=8,
                    glow_color=_CYAN),
            # Lineup in a frame.
            Element("frame_lineup", "frame", 40, 430, 1000, 1130, color=_PINK, radius=24,
                    glow=14),
            Element("lineup", "lineup", 70, 460, 940, 1070, glow=4, glow_color=_PINK),
            # Bottom: club logo, footer in a frame, QR.
            Element("club_logo", "club_logo", 40, 1600, 210, 210),
            Element("frame_footer", "frame", 270, 1650, 540, 110, color=_PINK, radius=24,
                    glow=14),
            Element("footer", "footer", 290, 1670, 500, 70, text="Doors {start_time}", size=40,
                    glow=8, glow_color=_PINK),
            Element("qr", "qr", 830, 1600, 210, 210),
        ),
        lineup=LineupStyle(
            name_font="audiowide",
            max_name_size=64,
            two_column_above=12,
            parts=(
                LineupPart("time", 0, 21, color=_CYAN),
                LineupPart("name", 24, 58),
                LineupPart("genre", 24, 58, color="#FF8AE8", place="below"),
                LineupPart("logo", 84, 16, align="right"),
            ),
        ),
        darken=45,
    )


BUILTIN_PRESETS: tuple[BuiltinPreset, ...] = (
    BuiltinPreset("logo-column", "Logo column", _logo_column()),
    BuiltinPreset("centred-columns", "Centred columns", _centred_columns()),
    BuiltinPreset("time-and-genre", "Time and genre", _time_and_genre()),
    BuiltinPreset("framed-boxes", "Framed boxes", _framed_boxes()),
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
