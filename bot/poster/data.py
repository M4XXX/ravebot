"""Poster content: event data filled into the template, sample data, content digest."""
import datetime
import functools
import hashlib
import io
import json
import re
import unicodedata
import zoneinfo
from collections.abc import Mapping
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont

from bot.notion.models import EventInfo, SlotInfo
from bot.poster.fonts import DEFAULT_FONT, FONT_DIR, FontLibrary
from bot.poster.template import Template, to_json
from bot.timezone import get_timezone
from bot.ui import texts

_PLACEHOLDER = re.compile(r"\{(\w+)\}")
SEPARATOR = "·"
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
ASSET_KEYS = ("club_logo", "qr")
IMAGE_KEY_PREFIX = "image:"
_NO_TEXT_TYPES = ("lineup", "club_logo", "qr", "image")


def image_key(asset_id: int) -> str:
    """The key of an uploaded image in the render assets."""
    return f"{IMAGE_KEY_PREFIX}{asset_id}"



@dataclass(frozen=True)
class SlotData:
    time: str
    name: str
    genre: str
    logo: bytes | None


@dataclass(frozen=True)
class PosterData:
    texts: dict[str, str]  # element id -> filled text
    slots: tuple[SlotData, ...]


def one_line(value: str | None) -> str:
    """Single line without control characters: runs of whitespace become one space."""
    if not value:
        return ""
    kept = "".join(" " if unicodedata.category(c) == "Cc" else c for c in value)
    return " ".join(kept.split())


def fill_placeholders(text: str, values: Mapping[str, str]) -> str:
    """Replace known {placeholders}; unknown ones stay. Empty values drop their separator."""
    filled = _PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)
    parts = [part.strip() for part in filled.split(SEPARATOR)]
    if len(parts) > 1 and not all(parts):
        return f" {SEPARATOR} ".join(part for part in parts if part)
    return filled.strip()


def format_time(moment: datetime.datetime | datetime.time, time_format: str) -> str:
    """`21:00` (24h) or `9pm` / `9:30pm` (12h)."""
    if time_format != "12h":
        return f"{moment.hour:02d}:{moment.minute:02d}"
    hour = moment.hour % 12 or 12
    suffix = "pm" if moment.hour >= 12 else "am"
    return f"{hour}{suffix}" if moment.minute == 0 else f"{hour}:{moment.minute:02d}{suffix}"


def format_date(day: datetime.date, date_format: str) -> str:
    if date_format == "iso":
        return day.isoformat()
    dmy = day.strftime("%d.%m.%Y")
    if date_format == "dmy":
        return dmy
    return f"{_WEEKDAYS[day.weekday()]} {dmy}"


def _zone(name: str) -> datetime.tzinfo:
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return get_timezone()


def _filled_texts(template: Template, values: Mapping[str, str]) -> dict[str, str]:
    return {
        e.id: fill_placeholders(e.text, values)
        for e in template.elements
        if e.type not in _NO_TEXT_TYPES
    }


def build_poster_data(
    event: EventInfo,
    names: Mapping[int, str],
    logos: Mapping[int, bytes],
    template: Template,
    zone: str,
) -> PosterData:
    """Poster content of an event. names and logos are keyed by Discord id."""
    tz = _zone(zone)
    starts = [event.slot_start(i).astimezone(tz) for i in range(event.slot_count)]
    first = starts[0] if starts else datetime.datetime.combine(event.date, event.start, tz)
    genre = one_line(event.genre)
    by_number = event.resolved_slots()
    slots = tuple(
        SlotData(
            time=format_time(start, template.time_format),
            name=_slot_name(by_number.get(n + 1), names),
            genre=genre,
            logo=_slot_logo(by_number.get(n + 1), logos),
        )
        for n, start in enumerate(starts)
    )
    values = {
        "title": one_line(texts.event_name(event)),
        "date": format_date(event.date, template.date_format),
        "start_time": format_time(first, template.time_format),
        "location": one_line(event.location),
        "genre": genre,
        "notes": one_line(event.notes),
        "timezone": first.tzname() or zone,
        "dj_count": str(event.slot_count),
    }
    return PosterData(texts=_filled_texts(template, values), slots=slots)


def _slot_name(slot: SlotInfo | None, names: Mapping[int, str]) -> str:
    if slot is None or slot.dj_page_id is None:
        return ""
    if slot.discord_id is not None and names.get(slot.discord_id):
        return one_line(names[slot.discord_id])
    return one_line(slot.dj_name)


def _slot_logo(slot: SlotInfo | None, logos: Mapping[int, bytes]) -> bytes | None:
    if slot is None or slot.dj_page_id is None or slot.discord_id is None:
        return None
    return logos.get(slot.discord_id) or None


_SAMPLE_NAMES = (
    "Nova Pulse", "Kira Lumen", "DJ Static", "Midnight Echo", "Vex", "Aurora Byte",
    "Neon Fox", "Solaris", "Bass Ghost", "Luna Drift", "Orbit 7", "Cyra",
)


SAMPLE_TITLE = "Sample Night"
SAMPLE_DATE = datetime.date(2026, 11, 14)
SAMPLE_START = datetime.time(20, 0)
SAMPLE_SLOT_MINUTES = 60


