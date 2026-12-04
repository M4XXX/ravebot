import hashlib
import io
import time
from dataclasses import replace

import pytest
from PIL import Image, ImageChops, ImageStat

from bot.poster.data import PosterData, sample_data
from bot.poster.fonts import FontLibrary
from bot.poster.render import (
    Box,
    _part_color,
    _time_color,
    lineup_layout,
    part_boxes,
    render,
    render_image,
)
from bot.poster.template import CANVAS, Element, LineupPart, default_template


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


# --- effects, lines and frames ---

DEFAULT_RENDER_SHA256 = "567ac354df22a1b0ab07dbea789dbd33e56395b8a517db1e002223806f666202"


def test_default_render_is_unchanged(fonts: FontLibrary):
    # Refactor guard: regenerate only on a deliberate rendering change.
    template = default_template()
    image = render_image(sample_data(6, template), template, None, {}, fonts)
    assert hashlib.sha256(image.tobytes()).hexdigest() == DEFAULT_RENDER_SHA256


def _title(template):
    return next(e for e in template.elements if e.type == "title")


def _plain(fonts, template, count=6):
    return render_image(sample_data(count, template), template, None, {}, fonts)


def test_explicit_default_effect_keys_render_like_defaults(fonts: FontLibrary):
    base = default_template()
    explicit = _with_element(
        base, _title(base).id, thickness=4, radius=0, glow=0, glow_color="", shadow=False,
        shadow_x=4, shadow_y=4, shadow_blur=4, shadow_color="#000000", shadow_opacity=60,
        gradient=False, gradient_color="#FFFFFF", gradient_angle=90,
    )
    assert _plain(fonts, base).tobytes() == _plain(fonts, explicit).tobytes()


def test_title_with_effects_differs_only_near_title_box(fonts: FontLibrary):
    base = default_template()
    title = _title(base)
    glow = 20
    fancy = _with_element(
        base, title.id, glow=glow, shadow=True, gradient=True, gradient_color="#FF00AA",
    )
    plain, styled = _plain(fonts, base), _plain(fonts, fancy)
    assert styled.size == CANVAS == (1080, 1920)
    bbox = ImageChops.difference(plain, styled).getbbox()
    assert bbox is not None
    margin = 3 * glow + 20  # glow tails plus the shadow offset and blur
    left, top, right, bottom = bbox
    assert left >= title.x - margin and top >= title.y - margin
    assert right <= title.x + title.w + margin and bottom <= title.y + title.h + margin


def _shape(template, **fields):
    shape = Element(id="s1", type=fields.pop("type"), x=100, y=100, w=400, h=60, **fields)
    return replace(template, elements=template.elements + (shape,))


def test_line_draws_thickness_rows_at_vertical_centre(fonts: FontLibrary):
    base = default_template()
    template = _shape(base, type="line", color="#FF0000", thickness=6)
    plain, image = _plain(fonts, base), _plain(fonts, template)
    changed = ImageChops.difference(plain, image).getbbox()
    top = 100 + (60 - 6) // 2
    assert changed == (100, top, 500, top + 6)
    for y in range(top, top + 6):
        assert image.getpixel((300, y)) == (255, 0, 0)


def test_line_thicker_than_box_keeps_thickness_and_clips_to_canvas(fonts: FontLibrary):
    base = default_template()
    template = _shape(base, type="line", color="#FF0000", thickness=40)
    image = _plain(fonts, template)
    top = 100 + (60 - 40) // 2
    assert image.getpixel((300, top)) == (255, 0, 0)
    assert image.getpixel((300, top + 39)) == (255, 0, 0)
    edge = replace(template.elements[-1], x=-50, y=-10, w=2000, h=20, thickness=40)
    image = _plain(fonts, replace(base, elements=base.elements + (edge,)))
    assert image.size == CANVAS


