"""Poster template: elements, default layout, JSON and validation.

Boxes are pixels on the canvas (canvas_size). The lineup element is styled by LineupStyle, so its
text and size are unused; club_logo, qr and image ignore text, font, color and size.
"""
import json
import re
from collections import Counter
from dataclasses import MISSING, asdict, dataclass, fields
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

DEFAULT_RATIO = "9:16"
# Upright poster formats (width:height) and their height; the width is always the same.
RATIOS = {"9:16": 1920, "2:3": 1620, "5:7": 1512, "3:4": 1440, "4:5": 1350}
# The default format, also the size of stored backgrounds. No other format is taller.
CANVAS = (1080, RATIOS[DEFAULT_RATIO])

SINGLE_TYPES = ("title", "date", "subtitle", "lineup", "club_logo", "qr", "footer")
TEXT_TYPE = "text"
SHAPE_TYPES = ("line", "frame")
IMAGE_TYPE = "image"
MAX_IMAGES = 10
TITLE_SOURCES = ("text", "image")
MAX_ASSET_ID = 2**31 - 1
MAX_SHAPES = 10
PART_KINDS = ("time", "name", "genre", "logo")
PART_ALIGNS = ("left", "center", "right")
PART_PLACES = ("column", "above", "below")
STACKABLE_KINDS = ("time", "genre")
MAX_TIME_COLORS = 4
MAX_TIME_RUN = 12
MAX_THICKNESS = 40
MAX_RADIUS = 200
MIN_GLOW, MAX_GLOW = 2, 40
MAX_SHADOW_OFFSET = 20
MAX_SHADOW_BLUR = 20
MAX_PERCENT = 100
MAX_ANGLE = 360
LOGO_SIDES = ("left", "right")
TIME_FORMATS = ("24h", "12h")
DATE_FORMATS = ("weekday_dmy", "dmy", "iso")
MAX_TEXT_BOXES = 10
MAX_TEXT_LENGTH = 200
MIN_SIZE, MAX_SIZE = 8, 300
MIN_BOX = 20
MAX_DARKEN = 90
MAX_TWO_COLUMN_ABOVE = 100
MIN_LOGO_SCALE, MAX_LOGO_SCALE = 50, 200
MIN_LOGO_WIDTH, MAX_LOGO_WIDTH = 10, 60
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
    thickness: int = 4
    radius: int = 0
    glow: int = 0  # 0 = off
    glow_color: str = ""  # "" = the element colour
    shadow: bool = False
    shadow_x: int = 4
    shadow_y: int = 4
    shadow_blur: int = 4
    shadow_color: str = "#000000"
    shadow_opacity: int = 60
    gradient: bool = False
    gradient_color: str = "#FFFFFF"
    gradient_angle: int = 90
    asset: int = 0  # 0 = no image
    source: str = "text"  # title only: "text" or "image"


@dataclass(frozen=True)
class LineupPart:
    kind: str  # one of PART_KINDS
    x: int  # percent of the row width
    w: int  # percent of the row width
    enabled: bool = True
    align: str = "left"
    color: str = ""  # "" = the lineup colour
    place: str = "column"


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
    parts: tuple[LineupPart, ...] = ()  # empty = the layout of the four keys above
    time_colors: tuple[str, ...] = ()
    time_run: int = 1
    genre_follows_time: bool = False
    logo_scale: int = 100  # percent of the normal DJ logo size
    wide_logos: bool = False  # balanced logos: same area, one centre line, no margins
    logo_max_width: int = 35  # percent of the row width, with wide_logos


@dataclass(frozen=True)
class Template:
    elements: tuple[Element, ...]
    lineup: LineupStyle = LineupStyle()
    darken: int = 20
    outline: bool = True
    date_format: str = "weekday_dmy"
    time_format: str = "24h"
    ratio: str = DEFAULT_RATIO  # one of RATIOS


