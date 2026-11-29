import io
from dataclasses import replace

import pytest
from PIL import Image

from bot.poster.data import PosterData, sample_data
from bot.poster.fonts import FontLibrary
from bot.poster.render import Box, lineup_layout, render, render_image
from bot.poster.template import CANVAS, default_template


@pytest.fixture(scope="module")
def fonts() -> FontLibrary:
    return FontLibrary()


def _lineup(template=None):
    template = template or default_template()
    return next(e for e in template.elements if e.type == "lineup"), template.lineup


def _png(size=(300, 200), color=(200, 30, 90)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


def _inside(box: Box, element) -> bool:
    return (
        box.x >= element.x
        and box.y >= element.y
        and box.x + box.w <= element.x + element.w
        and box.y + box.h <= element.y + element.h
    )


def test_layout_counts():
    element, style = _lineup()
    for count, columns, row_h, name in ((4, 1, 230, 100), (8, 1, 127, 54), (9, 2, 203, 88),
                                         (20, 2, 101, 44)):
        layout = lineup_layout(count, element, style)
        assert (layout.columns, layout.row_h, layout.name_size) == (columns, row_h, name), count
    for count in (1, 2, 8, 9, 20, 100):
        layout = lineup_layout(count, element, style)
        assert len(layout.rows) == count
        for row in layout.rows:
            assert _inside(row, element)
            for part in layout.parts(row):
                assert _inside(part, element), (count, part)


def test_layout_fills_top_to_bottom_left_first_and_keeps_text_off_logos():
    element, style = _lineup()
    layout = lineup_layout(9, element, style)
    xs = [row.x for row in layout.rows]
    assert xs[:5] == [xs[0]] * 5 and xs[5:] == [xs[5]] * 4 and xs[5] > xs[0]
    ys = [row.y for row in layout.rows[:5]]
    assert ys == sorted(ys)
    for side in ("left", "right"):
        layout = lineup_layout(9, element, replace(style, logo_side=side))
        for row in layout.rows:
            parts = {p.kind: p for p in layout.parts(row)}
            logo, name = parts["logo"], parts["name"]
            assert name.x + name.w <= logo.x or logo.x + logo.w <= name.x
            assert logo.w <= int(row.w * 0.35)
    plain = lineup_layout(9, element, replace(style, show_logos=False))
    row = plain.rows[0]
    parts = {p.kind: p for p in plain.parts(row)}
    assert "logo" not in parts and parts["name"].w == row.w


def test_render_is_1080x1920_jpeg(fonts: FontLibrary):
    template = default_template()
    data = sample_data(6, template)
    assets = {"club_logo": _png(), "qr": _png((50, 50), (0, 0, 0))}
    for background in (_png((4000, 1000)), None):
        out = render(data, template, background, assets, fonts)
        image = Image.open(io.BytesIO(out))
        assert image.format == "JPEG"
        assert image.size == CANVAS


def test_render_without_background_fills_dark_blue(fonts: FontLibrary):
    template = replace(default_template(), darken=0)
    image = render_image(PosterData(texts={}, slots=()), template, None, {}, fonts)
    assert image.getpixel((5, 5)) == (0x1A, 0x1A, 0x2E)


def test_render_is_deterministic(fonts: FontLibrary):
    template = default_template()
    data = sample_data(3, template)
    assert render(data, template, None, {}, fonts) == render(data, template, None, {}, fonts)


def test_render_survives_hostile_input(fonts: FontLibrary):
    template = default_template()
    base = sample_data(100, template)
    slots = list(base.slots)
    slots[0] = replace(slots[0], name="ねこ🎧", logo=b"corrupt")
    slots[1] = replace(slots[1], name="X" * 80, logo=_png((10, 400)))
    data = replace(base, slots=tuple(slots), texts={**base.texts, "title": "ねこ🎧 " + "W" * 200})
    render(data, template, b"not an image", {"club_logo": b"bad", "qr": b"bad"}, fonts)
    few = replace(data, slots=tuple(slots[:3]))
    render(few, template, None, {}, fonts)


def _logo_columns(image: Image.Image, count: int, template) -> list[bytes]:
    element, style = _lineup(template)
    layout = lineup_layout(count, element, style)
    regions = []
    for row in layout.rows:
        logo = next(p for p in layout.parts(row) if p.kind == "logo")
        right = row.x + row.w
        regions.append(image.crop((logo.x, row.y, right, row.y + row.h)).tobytes())
    return regions


@pytest.mark.parametrize("count", [3, 20])
def test_long_name_does_not_enter_logo_area(fonts: FontLibrary, count: int):
    template = default_template()
    black = _png((1080, 1920), (0, 0, 0))
    base = sample_data(count, template)
    slots = tuple(replace(s, logo=None) for s in base.slots)
    short = replace(base, slots=slots)
    long = replace(base, slots=tuple(replace(s, name="W" * 80) for s in slots))
    one = render_image(short, template, black, {}, fonts)
    two = render_image(long, template, black, {}, fonts)
    assert one.tobytes() != two.tobytes()
    assert _logo_columns(one, count, template) == _logo_columns(two, count, template)