def test_frame_colours_edge_not_centre_and_radius_clears_corner(fonts: FontLibrary):
    base = default_template()
    plain = _plain(fonts, base)
    square = _plain(fonts, _shape(base, type="frame", color="#00FF00", thickness=5))
    assert square.getpixel((100, 100)) == (0, 255, 0)
    assert square.getpixel((300, 102)) == (0, 255, 0)
    assert square.getpixel((499, 159)) == (0, 255, 0)
    assert square.getpixel((300, 130)) == plain.getpixel((300, 130))
    rounded = _plain(fonts, _shape(base, type="frame", color="#00FF00", thickness=5, radius=20))
    assert rounded.getpixel((100, 100)) == plain.getpixel((100, 100))
    assert rounded.getpixel((300, 102)) == (0, 255, 0)


def test_shapes_touching_canvas_edge_with_max_glow_render(fonts: FontLibrary):
    base = default_template()
    for kind in ("line", "frame"):
        shape = Element(id="s1", type=kind, x=0, y=0, w=1080, h=1920, glow=40, shadow=True,
                        gradient=True, color="#FFFFFF")
        template = replace(base, elements=base.elements + (shape,))
        assert _plain(fonts, template).size == CANVAS


def test_shape_with_glow_lights_outside_the_shape(fonts: FontLibrary):
    base = default_template()
    plain = _plain(fonts, base)
    glowing = _plain(fonts, _shape(base, type="frame", color="#00FF00", thickness=4, glow=12))
    assert glowing.getpixel((90, 130)) != plain.getpixel((90, 130))


def test_disabled_shape_draws_nothing(fonts: FontLibrary):
    base = default_template()
    for kind in ("line", "frame"):
        template = _shape(base, type=kind, color="#FF0000", enabled=False, glow=20)
        assert _plain(fonts, template).tobytes() == _plain(fonts, base).tobytes()


def test_lineup_with_effects_renders_12_djs_fast(fonts: FontLibrary):
    base = default_template()
    lineup = next(e for e in base.elements if e.type == "lineup")
    template = _with_element(
        base, lineup.id, glow=40, shadow=True, gradient=True, gradient_color="#FF00AA",
    )
    data = sample_data(12, template)
    start = time.perf_counter()
    image = render_image(data, template, None, {}, fonts)
    assert time.perf_counter() - start < 2
    assert image.tobytes() != _plain(fonts, base, 12).tobytes()


def test_lineup_glow_uses_lineup_colour_when_glow_colour_empty(fonts: FontLibrary):
    base = default_template()
    lineup = next(e for e in base.elements if e.type == "lineup")
    template = _with_element(base, lineup.id, glow=15, color="#FF0000", glow_color="")
    image = _plain(fonts, template, 4)
    plain = _plain(fonts, _with_element(base, lineup.id, color="#FF0000"), 4)
    diff = ImageChops.difference(image, plain)
    assert diff.getbbox() is not None
    r, g, b = ImageStat.Stat(diff).sum
    assert r > 0 and g == 0 and b == 0  # lit only in the lineup colour (screen on red)


# --- lineup parts and time colours ---

def _part(kind, x=0, w=25, **fields):
    return LineupPart(kind=kind, x=x, w=w, **fields)


FOUR_COLUMNS = (
    _part("time", 0, 20), _part("name", 20, 40), _part("genre", 60, 25), _part("logo", 85, 15),
)
GENRE_BELOW = (
    _part("time", 0, 20), _part("name", 20, 60), _part("genre", place="below"),
    _part("logo", 80, 20),
)
STACKED = (
    _part("time", place="above"), _part("name", 0, 80, align="center"),
    _part("genre", place="below"), _part("logo", 80, 20, align="right"),
)
ONE_OFF = (
    _part("time", 0, 20, enabled=False), _part("name", 20, 60), _part("genre", place="below"),
    _part("logo", 80, 20),
)
THIN = (
    _part("time", 0, 1), _part("name", 1, 1), _part("genre", 2, 1), _part("logo", 3, 1),
)


def _parts_style(parts, **fields):
    _, style = _lineup()
    return replace(style, parts=parts, **fields)


def _parts_template(parts, base=None, **fields):
    base = base or default_template()
    return replace(base, lineup=replace(base.lineup, parts=parts, **fields))