def canvas_size(t: Template) -> tuple[int, int]:
    """Width and height of the template's poster in pixels."""
    return CANVAS[0], RATIOS[t.ratio]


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
    _drop_defaults(data, Template)
    return json.dumps(data, ensure_ascii=False)


_OPTIONAL_KEYS = {
    Element: (
        "frost", "frost_blur", "frost_tone", "thickness", "radius", "glow", "glow_color",
        "shadow", "shadow_x", "shadow_y", "shadow_blur", "shadow_color", "shadow_opacity",
        "gradient", "gradient_color", "gradient_angle", "asset", "source",
    ),
    LineupStyle: (
        "detail_above", "parts", "time_colors", "time_run", "genre_follows_time",
        "logo_scale", "wide_logos", "logo_max_width",
    ),
    Template: ("ratio",),
}


def _drop_defaults(stored: dict[str, Any], cls: type) -> None:
    defaults = {f.name: f.default for f in fields(cls)}
    for key in _OPTIONAL_KEYS[cls]:
        # asdict turns the tuples into lists, which never equal the () default.
        if stored[key] == defaults[key] or (defaults[key] == () and not stored[key]):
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
            data["lineup"] = _build_lineup(data["lineup"])
    template = _build(Template, data, "template")
    _validate(template)
    return template


def _build_lineup(raw: Any) -> LineupStyle:
    if not isinstance(raw, dict):
        raise TemplateError("lineup must be an object.")
    data = dict(raw)
    if "parts" in data:
        if not isinstance(data["parts"], list):
            raise TemplateError("parts must be a list.")
        data["parts"] = tuple(_build(LineupPart, p, "part") for p in data["parts"])
    if "time_colors" in data:
        colors = data["time_colors"]
        if not isinstance(colors, list) or any(type(c) is not str for c in colors):
            raise TemplateError("time_colors must be a list of texts.")
        data["time_colors"] = tuple(colors)
    return _build(LineupStyle, data, "lineup")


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
    _require(t.ratio in RATIOS, "Unknown poster format.")
    _validate_lineup(t.lineup)
    for element in t.elements:
        _validate_element(element, canvas_size(t))
    _require(len({e.id for e in t.elements}) == len(t.elements), "Element ids must be unique.")
    counts = Counter(e.type for e in t.elements)
    _require(
        counts[TEXT_TYPE] <= MAX_TEXT_BOXES, f"At most {MAX_TEXT_BOXES} text boxes are allowed."
    )
    _require(
        counts[IMAGE_TYPE] <= MAX_IMAGES, f"At most {MAX_IMAGES} image elements are allowed."
    )
    for shape in SHAPE_TYPES:
        _require(counts[shape] <= MAX_SHAPES, f"At most {MAX_SHAPES} {shape} elements are allowed.")
    for element_type in SINGLE_TYPES:
        _require(counts[element_type] == 1, f"Exactly one {element_type} element is required.")


def _validate_element(e: Element, canvas: tuple[int, int]) -> None:
    width, height = canvas
    _require(
        e.type in (TEXT_TYPE, IMAGE_TYPE) or e.type in SINGLE_TYPES or e.type in SHAPE_TYPES,
        f"Unknown element type: {e.type}",
    )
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
    _validate_effects(e)
    _validate_image(e)


def _validate_image(e: Element) -> None:
    _require(0 <= e.asset <= MAX_ASSET_ID, f"{e.id}: asset must be 0 to {MAX_ASSET_ID}.")
    _require(e.source in TITLE_SOURCES, f"{e.id}: source must be text or image.")
    _require(
        e.source == "text" or e.type == "title", f"{e.id}: only the title can use an image source."
    )
    _require(
        e.asset == 0 or e.type in ("title", IMAGE_TYPE),
        f"{e.id}: only the title and image elements can use an asset.",
    )


def asset_users(t: Template, asset_id: int) -> tuple[str, ...]:
    """Ids of the elements that name this asset."""
    return tuple(e.id for e in t.elements if e.asset == asset_id)


