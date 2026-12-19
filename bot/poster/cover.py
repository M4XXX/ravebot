"""Wide cover image for a Discord scheduled event, drawn from the poster background."""
import io

from PIL import ImageDraw

from bot.poster.data import SEPARATOR, one_line
from bot.poster.fonts import DEFAULT_FONT, FontLibrary
from bot.poster.render import JPEG_QUALITY, Box, _background, _Text
from bot.poster.template import Template

COVER_SIZE = (1600, 640)  # 2.5:1, the ratio Discord shows event covers in
COVER_DARKEN = 55
COVER_MARGIN = 80
TITLE_SIZE = 150
SUBTITLE_SIZE = 64
TEXT_GAP = 24
TEXT_COLOR = "#FFFFFF"


def title_font(template: Template) -> str:
    """The font of the template's title: the font of covers without an own choice."""
    return next((e.font for e in template.elements if e.type == "title"), DEFAULT_FONT)


def render_cover(
    background: bytes | None,
    title: str,
    genre: str,
    location: str,
    fonts: FontLibrary,
    font: str = DEFAULT_FONT,
) -> bytes:
    """JPEG cover: darkened centre-cropped background, title and `genre · location`."""
    canvas = _background(background, COVER_DARKEN, COVER_SIZE)
    draw = ImageDraw.Draw(canvas)
    text = _Text(fonts, outline=True)
    second = f" {SEPARATOR} ".join(p for p in (one_line(genre), one_line(location)) if p)
    width = COVER_SIZE[0] - 2 * COVER_MARGIN
    title_h = round(TITLE_SIZE * 1.3)
    sub_h = round(SUBTITLE_SIZE * 1.3) if second else 0
    gap = TEXT_GAP if second else 0
    top = (COVER_SIZE[1] - (title_h + gap + sub_h)) // 2
    title_box = Box("title", COVER_MARGIN, top, width, title_h)
    sub_box = Box("subtitle", COVER_MARGIN, top + title_h + gap, width, sub_h)
    line = text.fit(one_line(title), font, TITLE_SIZE, 24, title_box, True)
    if line is not None:
        text.draw(draw, line, title_box, TEXT_COLOR, centre=True)
    sub = text.fit(second, font, SUBTITLE_SIZE, 16, sub_box, False)
    if sub is not None:
        text.draw(draw, sub, sub_box, TEXT_COLOR, centre=True)
    out = io.BytesIO()
    canvas.save(out, "JPEG", quality=JPEG_QUALITY)
    return out.getvalue()
