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


def _big_png(width: int, height: int) -> bytes:
    out = io.BytesIO()
    Image.new("1", (width, height), 1).save(out, "PNG")
    return out.getvalue()


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_images_above_the_pixel_cap_are_rejected_before_decoding(monkeypatch):
    from bot.poster import render as render_module

    huge = _big_png(12000, 12000)  # 144 MP
    loads = []
    original = Image.Image.load

    def counting_load(self):
        loads.append(self.size)
        return original(self)

    monkeypatch.setattr(Image.Image, "load", counting_load)
    assert render_module._open(huge, render_module.BACKGROUND_MAX_PIXELS) is None
    assert render_module._open(huge, render_module.LOGO_MAX_PIXELS) is None
    assert (12000, 12000) not in loads
    medium = _big_png(5000, 5000)  # 25 MP: a background, but too big for a logo
    assert render_module._open(medium, render_module.LOGO_MAX_PIXELS) is None
    assert render_module._open(medium, render_module.BACKGROUND_MAX_PIXELS) is not None


@pytest.mark.parametrize("size", [(1, 12001), (12001, 1)])
def test_images_with_a_side_above_12000_px_are_rejected_before_decoding(monkeypatch, size):
    from bot.poster import render as render_module

    thin = _big_png(*size)
    monkeypatch.setattr(
        "PIL.ImageFile.ImageFile.load", lambda self: pytest.fail("decoded")
    )
    assert render_module._open(thin, render_module.BACKGROUND_MAX_PIXELS) is None
    assert render_module._open(thin, render_module.LOGO_MAX_PIXELS) is None


def test_a_side_of_12000_px_is_decoded():
    from bot.poster import render as render_module

    thin = _big_png(1, 12000)
    assert render_module._open(thin, render_module.LOGO_MAX_PIXELS) is not None


def test_only_known_image_formats_are_decoded():
    from bot.poster import render as render_module

    out = io.BytesIO()
    Image.new("RGB", (20, 20), (1, 2, 3)).save(out, "BMP")
    assert render_module._open(out.getvalue(), render_module.LOGO_MAX_PIXELS) is None
    assert render_module._open(_png(), render_module.LOGO_MAX_PIXELS) is not None


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_render_skips_huge_images(fonts: FontLibrary):
    template = replace(default_template(), darken=0)
    huge = _big_png(12000, 12000)
    data = sample_data(2, template)
    data = replace(data, slots=tuple(replace(s, logo=huge) for s in data.slots))
    image = render_image(data, template, huge, {"club_logo": huge, "qr": huge}, fonts)
    assert image.getpixel((5, 5)) == (0x1A, 0x1A, 0x2E)
    club = next(e for e in template.elements if e.id == "club_logo")
    assert image.getpixel((club.x + club.w // 2, club.y + club.h // 2)) == (0x1A, 0x1A, 0x2E)


def test_fitting_loads_few_font_sizes(fonts: FontLibrary):
    """Each loaded size of a big fallback font costs megabytes: probe sizes are estimated."""
    from bot.poster.render import _Text

    text = _Text(fonts, outline=True)
    box = Box("name", 0, 0, 304, 110)
    finals = set()
    for n in range(20):
        line = text.fit("ねこ" * (1 + n % 7), "michroma", 88, 44, box, True)
        assert line is not None and text.fits(line, box)
        finals.add(line.size)
    jp_sizes = {size for font_id, size in text.cache if font_id == "noto_sans_jp"}
    assert len(jp_sizes) <= len(finals) + 2, (sorted(jp_sizes), sorted(finals))


# --- frosted glass and detail above ---

def _noise_png() -> bytes:
    import random

    rng = random.Random(1)
    image = Image.new("RGB", CANVAS)
    image.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256))
                   for _ in range(CANVAS[0] * CANVAS[1])])
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _with_element(template, element_id: str, **changes):
    elements = tuple(
        replace(e, **changes) if e.id == element_id else e for e in template.elements
    )
    return replace(template, elements=elements)


def _frost_target(template):
    return next(e for e in template.elements if e.type == "date")


def _region(image: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    return image.crop(box)


def test_frost_changes_only_the_frosted_area(fonts: FontLibrary):
    base = default_template()
    target = _frost_target(base)
    background = _noise_png()
    plain = render_image(sample_data(8, base), base, background, {}, fonts)
    frosted = render_image(
        sample_data(8, base), _with_element(base, target.id, frost=True), background, {}, fonts
    )
    margin = 12
    area = (target.x - margin, target.y - margin,
            target.x + target.w + margin, target.y + target.h + margin)
    from PIL import ImageChops

    diff = ImageChops.difference(plain, frosted)
    assert diff.getbbox() is not None
    left, top, right, bottom = diff.getbbox()
    assert left >= area[0] and top >= area[1] and right <= area[2] and bottom <= area[3]
    centre = (target.x + target.w // 2, target.y + 4, target.x + target.w // 2 + 20, target.y + 24)
    assert _region(plain, centre).tobytes() != _region(frosted, centre).tobytes()


def test_frost_tone_brightens_and_darkens(fonts: FontLibrary):
    from PIL import ImageStat

    base = default_template()
    target = _frost_target(base)
    background = _noise_png()
    box = (target.x, target.y, target.x + target.w, target.y + target.h)

    def mean(tone: int) -> float:
        template = _with_element(base, target.id, frost=True, frost_tone=tone)
        image = render_image(sample_data(8, base), template, background, {}, fonts)
        return ImageStat.Stat(image.crop(box).convert("L")).mean[0]

    assert mean(100) > mean(-100)


def test_frost_at_canvas_edge_is_clipped(fonts: FontLibrary):
    base = default_template()
    target = _frost_target(base)
    template = _with_element(base, target.id, frost=True, x=0, y=0, w=300, h=100)
    image = render_image(sample_data(8, base), template, _noise_png(), {}, fonts)
    assert image.size == CANVAS


def test_disabled_element_has_no_frost(fonts: FontLibrary):
    base = default_template()
    target = _frost_target(base)
    background = _noise_png()
    off = _with_element(base, target.id, enabled=False)
    off_frost = _with_element(base, target.id, enabled=False, frost=True)
    a = render_image(sample_data(8, base), off, background, {}, fonts)
    b = render_image(sample_data(8, base), off_frost, background, {}, fonts)
    assert a.tobytes() == b.tobytes()


def test_detail_above_puts_detail_box_over_name():
    element, style = _lineup()
    row = lineup_layout(4, element, style).rows[0]
    default = {p.kind: p for p in lineup_layout(4, element, style).parts(row)}
    assert default["name"].y < default["detail"].y
    above_layout = lineup_layout(4, element, replace(style, detail_above=True))
    above = {p.kind: p for p in above_layout.parts(row)}
    assert above["detail"].y < above["name"].y
    assert (above["detail"].h, above["name"].h) == (default["detail"].h, default["name"].h)
    assert above["name"].y - (above["detail"].y + above["detail"].h) == 2