def _validate_effects(e: Element) -> None:
    _require(1 <= e.thickness <= MAX_THICKNESS, f"{e.id}: thickness must be 1 to {MAX_THICKNESS}.")
    _require(0 <= e.radius <= MAX_RADIUS, f"{e.id}: radius must be 0 to {MAX_RADIUS}.")
    _require(
        e.glow == 0 or MIN_GLOW <= e.glow <= MAX_GLOW,
        f"{e.id}: glow must be 0 or {MIN_GLOW} to {MAX_GLOW}.",
    )
    _require(e.glow_color == "" or _is_color(e.glow_color), f"{e.id}: glow colour must be #RRGGBB.")
    _require(
        -MAX_SHADOW_OFFSET <= e.shadow_x <= MAX_SHADOW_OFFSET
        and -MAX_SHADOW_OFFSET <= e.shadow_y <= MAX_SHADOW_OFFSET,
        f"{e.id}: shadow offset must be -{MAX_SHADOW_OFFSET} to {MAX_SHADOW_OFFSET}.",
    )
    _require(
        0 <= e.shadow_blur <= MAX_SHADOW_BLUR,
        f"{e.id}: shadow blur must be 0 to {MAX_SHADOW_BLUR}.",
    )
    _require(_is_color(e.shadow_color), f"{e.id}: shadow colour must be #RRGGBB.")
    _require(
        0 <= e.shadow_opacity <= MAX_PERCENT,
        f"{e.id}: shadow opacity must be 0 to {MAX_PERCENT}.",
    )
    _require(_is_color(e.gradient_color), f"{e.id}: gradient colour must be #RRGGBB.")
    _require(
        0 <= e.gradient_angle <= MAX_ANGLE, f"{e.id}: gradient angle must be 0 to {MAX_ANGLE}."
    )
    if e.type == "frame":
        _require(
            2 * e.thickness <= min(e.w, e.h), f"{e.id}: the frame is too thick for its box."
        )


def _is_color(value: str) -> bool:
    return _COLOR.fullmatch(value) is not None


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
    _require(
        MIN_LOGO_SCALE <= style.logo_scale <= MAX_LOGO_SCALE,
        f"Logo size must be {MIN_LOGO_SCALE} to {MAX_LOGO_SCALE} percent.",
    )
    _require(
        MIN_LOGO_WIDTH <= style.logo_max_width <= MAX_LOGO_WIDTH,
        f"Largest logo width must be {MIN_LOGO_WIDTH} to {MAX_LOGO_WIDTH} percent.",
    )
    _require(1 <= style.time_run <= MAX_TIME_RUN, f"Time run must be 1 to {MAX_TIME_RUN}.")
    _require(
        len(style.time_colors) <= MAX_TIME_COLORS,
        f"At most {MAX_TIME_COLORS} time colours are allowed.",
    )
    _require(all(_is_color(c) for c in style.time_colors), "Time colours must be #RRGGBB.")
    if style.parts:
        _validate_parts(style.parts)


def _validate_parts(parts: tuple[LineupPart, ...]) -> None:
    kinds = [p.kind for p in parts]
    _require(
        len(parts) == len(PART_KINDS) and set(kinds) == set(PART_KINDS),
        "Lineup parts need exactly one part of each kind.",
    )
    for part in parts:
        _require(
            0 <= part.x <= MAX_PERCENT and 1 <= part.w <= MAX_PERCENT,
            f"{part.kind}: position must be 0 to {MAX_PERCENT} and width 1 to {MAX_PERCENT}.",
        )
        _require(part.x + part.w <= MAX_PERCENT, f"{part.kind}: the part is outside the row.")
        _require(part.align in PART_ALIGNS, f"{part.kind}: align must be left, center or right.")
        _require(part.place in PART_PLACES, f"{part.kind}: place must be column, above or below.")
        _require(
            part.place == "column" or part.kind in STACKABLE_KINDS,
            f"{part.kind}: only time and genre can be above or below the name.",
        )
        _require(part.color == "" or _is_color(part.color), f"{part.kind}: colour must be #RRGGBB.")
