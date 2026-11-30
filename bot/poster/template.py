"""Poster template: elements, default layout, JSON and validation.

Boxes are pixels on CANVAS. The lineup element is styled by LineupStyle, so its
text and size are unused; club_logo and qr ignore text, font, color and size.
"""
import json
import re
from collections import Counter
from dataclasses import MISSING, asdict, dataclass, fields
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

CANVAS = (1080, 1920)

SINGLE_TYPES = ("title", "date", "subtitle", "lineup", "club_logo", "qr", "footer")
TEXT_TYPE = "text"
LOGO_SIDES = ("left", "right")
TIME_FORMATS = ("24h", "12h")
DATE_FORMATS = ("weekday_dmy", "dmy", "iso")
MAX_TEXT_BOXES = 10
MAX_TEXT_LENGTH = 200
MIN_SIZE, MAX_SIZE = 8, 300
MIN_BOX = 20
MAX_DARKEN = 90
MAX_TWO_COLUMN_ABOVE = 100
MAX_FROST_BLUR = 40
MIN_FROST_TONE, MAX_FROST_TONE = -100, 100

_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")


class TemplateError(ValueError):
    """A template that cannot be read or breaks a rule."""


@dataclass(frozen=True)
class Element:
    id: str
    type: str  # one of SINGLE_TYPES or TEXT_TYPE
    x: int
    y: int
    w: int
    h: int
    enabled: bool = True
    text: str = ""
    font: str = "michroma"
    color: str = "#FFFFFF"
    size: int = 43
    frost: bool = False
    frost_blur: int = 16
    frost_tone: int = 30


@dataclass(frozen=True)
class LineupStyle:
    name_font: str = "michroma"
    detail_font: str = "michroma"
    max_name_size: int = 100
    show_genre: bool = True
    show_logos: bool = True
    logo_side: str = "right"
    two_column_above: int = 8
    detail_above: bool = False


@dataclass(frozen=True)
class Template:
    elements: tuple[Element, ...]
    lineup: LineupStyle = LineupStyle()
    darken: int = 20
    outline: bool = True
    date_format: str = "weekday_dmy"
    time_format: str = "24h"


def default_template() -> Template:
    return Template(
        elements=(
            Element("title", "title", 32, 116, 1016, 90, text="{title}", size=75),
            Element("date", "date", 32, 234, 1016, 52, text="{date} · {timezone}"),
            Element("subtitle", "subtitle", 32, 314, 1016, 52, text="{location}"),
            Element("lineup", "lineup", 32, 422, 1016, 1018),
            Element("club_logo", "club_logo", 32, 1628, 194, 194),
            Element("qr", "qr", 854, 1628, 194, 194),
            Element(
                "footer", "footer", 32, 1854, 1016, 50,
                text="Please use an optimized Avatar", size=36,
            ),
        )
    )


def to_json(t: Template) -> str:
    """Serialize; keys added later are left out at their default so old digests hold."""
    data = asdict(t)
    for element in data["elements"]:
        _drop_defaults(element, Element)
    _drop_defaults(data["lineup"], LineupStyle)
    return json.dumps(data, ensure_ascii=False)


_OPTIONAL_KEYS = {
    Element: ("frost", "frost_blur", "frost_tone"),
    LineupStyle: ("detail_above",),
}


def _drop_defaults(stored: dict[str, Any], cls: type) -> None:
    defaults = {f.name: f.default for f in fields(cls)}
    for key in _OPTIONAL_KEYS[cls]:
        if stored[key] == defaults[key]:
            del stored[key]


