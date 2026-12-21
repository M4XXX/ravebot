"""Pure poster renderer: poster data, template and images to JPEG bytes.

No state is shared between calls; loaded fonts are cached per render only.
"""
import io
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from bot.poster.data import PosterData, SlotData, image_key
from bot.poster.effects import Effects, effects_of, paint_behind, paint_gradient
from bot.poster.fonts import FontCache, FontLibrary
from bot.poster.template import (
    CANVAS,
    Element,
    LineupPart,
    LineupStyle,
    Template,
    canvas_size,
)

JPEG_QUALITY = 92
FALLBACK_BACKGROUND = (0x1A, 0x1A, 0x2E)
COLUMN_GAP = 32
MAX_ROW_H = 230
LOGO_GAP = 16
LOGO_MIN_GAP = 4  # what an enlarged logo leaves of its row height
LOGO_MAX_SHARE = 0.35
LOGO_BIG_SHARE = 0.5  # of the row width, for an enlarged logo next to the text
MIN_DETAIL = 7
MIN_TEXT = 4  # smallest size any text shrinks to before it is cut or left out
LINE_GAP = 2
FROST_MARGIN = 12
FROST_RADIUS = 16
FROST_MAX_TINT = 0.6
ELLIPSIS = "…"
BOLD_TYPES = ("title", "subtitle")
TEXT_TYPES = ("title", "date", "subtitle", "footer", "text")
SHAPE_TYPES = ("line", "frame")
IMAGE_FORMATS = ("PNG", "JPEG", "WEBP", "GIF")
BACKGROUND_MAX_PIXELS = 40_000_000
LOGO_VISIBLE_ALPHA = 16  # fainter pixels count as transparent margin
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


def _normal_logo(row_h: int, column_w: int, style: LineupStyle) -> int:
    """Side of the square a DJ logo is drawn in at 100 percent; 0 without logos."""
    if not style.parts:
        share = int(column_w * LOGO_MAX_SHARE) if style.show_logos else 0
    else:
        part = next((p for p in style.parts if p.kind == "logo" and p.enabled), None)
        share = 0 if part is None else _column(Box("row", 0, 0, column_w, row_h), part)[1]
    return max(0, min(row_h - LOGO_GAP, share))