def _box_inside(part, row: Box) -> bool:
    return (
        part.w >= 0 and part.h >= 0
        and row.x <= part.x and part.x + part.w <= row.x + row.w
        and row.y <= part.y and part.y + part.h <= row.y + row.h
    )


@pytest.mark.parametrize("count", [1, 9, 100])
@pytest.mark.parametrize("parts", [FOUR_COLUMNS, GENRE_BELOW, STACKED, ONE_OFF, THIN])
def test_parts_boxes_inside_row(count, parts):
    element, _ = _lineup()
    style = _parts_style(parts)
    layout = lineup_layout(count, element, style)
    enabled = {p.kind for p in parts if p.enabled}
    for row in layout.rows:
        boxes = part_boxes(row, style, layout.name_size, layout.detail_size)
        assert {b.kind for b in boxes} == enabled
        for box in boxes:
            assert _box_inside(box, row), (count, box, row)


def test_part_column_geometry_in_pixels():
    style = _parts_style(FOUR_COLUMNS)
    style = replace(style, parts=(_part("time", 10, 30),) + style.parts[1:])
    row = Box("row", 40, 500, 1000, 200)
    boxes = {b.kind: b for b in part_boxes(row, style, 80, 40)}
    assert (boxes["time"].x, boxes["time"].w) == (140, 300)
    assert boxes["time"].size == 80 and boxes["genre"].size == 40
    assert boxes["logo"].size == 0


def test_stacked_parts_share_name_column_in_order():
    style = _parts_style(STACKED)
    row = Box("row", 40, 500, 1000, 200)
    boxes = {b.kind: b for b in part_boxes(row, style, 80, 40)}
    name, time_box, genre = boxes["name"], boxes["time"], boxes["genre"]
    for box in (time_box, genre):
        assert (box.x, box.w, box.align) == (name.x, name.w, "center")
        assert box.size == 40
    assert time_box.y + time_box.h <= name.y
    assert name.y + name.h <= genre.y


def test_stack_taller_than_row_is_scaled_into_it():
    style = _parts_style(STACKED)
    row = Box("row", 0, 0, 1000, 60)
    boxes = sorted(
        (b for b in part_boxes(row, style, 80, 40) if b.kind != "logo"), key=lambda b: b.y
    )
    assert [b.kind for b in boxes] == ["time", "name", "genre"]
    for upper, lower in zip(boxes, boxes[1:], strict=False):
        assert upper.y + upper.h <= lower.y
    assert all(_box_inside(b, row) for b in boxes)