def from_json(raw: str) -> Template:
    """Parse and validate a template. Missing optional keys take their default."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise TemplateError("The template is not valid JSON.") from error
    if isinstance(data, dict):
        if "elements" in data:
            if not isinstance(data["elements"], list):
                raise TemplateError("elements must be a list.")
            data["elements"] = tuple(_build(Element, e, "element") for e in data["elements"])
        if "lineup" in data:
            data["lineup"] = _build(LineupStyle, data["lineup"], "lineup")
    template = _build(Template, data, "template")
    _validate(template)
    return template


def _build[T: DataclassInstance](cls: type[T], data: Any, where: str) -> T:
    """Create a dataclass from a JSON object with exact keys and scalar types.

    Strings must be storable: valid UTF-8 without NUL.
    """
    if not isinstance(data, dict):
        raise TemplateError(f"{where} must be an object.")
    known = {f.name: f for f in fields(cls)}
    unknown = sorted(data.keys() - known.keys())
    if unknown:
        # ascii(): a key may hold characters that cannot be encoded or shown.
        names = ", ".join(map(ascii, unknown))
        raise TemplateError(f"Unknown key in {where}: {names}")
    for name, field in known.items():
        if name not in data:
            if field.default is MISSING:
                raise TemplateError(f"Missing key in {where}: {name}")
        # type() instead of isinstance(): bool must not pass as int.
        elif field.type in (int, str, bool) and type(data[name]) is not field.type:
            raise TemplateError(f"Wrong type for {name} in {where}.")
        elif isinstance(data[name], str) and not _storable(data[name]):
            raise TemplateError(f"Invalid character in {name} in {where}.")
    return cls(**data)


def _storable(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return "\x00" not in value


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise TemplateError(message)


def _validate(t: Template) -> None:
    _require(0 <= t.darken <= MAX_DARKEN, f"darken must be 0 to {MAX_DARKEN}.")
    _require(t.date_format in DATE_FORMATS, "Unknown date format.")
    _require(t.time_format in TIME_FORMATS, "Unknown time format.")
    _validate_lineup(t.lineup)
    for element in t.elements:
        _validate_element(element)
    _require(len({e.id for e in t.elements}) == len(t.elements), "Element ids must be unique.")
    counts = Counter(e.type for e in t.elements)
    _require(
        counts[TEXT_TYPE] <= MAX_TEXT_BOXES, f"At most {MAX_TEXT_BOXES} text boxes are allowed."
    )
    for element_type in SINGLE_TYPES:
        _require(counts[element_type] == 1, f"Exactly one {element_type} element is required.")


def _validate_element(e: Element) -> None:
    width, height = CANVAS
    _require(e.type == TEXT_TYPE or e.type in SINGLE_TYPES, f"Unknown element type: {e.type}")
    _require(e.w >= MIN_BOX and e.h >= MIN_BOX, f"{e.id}: the box is smaller than {MIN_BOX} px.")
    _require(
        e.x >= 0 and e.y >= 0 and e.x + e.w <= width and e.y + e.h <= height,
        f"{e.id}: the box is outside the poster.",
    )
    _require(MIN_SIZE <= e.size <= MAX_SIZE, f"{e.id}: size must be {MIN_SIZE} to {MAX_SIZE}.")
    _require(_COLOR.fullmatch(e.color) is not None, f"{e.id}: colour must be #RRGGBB.")
    _require(0 <= e.frost_blur <= MAX_FROST_BLUR, f"{e.id}: blur must be 0 to {MAX_FROST_BLUR}.")
    _require(
        MIN_FROST_TONE <= e.frost_tone <= MAX_FROST_TONE,
        f"{e.id}: tone must be {MIN_FROST_TONE} to {MAX_FROST_TONE}.",
    )
    _require(
        len(e.text) <= MAX_TEXT_LENGTH,
        f"{e.id}: text is longer than {MAX_TEXT_LENGTH} characters.",
    )


def _validate_lineup(style: LineupStyle) -> None:
    _require(
        MIN_SIZE <= style.max_name_size <= MAX_SIZE,
        f"Largest name size must be {MIN_SIZE} to {MAX_SIZE}.",
    )
    _require(style.logo_side in LOGO_SIDES, "Logo side must be left or right.")
    _require(
        1 <= style.two_column_above <= MAX_TWO_COLUMN_ABOVE,
        f"The two column threshold must be 1 to {MAX_TWO_COLUMN_ABOVE}.",
    )
