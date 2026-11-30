"""Poster preview with dimmed neighbour rows, drawn on top of the normal renderer."""
import io
from collections.abc import Mapping

from PIL import Image

from bot.poster.data import PosterData
from bot.poster.fonts import FontLibrary
from bot.poster.render import JPEG_QUALITY, lineup_layout, render_image
from bot.poster.template import Template

DIM_ALPHA = 140  # about 0.55 of 255


def render_dimmed(
    data: PosterData,
    template: Template,
    background: bytes | None,
    assets: Mapping[str, bytes],
    fonts: FontLibrary,
    dimmed: tuple[int, ...] = (0, 2),
) -> bytes:
    """The poster JPEG with a semi-transparent black layer over the rows of the `dimmed`
    slots (0-based). Without an enabled lineup element nothing is dimmed."""
    image = render_image(data, template, background, assets, fonts)
    element = next((e for e in template.elements if e.enabled and e.type == "lineup"), None)
    if element is not None:
        rows = lineup_layout(len(data.slots), element, template.lineup).rows
        for index in dimmed:
            if 0 <= index < len(rows):
                row = rows[index]
                shade = Image.new("L", (row.w, row.h), DIM_ALPHA)
                image.paste((0, 0, 0), (row.x, row.y, row.x + row.w, row.y + row.h), shade)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=JPEG_QUALITY)
    return out.getvalue()
