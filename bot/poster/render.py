"""Pure poster renderer: poster data, template and images to JPEG bytes.

No state is shared between calls; loaded fonts are cached per render only.
"""
import io
import math
from collections.abc import Mapping
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from bot.poster.data import PosterData, SlotData
from bot.poster.fonts import FontCache, FontLibrary
from bot.poster.template import CANVAS, Element, LineupStyle, Template

JPEG_QUALITY = 92
FALLBACK_BACKGROUND = (0x1A, 0x1A, 0x2E)
COLUMN_GAP = 32
MAX_ROW_H = 230
LOGO_GAP = 16
LOGO_MAX_SHARE = 0.35
MIN_DETAIL = 7
MIN_TEXT = 4  # smallest size any text shrinks to before it is cut or left out
LINE_GAP = 2
FROST_MARGIN = 12
FROST_RADIUS = 16
FROST_MAX_TINT = 0.6
ELLIPSIS = "…"
BOLD_TYPES = ("title", "subtitle")
TEXT_TYPES = ("title", "date", "subtitle", "footer", "text")
IMAGE_FORMATS = ("PNG", "JPEG", "WEBP", "GIF")
BACKGROUND_MAX_PIXELS = 40_000_000
LOGO_MAX_PIXELS = 16_000_000  # DJ logos, club logo and QR code
# A very thin image passes a pixel cap but needs far more memory to decode and scale.
MAX_IMAGE_SIDE = 12_000