def dj_preview_lineup() -> dict[str, str]:
    """What the Add a DJ page's Discord mock shows: the same sample event as the poster
    preview (three slots, sample DJs 1 and 3, the new DJ between them)."""
    times = [
        format_time(
            datetime.datetime.combine(SAMPLE_DATE, SAMPLE_START)
            + datetime.timedelta(minutes=SAMPLE_SLOT_MINUTES * n),
            "24h",
        )
        for n in range(3)
    ]
    return {
        "title": SAMPLE_TITLE,
        "date": format_date(SAMPLE_DATE, "weekday_dmy"),
        "times": "|".join(times),
        "names": "|".join((_sample_name(1), _sample_name(3))),
    }


def sample_data(
    count: int, template: Template, *, guest: tuple[int, str, bytes | None] | None = None
) -> PosterData:
    """Poster content with count sample DJs (1 to 100) for previews.

    `guest` = (slot number, name, logo) puts that DJ into one slot instead of the sample
    DJ; without a logo the slot shows none.
    """
    count = max(1, min(count, 100))
    slots = tuple(
        SlotInfo(
            f"sample-{n}", n, f"sample-dj-{n}",
            guest[1] if guest and guest[0] == n else _sample_name(n), n,
        )
        for n in range(1, count + 1)
    )
    event = EventInfo(
        page_id="sample",
        event_id=f"{SAMPLE_DATE} {SAMPLE_TITLE}",
        date=SAMPLE_DATE,
        status=None,
        genre="Techno",
        notes="",
        slot_count=count,
        start=SAMPLE_START,
        slot_minutes=SAMPLE_SLOT_MINUTES,
        slots=slots,
        location="Sample Club",
    )
    zone = get_timezone().key
    logos = {n: sample_logo(n) for n in range(1, count + 1)}
    if guest:
        logos.pop(guest[0], None)
        if guest[2]:
            logos[guest[0]] = guest[2]
    return build_poster_data(event, {}, logos, template, zone)


def sample_data_with_dj(template: Template, name: str, logo: bytes | None) -> PosterData:
    """Three sample slots with the new DJ in slot 2 between sample DJs 1 and 3."""
    return sample_data(3, template, guest=(2, name, logo))


_SAMPLE_COLORS = (
    (230, 57, 70), (244, 140, 6), (233, 196, 0), (42, 157, 143),
    (29, 120, 220), (106, 76, 220), (214, 51, 160), (22, 163, 74),
)
_LOGO_SIZE = 256


def _logo_font() -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.truetype(str(FONT_DIR / f"{DEFAULT_FONT}.ttf"), 96)
    except OSError:
        return ImageFont.load_default()


@functools.lru_cache(maxsize=128)
def sample_logo(n: int) -> bytes:
    """PNG of a coloured circle with the sample DJ's initials."""
    color = _SAMPLE_COLORS[(n - 1) % len(_SAMPLE_COLORS)]
    initials = "".join(w[0] for w in _sample_name(n).split()[:2]).upper()
    image = Image.new("RGBA", (_LOGO_SIZE, _LOGO_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((0, 0, _LOGO_SIZE - 1, _LOGO_SIZE - 1), fill=(*color, 255))
    draw.text(
        (_LOGO_SIZE / 2, _LOGO_SIZE / 2), initials, fill=(255, 255, 255, 255),
        font=_logo_font(), anchor="mm",
    )
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _sample_name(n: int) -> str:
    base = _SAMPLE_NAMES[(n - 1) % len(_SAMPLE_NAMES)]
    return base if n <= len(_SAMPLE_NAMES) else f"{base} {n}"


def _sha(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data else None


def input_digest(
    data: PosterData, template: Template, assets: Mapping[str, bytes], fonts: FontLibrary
) -> str:
    """Hash of everything drawn on the poster (not the background).

    Content of disabled or missing elements is left out, so changing it alone
    keeps the digest. The template itself is always included.
    """
    enabled = [e for e in template.elements if e.enabled]
    types = {e.type for e in enabled}
    text_ids = {e.id for e in enabled if e.type not in _NO_TEXT_TYPES}
    font_ids = {e.font for e in enabled if e.type not in _NO_TEXT_TYPES}
    style = template.lineup
    slots = []
    if "lineup" in types:
        font_ids |= {style.name_font, style.detail_font}
        if style.parts:  # the renderer then follows the parts, not the two flags
            by_kind = {p.kind: p.enabled for p in style.parts}
            show_genre, show_logos = by_kind.get("genre", False), by_kind.get("logo", False)
        else:
            show_genre, show_logos = style.show_genre, style.show_logos
        slots = [
            [
                s.time,
                s.name,
                s.genre if show_genre else "",
                _sha(s.logo) if show_logos else None,
            ]
            for s in data.slots
        ]
    images = {
        e.id: _sha(assets.get(image_key(e.asset)))
        for e in enabled
        if e.asset != 0 and (e.type == "image" or (e.type == "title" and e.source == "image"))
    }
    content = {
        "texts": {k: v for k, v in sorted(data.texts.items()) if k in text_ids},
        "slots": slots,
        "template": to_json(template),
        "assets": {key: _sha(assets.get(key)) for key in ASSET_KEYS if key in types},
        "fonts": {font_id: fonts.digest(font_id) for font_id in sorted(font_ids)},
        "fallback": fonts.fallback_digest(),
    }
    if images:
        content["images"] = images
    raw = json.dumps(content, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()