@pytest.mark.parametrize("align", ["left", "center", "right"])
def test_logo_part_is_square_and_aligned(align):
    parts = FOUR_COLUMNS[:3] + (_part("logo", 70, 30, align=align),)
    style = _parts_style(parts)
    row = Box("row", 0, 100, 1000, 150)
    logo = next(b for b in part_boxes(row, style, 80, 40) if b.kind == "logo")
    side = min(300, 150 - 16)
    assert (logo.w, logo.h) == (side, side)
    expected = {"left": 700, "center": 700 + (300 - side) // 2, "right": 1000 - side}[align]
    assert logo.x == expected
    assert logo.y == 100 + (150 - side) // 2
    narrow = _parts_style(FOUR_COLUMNS[:3] + (_part("logo", 90, 5, align=align),))
    logo = next(b for b in part_boxes(row, narrow, 80, 40) if b.kind == "logo")
    assert (logo.w, logo.h) == (50, 50)


def test_time_colours():
    element, _ = _lineup()
    element = replace(element, color="#FFFFFF")
    style = _parts_style(FOUR_COLUMNS, time_colors=("#FF0000", "#0000FF"), time_run=2)
    colours = [_time_color(style, element, i) for i in range(6)]
    assert colours == ["#FF0000", "#FF0000", "#0000FF", "#0000FF", "#FF0000", "#FF0000"]
    own = (_part("time", 0, 20, color="#00FF00"),) + FOUR_COLUMNS[1:]
    assert _time_color(_parts_style(own), element, 3) == "#00FF00"
    assert _time_color(_parts_style(FOUR_COLUMNS), element, 3) == "#FFFFFF"


def test_genre_follows_time_colour():
    element, _ = _lineup()
    element = replace(element, color="#FFFFFF")
    parts = FOUR_COLUMNS[:2] + (_part("genre", 60, 25, color="#00FF00"), FOUR_COLUMNS[3])
    style = _parts_style(parts, time_colors=("#FF0000", "#0000FF"))
    assert _part_color(style, element, "genre", 1) == "#00FF00"
    assert _part_color(style, element, "name", 1) == "#FFFFFF"
    follows = replace(style, genre_follows_time=True)
    assert _part_color(follows, element, "genre", 1) == "#0000FF"
    assert _part_color(follows, element, "time", 0) == "#FF0000"


def _only_lineup(template):
    elements = tuple(replace(e, enabled=e.type == "lineup") for e in template.elements)
    return replace(template, elements=elements, darken=0)


def _lineup_ink(fonts, template, count=4):
    off = replace(template, elements=tuple(replace(e, enabled=False) for e in template.elements))
    image = _plain(fonts, template, count)
    return image, ImageChops.difference(image, _plain(fonts, off, count)).getbbox()


def test_right_aligned_name_differs_and_stays_in_row(fonts: FontLibrary):
    def names(align):
        parts = tuple(
            replace(p, enabled=p.kind == "name", align=align) for p in GENRE_BELOW
        )
        return _only_lineup(_parts_template(parts))

    left_image, left_ink = _lineup_ink(fonts, names("left"))
    right_image, right_ink = _lineup_ink(fonts, names("right"))
    assert left_image.tobytes() != right_image.tobytes()
    element, style = _lineup(names("right"))
    layout = lineup_layout(4, element, style)
    for ink in (left_ink, right_ink):
        assert ink is not None
        left, top, right, bottom = ink
        column_x = layout.rows[0].x + layout.rows[0].w * 20 // 100
        assert left >= column_x and right <= column_x + layout.rows[0].w * 60 // 100
        assert top >= layout.rows[0].y and bottom <= layout.rows[-1].y + layout.rows[-1].h
    assert right_ink[2] > left_ink[2]


def test_parts_render_empty_genre_and_disabled_name(fonts: FontLibrary):
    template = _parts_template(STACKED)
    data = sample_data(9, template)
    no_genre = replace(data, slots=tuple(replace(s, genre="", name="W" * 80) for s in data.slots))
    render_image(no_genre, template, None, {}, fonts)
    no_name = tuple(replace(p, enabled=p.kind != "name") for p in STACKED)
    render_image(data, _parts_template(no_name), None, {}, fonts)
    genre_only = _only_lineup(_parts_template(
        tuple(replace(p, enabled=p.kind == "genre") for p in FOUR_COLUMNS)
    ))
    blank = replace(data, slots=tuple(replace(s, genre="") for s in data.slots))
    assert _lineup_ink_of(fonts, genre_only, blank) is None


def _lineup_ink_of(fonts, template, data):
    off = replace(template, elements=tuple(replace(e, enabled=False) for e in template.elements))
    image = render_image(data, template, None, {}, fonts)
    return ImageChops.difference(image, render_image(data, off, None, {}, fonts)).getbbox()


@pytest.mark.parametrize("count", [1, 9, 100])
def test_parts_render_with_effects_and_many_djs(fonts: FontLibrary, count):
    base = default_template()
    lineup = next(e for e in base.elements if e.type == "lineup")
    template = _parts_template(
        STACKED, _with_element(base, lineup.id, glow=10, shadow=True, gradient=True),
        time_colors=("#FF0000", "#0000FF"),
    )
    data = sample_data(count, template)
    data = replace(data, slots=tuple(replace(s, name="W" * 60) for s in data.slots))
    assert render_image(data, template, None, {}, fonts).size == CANVAS


def test_parts_template_differs_from_legacy(fonts: FontLibrary):
    base = default_template()
    assert _plain(fonts, base).tobytes() != _plain(fonts, _parts_template(FOUR_COLUMNS)).tobytes()


def test_draw_uses_time_colour(fonts: FontLibrary, monkeypatch):
    from bot.poster import render as render_module

    parts = tuple(replace(p, enabled=p.kind == "time") for p in FOUR_COLUMNS)
    template = _only_lineup(_parts_template(parts))
    calls = []

    def green(style, element, index):
        calls.append(index)
        return "#00FF00"

    monkeypatch.setattr(render_module, "_time_color", green)
    image = _plain(fonts, template, 4)
    assert sorted(set(calls)) == [0, 1, 2, 3]
    assert (0, 255, 0) in {c for _, c in image.getcolors(1 << 20)}


# --- image elements and the image title ---

def _red(size=(40, 20)) -> bytes:
    return _png(size, (255, 0, 0))


def _image_element(asset: int = 4) -> Element:
    return Element(id="img1", type="image", x=100, y=700, w=400, h=400, asset=asset)


def _with_image(template, asset: int = 4):
    return replace(template, elements=(*template.elements, _image_element(asset)))


def _render(fonts, template, assets):
    return render_image(sample_data(6, template), template, None, assets, fonts)


def test_image_element_draws_fitted_and_centred_inside_its_box(fonts: FontLibrary):
    base = default_template()
    plain = _render(fonts, base, {})
    drawn = _render(fonts, _with_image(base), {"image:4": _red()})
    bbox = ImageChops.difference(plain, drawn).getbbox()
    # 40x20 scaled into 400x400: 400 x 200, centred vertically.
    assert bbox == (100, 800, 500, 1000)
    assert drawn.getpixel((300, 900)) == (255, 0, 0)


@pytest.mark.parametrize(
    ("asset", "assets"),
    [(0, {"image:4": b"x"}), (4, {}), (4, {"image:4": b"junk"}), (4, {"image:5": b"x"})],
)
def test_image_element_without_usable_image_draws_nothing(fonts, asset, assets):
    base = default_template()
    plain = _render(fonts, base, {})
    assert _render(fonts, _with_image(base, asset), assets).tobytes() == plain.tobytes()


def _image_title(template, asset: int = 4):
    return _with_element(template, _title(template).id, source="image", asset=asset)


def test_image_title_shows_the_image_without_text(fonts: FontLibrary):
    base = default_template()
    title = _title(base)
    tpl = _image_title(base)
    png = _red((100, 50))
    drawn = _render(fonts, tpl, {"image:4": png})
    plain = _render(fonts, base, {})
    left, top, right, bottom = ImageChops.difference(plain, drawn).getbbox()
    assert left >= title.x and top >= title.y
    assert right <= title.x + title.w and bottom <= title.y + title.h
    box = (title.x, title.y, title.x + title.w, title.y + title.h)
    pasted = _region(drawn, box)
    assert pasted.getpixel((title.w // 2, title.h // 2)) == (255, 0, 0)


def test_image_title_ink_is_only_the_image(fonts: FontLibrary):
    base = default_template()
    title = _title(base)
    off = _with_element(base, title.id, enabled=False)
    tpl = _image_title(base)
    img = _red((100, 50))
    as_title = _render(fonts, tpl, {"image:4": img})
    as_element = _render(
        fonts,
        replace(off, elements=(*off.elements, Element(
            id="img1", type="image", x=title.x, y=title.y, w=title.w, h=title.h, asset=4))),
        {"image:4": img},
    )
    assert as_title.tobytes() == as_element.tobytes()


@pytest.mark.parametrize("assets", [{}, {"image:4": b"junk"}])
def test_image_title_falls_back_to_the_text_title(fonts, assets):
    base = default_template()
    assert _render(fonts, _image_title(base), assets).tobytes() == _plain(fonts, base).tobytes()
    assert _render(fonts, _image_title(base, 0), {"image:4": _red()}).tobytes() == (
        _plain(fonts, base).tobytes()
    )


def test_image_title_draws_no_glow(fonts: FontLibrary):
    base = default_template()
    tpl = _image_title(base)
    glowing = _with_element(tpl, _title(tpl).id, glow=30, shadow=True)
    assets = {"image:4": _red((100, 50))}
    assert _render(fonts, glowing, assets).tobytes() == _render(fonts, tpl, assets).tobytes()