def lineup_layout(count: int, element: Element, style: LineupStyle) -> LineupLayout:
    count = max(count, 0)
    columns = 2 if count > style.two_column_above else 1
    per_column = math.ceil(count / columns) if count else 1
    column_w = (element.w - COLUMN_GAP * (columns - 1)) // columns
    row_h = min(element.h // per_column, MAX_ROW_H)
    detail = max(int(row_h * 0.22), MIN_DETAIL)
    name = min(2 * detail, style.max_name_size)
    logo = _normal_logo(row_h, column_w, style)
    if logo and style.logo_scale != 100:
        wanted = round(logo * style.logo_scale / 100)
        if style.logo_scale > 100:
            if not style.parts:
                wanted = max(logo, min(wanted, int(column_w * LOGO_BIG_SHARE)))
            # Rows get taller for bigger logos while the lineup box has room.
            row_h = max(row_h, min(element.h // per_column, wanted + LOGO_GAP))
            wanted = max(logo, min(wanted, row_h - LOGO_MIN_GAP))
        logo = wanted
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
        logo_size=logo,
        columns=columns,
        rows=rows,
        show_logos=style.show_logos,
        logo_side=style.logo_side,
        detail_above=style.detail_above,
    )


@dataclass(frozen=True)
class PartBox:
    """One lineup part of one row in pixels; color "" = the lineup colour, size 0 = logo."""

    kind: str
    x: int
    y: int
    w: int
    h: int
    size: int
    align: str
    color: str


def _column(row: Box, part: LineupPart) -> tuple[int, int]:
    """(x, w) of a part's column in pixels, clamped to the row."""
    x = min(row.x + row.w * part.x // 100, row.x + row.w)
    return x, max(0, min(row.w * part.w // 100, row.x + row.w - x))


def part_boxes(
    row: Box, style: LineupStyle, name_size: int, detail_size: int, logo_size: int | None = None
) -> tuple[PartBox, ...]:
    """The enabled parts of one row, all inside the row.

    Column parts are centred vertically. Stacked time and genre parts share the name
    column (above items, the name, below items; time before genre), follow the name's
    alignment and are scaled down with the name when the stack is taller than the row.
    The logo box is the square inside the logo column; _paste_logos places the logo from there.
    """
    parts = {part.kind: part for part in style.parts}
    name = parts.get("name")
    boxes: list[PartBox] = []
    stack: list[tuple[LineupPart, int, int]] = []  # part, size, height
    for place in ("above", "column", "below"):
        for kind in ("time", "name", "genre"):
            part = parts.get(kind)
            if part is None or not part.enabled:
                continue
            if kind == "name" and place == "column":
                stack.append((part, name_size, _line_height(name_size)))
            elif kind != "name" and part.place == place != "column":
                stack.append((part, detail_size, _line_height(detail_size)))
    if stack and name is not None:
        boxes.extend(_stack_boxes(row, name, stack))
    for part in style.parts:
        if not part.enabled or part.place != "column" or part.kind == "name":
            continue
        x, w = _column(row, part)
        if part.kind == "logo":
            side = max(0, min(w, row.h - LOGO_GAP if logo_size is None else logo_size))
            shift = {"left": 0, "center": (w - side) // 2, "right": w - side}[part.align]
            boxes.append(PartBox(
                "logo", x + shift, row.y + (row.h - side) // 2, side, side, 0, part.align,
                part.color,
            ))
            continue
        size = name_size if part.kind == "time" else detail_size
        h = min(_line_height(size), row.h)
        boxes.append(PartBox(
            part.kind, x, row.y + (row.h - h) // 2, w, h, size, part.align, part.color
        ))
    return tuple(boxes)


def _stack_boxes(
    row: Box, name: LineupPart, stack: list[tuple[LineupPart, int, int]]
) -> list[PartBox]:
    """Boxes of the name column stack, top to bottom, scaled into the row."""
    x, w = _column(row, name)
    heights = [h for _, _, h in stack]
    gaps = LINE_GAP * (len(stack) - 1)
    if sum(heights) + gaps > row.h:
        scale = max(row.h - gaps, 0) / sum(heights)
        heights = [int(h * scale) for h in heights]
    block = sum(heights) + gaps
    y = row.y + max(0, (row.h - block) // 2)
    boxes = []
    for (part, size, _), h in zip(stack, heights, strict=True):
        y = max(row.y, min(y, row.y + row.h - h))
        boxes.append(PartBox(part.kind, x, y, w, h, size, name.align, part.color))
        y += h + LINE_GAP
    return boxes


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
    def _origin(
        line: _Line, box: Box, centre: bool, baseline_size: int | None, align: str | None
    ) -> tuple[int, int]:
        """Baseline origin of the line inside box. The baseline sits where a
        baseline_size text would sit (default: the line's own size)."""
        left, top, right, bottom = line.ink
        spare = box.w - (right - left)
        if align is None:
            shift = spare // 2 if centre else 0
        else:
            shift = {"left": 0, "center": spare // 2, "right": spare}[align]
        x = box.x + shift - left
        size = baseline_size or line.size
        y = box.y + (box.h - round(size * 1.05)) // 2 + round(size * 0.8)
        return x, min(max(y, box.y - top), box.y + box.h - bottom)

    @staticmethod
    def span(line: _Line, box: Box, align: str = "left") -> tuple[int, int]:
        """Left and right end of the drawn line inside box."""
        x, _ = _Text._origin(line, box, False, None, align)
        return x + line.ink[0], x + line.ink[2]

    @staticmethod
    def draw(
        draw: ImageDraw.ImageDraw,
        line: _Line,
        box: Box,
        color: str,
        centre: bool,
        baseline_size: int | None = None,
        target: str = "canvas",
        align: str | None = None,
    ) -> None:
        """Draw inside box (align left, center or right; None follows centre).

        target "canvas" draws outline then fill in colour; "union" draws both into an
        L draw as 255; "fill" only the fill pass into an L draw; "outline" only the
        outline pass (black) onto the canvas.
        """
        x, y = _Text._origin(line, box, centre, baseline_size, align)
        mask = target in ("union", "fill")
        passes: list[tuple[str | int, int]] = []
        if line.outline and target != "fill":
            passes.append((255 if mask else "#000000", line.outline))
        if target != "outline":
            passes.append((255 if mask else color, line.bold))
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
    """Background filled and centre-cropped to size (default: the 9:16 poster)."""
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
) -> bool:
    """Scale the image to fit inside box (up or down), centred; skip undecodable data.
    True when the image was pasted."""
    if box.w <= 0 or box.h <= 0:
        return False
    image = _open(data, LOGO_MAX_PIXELS, (box.w, box.h))
    if image is None:
        return False
    image = image.convert("RGBA")
    scale = min(box.w / image.width, box.h / image.height)
    size = (
        max(1, min(box.w, round(image.width * scale))),
        max(1, min(box.h, round(image.height * scale))),
    )
    image = image.resize(size, resample)
    position = (box.x + (box.w - size[0]) // 2, box.y + (box.h - size[1]) // 2)
    canvas.paste(image, position, image)
    return True


@dataclass(frozen=True)
class _RowLogo:
    """A DJ logo, its row, its normal square and the drawn texts (left, right) beside it."""

    data: bytes | None
    row: Box
    start: Box
    align: str
    texts: list[tuple[int, int]]


def _trimmed(data: bytes | None, target: tuple[int, int]) -> Image.Image | None:
    """The logo without its transparent margins; None when unreadable or invisible."""
    image = _open(data, LOGO_MAX_PIXELS, target)
    if image is None:
        return None
    image = image.convert("RGBA")
    table = [255 if alpha > LOGO_VISIBLE_ALPHA else 0 for alpha in range(256)]
    bbox = image.getchannel("A").point(table).getbbox()
    return None if bbox is None else image.crop(bbox)


def _balanced_size(image: Image.Image, logo: _RowLogo, size: int, share: int) -> tuple[int, int]:
    """The logo's own shape with the area of the normal square, at most ``share`` percent
    of the row wide and never higher than the row allows."""
    scale = min(
        size / math.sqrt(image.width * image.height),
        max(size, logo.row.h - LOGO_GAP) / image.height,
        logo.row.w * share / 100 / image.width,
    )
    # The small addition keeps an exact size from being rounded down by float error.
    return max(1, int(image.width * scale + 1e-6)), max(1, int(image.height * scale + 1e-6))


def _free_width(logo: _RowLogo) -> tuple[int, int]:
    """Left and right end of the space a logo may use: up to LOGO_GAP before the drawn
    texts, never out of the row; its own square when a text reaches into that."""
    start = logo.start
    end = start.x + start.w
    left, right = logo.row.x, logo.row.x + logo.row.w
    for text_left, text_right in logo.texts:
        if text_right <= start.x:
            left = max(left, min(text_right + LOGO_GAP, start.x))
        elif text_left >= end:
            right = min(right, max(text_left - LOGO_GAP, end))
        else:
            return start.x, end
    return left, right


def _square_box(logo: _RowLogo, size: int) -> Box:
    """The normal square; one that is bigger than its column grows into the free width."""
    start = logo.start
    if size <= start.w:
        return start
    left, right = _free_width(logo)
    width = min(size, right - left)
    x = {
        "left": start.x,
        "center": start.x - (width - start.w) // 2,
        "right": start.x + start.w - width,
    }[logo.align]
    x = min(max(x, left), right - width)
    return Box("logo", x, logo.row.y + (logo.row.h - size) // 2, width, size)


def _paste_logos(
    canvas: Image.Image, logos: list[_RowLogo], size: int, style: LineupStyle
) -> None:
    """Draw the DJ logos: each in its square, or balanced (style.wide_logos).

    Balanced logos lose their transparent margins, get about the same area and share one
    centre line per lineup column; the widest one touches the edge of the logo column. A
    logo next to a long text moves away from it first and shrinks only when it must.
    """
    if size <= 0:
        return
    if not style.wide_logos:
        for logo in logos:
            _paste_fitted(canvas, logo.data, _square_box(logo, size), Image.Resampling.LANCZOS)
        return
    columns: dict[int, list[tuple[_RowLogo, Image.Image]]] = {}
    for logo in logos:
        image = _trimmed(logo.data, (logo.row.w, logo.row.h))
        if image is not None:
            width, height = _balanced_size(image, logo, size, style.logo_max_width)
            left, right = _free_width(logo)
            if width > right - left:
                width, height = right - left, max(1, height * (right - left) // width)
            image = image.resize((width, height), Image.Resampling.LANCZOS)
            columns.setdefault(logo.row.x, []).append((logo, image))
    for column in columns.values():
        widest = max(image.width for _, image in column)
        for logo, image in column:
            start = logo.start
            centre = {
                "left": start.x + widest / 2,
                "center": start.x + start.w / 2,
                "right": start.x + start.w - widest / 2,
            }[logo.align]
            # Room for the widest logo, so all of them keep the same centre.
            row_end = logo.row.x + logo.row.w
            centre = min(max(centre, logo.row.x + widest / 2), row_end - widest / 2)
            left, right = _free_width(logo)
            x = min(max(round(centre - image.width / 2), left), right - image.width)
            y = logo.row.y + (logo.row.h - image.height) // 2
            canvas.paste(image, (x, y), image)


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
    """The poster as an RGB image of the template's canvas size."""
    canvas = _background(background, template.darken, canvas_size(template))
    for element in template.elements:
        if element.enabled and element.frost:
            _frost(canvas, element)
    draw = ImageDraw.Draw(canvas)
    text = _Text(fonts, template.outline)
    for element in template.elements:
        if not element.enabled:
            continue
        box = Box(element.type, element.x, element.y, element.w, element.h)
        fx = effects_of(element)
        if element.type == "lineup":
            _draw_lineup(canvas, draw, text, data.slots, element, template.lineup, fx)
        elif element.type == "club_logo":
            _paste_fitted(canvas, assets.get("club_logo"), box, Image.Resampling.LANCZOS)
        elif element.type == "qr":
            _paste_fitted(canvas, assets.get("qr"), box, Image.Resampling.NEAREST)
        elif element.type == "image":
            if element.asset:
                key = image_key(element.asset)
                _paste_fitted(canvas, assets.get(key), box, Image.Resampling.LANCZOS)
        elif element.type in SHAPE_TYPES:
            _draw_shape(canvas, element)
        elif element.type in TEXT_TYPES:
            if element.type == "title" and element.source == "image" and element.asset:
                key = image_key(element.asset)
                if _paste_fitted(canvas, assets.get(key), box, Image.Resampling.LANCZOS):
                    continue
            value = data.texts.get(element.id, "")
            bold = element.type in BOLD_TYPES
            line = text.fit(value, element.font, element.size, min(element.size, 8), box, bold)
            if line is None:
                continue
            if fx is None:
                text.draw(draw, line, box, element.color, centre=True)
                continue

            def draw_line(target_draw: ImageDraw.ImageDraw, target: str,
                          line: _Line = line, box: Box = box, color: str = element.color) -> None:
                text.draw(target_draw, line, box, color, centre=True, target=target)

            _with_effects(canvas, element, fx, draw_line)
    return canvas


def _draw_shape(canvas: Image.Image, element: Element) -> None:
    """A line (horizontal across the box, centred vertically) or a frame (rounded
    outline along the box edge), clipped to the canvas, with the element's effects."""
    mask = Image.new("L", canvas.size, 0)
    shape = ImageDraw.Draw(mask)
    if element.type == "line":
        top = element.y + (element.h - element.thickness) // 2
        shape.rectangle(
            (element.x, top, element.x + element.w - 1, top + element.thickness - 1), fill=255
        )
    else:
        shape.rounded_rectangle(
            (element.x, element.y, element.x + element.w - 1, element.y + element.h - 1),
            radius=element.radius, outline=255, width=element.thickness,
        )
    fx = effects_of(element)
    if fx is not None:
        paint_behind(canvas, mask, fx, element.color)
    canvas.paste(element.color, mask=mask)


def _with_effects(
    canvas: Image.Image,
    element: Element,
    fx: Effects,
    draw_text: Callable[[ImageDraw.ImageDraw, str], None],
) -> None:
    """Paint an element's text with its effects. draw_text(draw, target) draws the
    text with a _Text.draw target; the order is shadow, glow, text (gradient), outline."""
    union = Image.new("L", canvas.size, 0)
    draw_text(ImageDraw.Draw(union), "union")
    paint_behind(canvas, union, fx, element.color)
    if not fx.gradient:
        draw_text(ImageDraw.Draw(canvas), "canvas")
        return
    draw_text(ImageDraw.Draw(canvas), "outline")
    fill = Image.new("L", canvas.size, 0)
    draw_text(ImageDraw.Draw(fill), "fill")
    box = (element.x, element.y, element.x + element.w, element.y + element.h)
    paint_gradient(canvas, fill, box, fx, element.color)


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
    fx: Effects | None = None,
) -> None:
    if style.parts:
        _draw_lineup_parts(canvas, draw, text, slots, element, style, fx)
        return
    layout = lineup_layout(len(slots), element, style)
    rows = [(slot, {part.kind: part for part in layout.parts(row)})
            for slot, row in zip(slots, layout.rows, strict=True)]
    fitted: list[tuple[_Line, Box, str, int | None]] = []
    logos: list[_RowLogo] = []
    for (slot, parts), row in zip(rows, layout.rows, strict=True):
        spans: list[tuple[int, int]] = []
        name = text.fit(
            slot.name, style.name_font, layout.name_size, layout.detail_size, parts["name"], True
        )
        if name is not None:
            fitted.append((name, parts["name"], "name", layout.name_size))
            spans.append(text.span(name, parts["name"]))
        detail = text.fit(
            _detail(slot, style), style.detail_font, layout.detail_size, MIN_TEXT,
            parts["detail"], False,
        )
        if detail is not None:
            fitted.append((detail, parts["detail"], "detail", None))
            spans.append(text.span(detail, parts["detail"]))
        if "logo" in parts:
            logos.append(_RowLogo(slot.logo, row, parts["logo"], style.logo_side, spans))

    def draw_text(target_draw: ImageDraw.ImageDraw, target: str) -> None:
        for line, box, _, baseline in fitted:
            text.draw(
                target_draw, line, box, element.color, centre=False, baseline_size=baseline,
                target=target,
            )

    if fx is None:
        draw_text(draw, "canvas")
    else:
        _with_effects(canvas, element, fx, draw_text)
    _paste_logos(canvas, logos, layout.logo_size, style)


def _time_color(style: LineupStyle, element: Element, index: int) -> str:
    """Colour of the time in row index (slot order): the time colours in runs of
    time_run rows, else the time part's colour, else the lineup colour."""
    if style.time_colors:
        return style.time_colors[(index // style.time_run) % len(style.time_colors)]
    time_part = next((p for p in style.parts if p.kind == "time"), None)
    return (time_part.color if time_part else "") or element.color


def _part_color(style: LineupStyle, element: Element, kind: str, index: int) -> str:
    """Colour of a text part in row index."""
    if kind == "time" or (kind == "genre" and style.genre_follows_time):
        return _time_color(style, element, index)
    part = next((p for p in style.parts if p.kind == kind), None)
    return (part.color if part else "") or element.color


def _draw_lineup_parts(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    text: _Text,
    slots: tuple[SlotData, ...],
    element: Element,
    style: LineupStyle,
    fx: Effects | None,
) -> None:
    """The lineup from independent parts; logos are pasted after (and above) the text."""
    layout = lineup_layout(len(slots), element, style)
    fitted: list[tuple[_Line, Box, str, int, str]] = []
    logos: list[_RowLogo] = []
    for index, (slot, row) in enumerate(zip(slots, layout.rows, strict=True)):
        spans: list[tuple[int, int]] = []
        logo_part: tuple[Box, str] | None = None
        for part in part_boxes(
            row, style, layout.name_size, layout.detail_size, layout.logo_size
        ):
            box = Box(part.kind, part.x, part.y, part.w, part.h)
            if part.kind == "logo":
                logo_part = box, part.align
                continue
            if part.kind == "name":
                line = text.fit(
                    slot.name, style.name_font, part.size, layout.detail_size, box, True
                )
            else:
                value = slot.time if part.kind == "time" else slot.genre
                line = text.fit(value, style.detail_font, part.size, MIN_TEXT, box, False)
            if line is not None:
                color = _part_color(style, element, part.kind, index)
                fitted.append((line, box, color, part.size, part.align))
                spans.append(text.span(line, box, part.align))
        if logo_part is not None:
            start, align = logo_part
            logos.append(_RowLogo(slot.logo, row, start, align, spans))

    def draw_text(target_draw: ImageDraw.ImageDraw, target: str) -> None:
        for line, box, color, baseline, align in fitted:
            text.draw(
                target_draw, line, box, color, centre=False, baseline_size=baseline,
                target=target, align=align,
            )

    if fx is None:
        draw_text(draw, "canvas")
    else:
        _with_effects(canvas, element, fx, draw_text)
    _paste_logos(canvas, logos, layout.logo_size, style)