@dataclass(frozen=True)
class Box:
    kind: str
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True)
class LineupLayout:
    row_h: int
    name_size: int
    detail_size: int
    logo_size: int
    columns: int
    rows: tuple[Box, ...]  # one "row" box per slot, columns top to bottom, left first
    show_logos: bool = True
    logo_side: str = "right"
    detail_above: bool = False

    def parts(self, row: Box) -> tuple[Box, ...]:
        """The name, detail and (with logos) logo boxes of one row, all inside the row."""
        logo = self.logo_size
        if self.show_logos:
            text_w = max(0, row.w - logo - LOGO_GAP)
            text_x = row.x if self.logo_side == "right" else row.x + row.w - text_w
            logo_x = row.x + row.w - logo if self.logo_side == "right" else row.x
        else:
            text_w, text_x, logo_x = row.w, row.x, row.x
        name_h, detail_h = _line_height(self.name_size), _line_height(self.detail_size)
        block = name_h + LINE_GAP + detail_h
        if block > row.h:
            scale = max(row.h - LINE_GAP, 0) / (name_h + detail_h)
            name_h, detail_h = int(name_h * scale), int(detail_h * scale)
            block = name_h + LINE_GAP + detail_h
        top = row.y + max(0, (row.h - block) // 2)
        if self.detail_above:
            boxes = [
                Box("detail", text_x, top, text_w, detail_h),
                Box("name", text_x, min(top + detail_h + LINE_GAP, row.y + row.h - name_h),
                    text_w, name_h),
            ]
        else:
            boxes = [
                Box("name", text_x, top, text_w, name_h),
                Box("detail", text_x, min(top + name_h + LINE_GAP, row.y + row.h - detail_h),
                    text_w, detail_h),
            ]
        if self.show_logos:
            boxes.append(Box("logo", logo_x, row.y + (row.h - logo) // 2, logo, logo))
        return tuple(boxes)


def _stroke(size: int, outline: bool, bold: bool) -> tuple[int, int]:
    """(outline stroke, bold stroke) widths for a text size; 0 when unused."""
    return (max(1, size // 18) if outline else 0, max(1, size // 40) if bold else 0)


def _line_height(size: int) -> int:
    """Box height reserved for one lineup line of this size, outline included."""
    return math.ceil(size * 1.1) + 2 * max(1, size // 18)


def lineup_layout(count: int, element: Element, style: LineupStyle) -> LineupLayout:
    count = max(count, 0)
    columns = 2 if count > style.two_column_above else 1
    per_column = math.ceil(count / columns) if count else 1
    column_w = (element.w - COLUMN_GAP * (columns - 1)) // columns
    row_h = min(element.h // per_column, MAX_ROW_H)
    detail = max(int(row_h * 0.22), MIN_DETAIL)
    name = min(2 * detail, style.max_name_size)
    logo = max(0, min(row_h - LOGO_GAP, int(column_w * LOGO_MAX_SHARE)))
    top = element.y + (element.h - per_column * row_h) // 2
    rows = tuple(
        Box(
            "row",
            element.x + (i // per_column) * (column_w + COLUMN_GAP),
            top + (i % per_column) * row_h,
            column_w,
            row_h,
        )
        for i in range(count)
    )
    return LineupLayout(
        row_h=row_h,
        name_size=name,
        detail_size=detail,
        logo_size=logo if style.show_logos else 0,
        columns=columns,
        rows=rows,
        show_logos=style.show_logos,
        logo_side=style.logo_side,
        detail_above=style.detail_above,
    )


# --- text ---

@dataclass(frozen=True)
class _Line:
    runs: list[tuple[str, ImageFont.FreeTypeFont]]
    size: int
    ink: tuple[int, int, int, int]  # left, top, right, bottom around the baseline origin
    outline: int
    bold: int


class _Text:
    """Text measuring and drawing for one render call."""

    def __init__(self, fonts: FontLibrary, outline: bool) -> None:
        self.fonts = fonts
        self.outline = outline
        self.cache: FontCache = {}

    def line(self, text: str, font_id: str, size: int, bold: bool) -> _Line:
        runs = self.fonts.cached_runs(text, font_id, size, self.cache)
        outline, bold_w = _stroke(size, self.outline, bold)
        stroke = max(outline, bold_w)
        left, top, right, bottom = 0, 0, 0, 0
        x = 0.0
        for chunk, font in runs:
            c_left, c_top, c_right, c_bottom = font.getbbox(
                chunk, anchor="ls", stroke_width=stroke
            )
            left, top = min(left, math.floor(x + c_left)), min(top, math.floor(c_top))
            right = max(right, math.ceil(x + c_right))
            bottom = max(bottom, math.ceil(c_bottom))
            x += font.getlength(chunk)
        return _Line(runs, size, (left, top, right, bottom), outline, bold_w)

    @staticmethod
    def fits(line: _Line, box: Box) -> bool:
        left, top, right, bottom = line.ink
        return right - left <= box.w and bottom - top <= box.h

    def fit(
        self, text: str, font_id: str, size: int, shrink_to: int, box: Box, bold: bool
    ) -> _Line | None:
        """Largest size from size down to shrink_to that fits; then cut with an ellipsis.

        A text that does not fit even cut at MIN_TEXT is left out (None).
        """
        if not text or box.w <= 0 or box.h <= 0:
            return None
        shrink_to = max(min(shrink_to, size), MIN_TEXT)
        best = self._largest(text, font_id, shrink_to, size, box, bold)
        if best is not None:
            return best
        for small in range(shrink_to, MIN_TEXT - 1, -1):
            if not self.fits(self.line(ELLIPSIS, font_id, small, bold), box):
                continue
            low, high, found = 0, len(text) - 1, None
            while low <= high:
                middle = (low + high) // 2
                line = self.line(text[:middle].rstrip() + ELLIPSIS, font_id, small, bold)
                if self.fits(line, box):
                    found, low = line, middle + 1
                else:
                    high = middle - 1
            if found is not None:
                return found
        return None

    def _largest(
        self, text: str, font_id: str, low: int, high: int, box: Box, bold: bool
    ) -> _Line | None:
        """Largest fitting size in [low, high], or None.

        Text size scales almost linearly, so the size is estimated from one
        measurement and then checked; this keeps the number of loaded font sizes
        small (a loaded size of a large fallback font costs megabytes). A poor
        estimate falls back to a binary search.
        """
        line = self.line(text, font_id, high, bold)
        if self.fits(line, box):
            return line
        left, top, right, bottom = line.ink
        ratio = min(box.w / max(right - left, 1), box.h / max(bottom - top, 1))
        size = max(low, min(high - 1, int(high * ratio)))
        for _ in range(3):
            if size < low:
                return None
            line = self.line(text, font_id, size, bold)
            if self.fits(line, box):
                return line
            size -= 1
        high = size
        found = None
        while low <= high:
            middle = (low + high) // 2
            line = self.line(text, font_id, middle, bold)
            if self.fits(line, box):
                found, low = line, middle + 1
            else:
                high = middle - 1
        return found

    @staticmethod
    def draw(
        draw: ImageDraw.ImageDraw,
        line: _Line,
        box: Box,
        color: str,
        centre: bool,
        baseline_size: int | None = None,
    ) -> None:
        """Draw inside box. The baseline sits where a baseline_size text would sit
        (default: the line's own size), so shrunk lineup names stay on their line."""
        left, top, right, bottom = line.ink
        x = box.x + ((box.w - (right - left)) // 2 if centre else 0) - left
        size = baseline_size or line.size
        y = box.y + (box.h - round(size * 1.05)) // 2 + round(size * 0.8)
        y = min(max(y, box.y - top), box.y + box.h - bottom)
        passes = []
        if line.outline:
            passes.append(("#000000", line.outline))
        passes.append((color, line.bold))
        for fill, stroke in passes:
            offset = 0.0
            for chunk, font in line.runs:
                draw.text(
                    (x + offset, y), chunk, font=font, anchor="ls", fill=fill,
                    stroke_width=stroke, stroke_fill=fill,
                )
                offset += font.getlength(chunk)


# --- images ---

def _open(
    data: bytes | None, max_pixels: int, target: tuple[int, int] | None = None
) -> Image.Image | None:
    """Decoded image, or None when missing, not decodable, above max_pixels or with a
    side above MAX_IMAGE_SIDE.

    The size is checked from the header before any pixel is decoded, so a small
    file claiming huge dimensions costs nothing. Large JPEGs decode at a reduced
    scale that still covers target.
    """
    if not data:
        return None
    try:
        image = Image.open(io.BytesIO(data), formats=IMAGE_FORMATS)
        if image.width * image.height > max_pixels or max(image.size) > MAX_IMAGE_SIDE:
            return None
        if target is not None and image.format == "JPEG":
            image.draft("RGB", target)
        image.load()
        return ImageOps.exif_transpose(image)
    except Exception:
        return None


def _background(
    data: bytes | None, darken: int, size: tuple[int, int] = CANVAS
) -> Image.Image:
    """Background filled and centre-cropped to size (default: the poster canvas)."""
    image = _open(data, BACKGROUND_MAX_PIXELS, size)
    if image is None:
        canvas = Image.new("RGB", size, FALLBACK_BACKGROUND)
    else:
        canvas = ImageOps.fit(image.convert("RGB"), size, Image.Resampling.LANCZOS)
    if darken > 0:
        canvas = Image.blend(canvas, Image.new("RGB", size, (0, 0, 0)), darken / 100)
    return canvas


def _paste_fitted(
    canvas: Image.Image, data: bytes | None, box: Box, resample: Image.Resampling
) -> None:
    """Scale the image to fit inside box (up or down), centred; skip undecodable data."""
    if box.w <= 0 or box.h <= 0:
        return
    image = _open(data, LOGO_MAX_PIXELS, (box.w, box.h))
    if image is None:
        return
    image = image.convert("RGBA")
    scale = min(box.w / image.width, box.h / image.height)
    size = (
        max(1, min(box.w, round(image.width * scale))),
        max(1, min(box.h, round(image.height * scale))),
    )
    image = image.resize(size, resample)
    position = (box.x + (box.w - size[0]) // 2, box.y + (box.h - size[1]) // 2)
    canvas.paste(image, position, image)


def _frost(canvas: Image.Image, element: Element) -> None:
    """Blur and tint the element's box plus margin, with rounded corners."""
    left = max(element.x - FROST_MARGIN, 0)
    top = max(element.y - FROST_MARGIN, 0)
    right = min(element.x + element.w + FROST_MARGIN, canvas.width)
    bottom = min(element.y + element.h + FROST_MARGIN, canvas.height)
    if right <= left or bottom <= top:
        return
    area = canvas.crop((left, top, right, bottom))
    area = area.filter(ImageFilter.GaussianBlur(element.frost_blur))
    tint = (255, 255, 255) if element.frost_tone > 0 else (0, 0, 0)
    alpha = abs(element.frost_tone) / 100 * FROST_MAX_TINT
    if alpha:
        area = Image.blend(area, Image.new("RGB", area.size, tint), alpha)
    # Drawn on the unclipped box so clipped edges at the canvas border stay square.
    mask = Image.new("L", (right - left, bottom - top), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (
            element.x - FROST_MARGIN - left,
            element.y - FROST_MARGIN - top,
            element.x + element.w + FROST_MARGIN - 1 - left,
            element.y + element.h + FROST_MARGIN - 1 - top,
        ),
        radius=FROST_RADIUS,
        fill=255,
    )
    canvas.paste(area, (left, top), mask)


# --- poster ---

def render(
    data: PosterData,
    template: Template,
    background: bytes | None,
    assets: Mapping[str, bytes],
    fonts: FontLibrary,
) -> bytes:
    image = render_image(data, template, background, assets, fonts)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=JPEG_QUALITY)
    return out.getvalue()


def render_image(
    data: PosterData,
    template: Template,
    background: bytes | None,
    assets: Mapping[str, bytes],
    fonts: FontLibrary,
) -> Image.Image:
    """The poster as an RGB image of CANVAS size."""
    canvas = _background(background, template.darken)
    for element in template.elements:
        if element.enabled and element.frost:
            _frost(canvas, element)
    draw = ImageDraw.Draw(canvas)
    text = _Text(fonts, template.outline)
    for element in template.elements:
        if not element.enabled:
            continue
        box = Box(element.type, element.x, element.y, element.w, element.h)
        if element.type == "lineup":
            _draw_lineup(canvas, draw, text, data.slots, element, template.lineup)
        elif element.type == "club_logo":
            _paste_fitted(canvas, assets.get("club_logo"), box, Image.Resampling.LANCZOS)
        elif element.type == "qr":
            _paste_fitted(canvas, assets.get("qr"), box, Image.Resampling.NEAREST)
        elif element.type in TEXT_TYPES:
            value = data.texts.get(element.id, "")
            bold = element.type in BOLD_TYPES
            line = text.fit(value, element.font, element.size, min(element.size, 8), box, bold)
            if line is not None:
                text.draw(draw, line, box, element.color, centre=True)
    return canvas


def _detail(slot: SlotData, style: LineupStyle) -> str:
    if style.show_genre and slot.genre:
        return f"{slot.time} – {slot.genre}"
    return slot.time


def _draw_lineup(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    text: _Text,
    slots: tuple[SlotData, ...],
    element: Element,
    style: LineupStyle,
) -> None:
    layout = lineup_layout(len(slots), element, style)
    for slot, row in zip(slots, layout.rows, strict=True):
        parts = {part.kind: part for part in layout.parts(row)}
        name = text.fit(
            slot.name, style.name_font, layout.name_size, layout.detail_size, parts["name"], True
        )
        if name is not None:
            text.draw(
                draw, name, parts["name"], element.color, centre=False,
                baseline_size=layout.name_size,
            )
        detail = text.fit(
            _detail(slot, style), style.detail_font, layout.detail_size, MIN_TEXT,
            parts["detail"], False,
        )
        if detail is not None:
            text.draw(draw, detail, parts["detail"], element.color, centre=False)
        if "logo" in parts:
            _paste_fitted(canvas, slot.logo, parts["logo"], Image.Resampling.LANCZOS)
