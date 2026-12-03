import io

import pytest
from PIL import Image

from bot.poster.cover import COVER_DARKEN, COVER_SIZE, render_cover
from bot.poster.fonts import FontLibrary
from bot.poster.render import FALLBACK_BACKGROUND


@pytest.fixture(scope="module")
def fonts() -> FontLibrary:
    return FontLibrary()


def _open(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def _png(size, painter=None, color=(200, 30, 90)) -> bytes:
    image = Image.new("RGB", size, color)
    if painter:
        painter(image)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def test_cover_is_a_jpeg_of_cover_size(fonts):
    image = _open(render_cover(_png((300, 200)), "Title", "Techno", "Club", fonts))
    assert image.format == "JPEG"
    assert image.size == COVER_SIZE == (1600, 640)


def test_cover_without_background_uses_the_darkened_fallback_colour(fonts):
    image = _open(render_cover(None, "", "", "", fonts)).convert("RGB")
    pixel = image.getpixel((5, 5))
    expected = [round(c * (1 - COVER_DARKEN / 100)) for c in FALLBACK_BACKGROUND]
    assert all(abs(a - b) <= 6 for a, b in zip(pixel, expected, strict=True))


def test_empty_genre_and_location_draw_only_the_title(fonts):
    both = _open(render_cover(_png((300, 200)), "Title", "Techno", "Club", fonts))
    title_only = _open(render_cover(_png((300, 200)), "Title", "", "", fonts))
    lower = (0, COVER_SIZE[1] * 3 // 4, COVER_SIZE[0], COVER_SIZE[1])
    flat = title_only.convert("RGB").crop(lower).getextrema()
    assert all(high - low <= 8 for low, high in flat)
    assert both.convert("RGB").crop((0, 0, *COVER_SIZE)).tobytes() != title_only.convert(
        "RGB"
    ).tobytes()


@pytest.mark.parametrize("title", ["x" * 300, "日本語のタイトル" * 20])
def test_long_and_cjk_titles_keep_the_size(fonts, title):
    image = _open(render_cover(_png((300, 200)), title, "Genre", "Place", fonts))
    assert image.size == COVER_SIZE


def test_portrait_background_is_centre_cropped_not_stretched(fonts):
    def paint(image):
        image.paste((0, 0, 255), (0, 0, 1080, 600))
        image.paste((255, 0, 0), (0, 600, 1080, 1320))
        image.paste((0, 255, 0), (0, 1320, 1080, 1920))

    image = _open(render_cover(_png((1080, 1920), paint), "", "", "", fonts)).convert("RGB")
    # Centre crop shows only the middle band (red); a stretch would show all three.
    for y in (20, 320, 620):
        r, g, b = image.getpixel((800, y))
        assert r > g + 30 and r > b + 30, (y, (r, g, b))
