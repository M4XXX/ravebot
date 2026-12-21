"""Logo size, wide logos and the poster ratio."""
import io
import json
from dataclasses import replace

import pytest
from PIL import Image

from bot.poster.data import PosterData, SlotData, input_digest, sample_data
from bot.poster.fonts import FontLibrary
from bot.poster.render import LOGO_MIN_GAP, lineup_layout, render, render_image
from bot.poster.template import (
    RATIOS,
    Element,
    LineupPart,
    LineupStyle,
    Template,
    TemplateError,
    canvas_size,
    default_template,
    from_json,
    to_json,
)

RED = (255, 0, 0)
PARTS = (
    LineupPart("time", 0, 18),
    LineupPart("name", 20, 55),
    LineupPart("genre", 20, 55, place="below"),
    LineupPart("logo", 80, 20, align="center"),
)


@pytest.fixture(scope="module")
def fonts() -> FontLibrary:
    return FontLibrary()


def _logo(width: int, height: int, margin: int = 0, color=RED) -> bytes:
    """A filled box, with a transparent margin on the left and top."""
    out = io.BytesIO()
    image = Image.new("RGBA", (width + margin, height + margin))
    image.paste(color, (margin, margin, width + margin, height + margin))
    image.save(out, "PNG")
    return out.getvalue()


def _area(box: tuple[int, int, int, int]) -> int:
    return (box[2] - box[0]) * (box[3] - box[1])


def _template(**style) -> Template:
    """Only the lineup, on a black background."""
    base = default_template()
    elements = tuple(replace(e, enabled=e.type == "lineup") for e in base.elements)
    return replace(base, elements=elements, lineup=LineupStyle(**style), darken=90)


def _lineup(t: Template) -> Element:
    return next(e for e in t.elements if e.type == "lineup")


def _red_box(t: Template, fonts: FontLibrary, logos: list[bytes | None], name: str = "DJ"):
    """Bounding box of the red (logo) pixels of the rendered poster."""
    slots = tuple(SlotData(time="21:00", name=name, genre="", logo=logo) for logo in logos)
    image = render_image(PosterData(texts={}, slots=slots), t, None, {}, fonts)
    red, green, _blue = image.split()
    not_green = green.point(lambda v: 255 * (v < 60))
    mask = Image.composite(red, Image.new("L", image.size, 0), not_green)
    return mask.point(lambda v: 255 * (v > 200)).getbbox()


# --- logo size ---


@pytest.mark.parametrize("parts", [(), PARTS])
@pytest.mark.parametrize("count", [1, 3, 8, 12, 30])
def test_the_default_size_keeps_the_layout(parts, count) -> None:
    element = _lineup(default_template())
    layout = lineup_layout(count, element, LineupStyle(parts=parts))
    columns = 2 if count > 8 else 1
    row_w = (element.w - 32 * (columns - 1)) // columns
    row_h = min(element.h // -(-count // columns), 230)
    assert layout.row_h == row_h
    share = row_w * 20 // 100 if parts else int(row_w * 0.35)
    assert layout.logo_size == min(share, row_h - 16)


@pytest.mark.parametrize("parts", [(), PARTS])
def test_the_size_scales_and_rows_grow_only_with_room(parts) -> None:
    element = _lineup(default_template())

    def layout(count: int, size: int):
        return lineup_layout(count, element, LineupStyle(parts=parts, logo_scale=size))

    assert layout(3, 50).logo_size == round(layout(3, 100).logo_size / 2)
    big, normal = layout(3, 150), layout(3, 100)
    assert big.logo_size > normal.logo_size and big.row_h > normal.row_h
    assert (big.name_size, big.detail_size) == (normal.name_size, normal.detail_size)
    full = layout(8, 200)  # the rows already fill the lineup box
    assert full.row_h == layout(8, 100).row_h
    assert full.logo_size <= full.row_h - LOGO_MIN_GAP


@pytest.mark.parametrize("parts", [(), PARTS])
@pytest.mark.parametrize("wide", [False, True])
@pytest.mark.parametrize("count", [1, 3, 8, 9, 20, 100])
def test_big_rows_stay_inside_the_lineup(parts, wide, count) -> None:
    element = _lineup(default_template())
    style = LineupStyle(parts=parts, logo_scale=200, wide_logos=wide)
    layout = lineup_layout(count, element, style)
    for row in layout.rows:
        assert row.y >= element.y and row.y + row.h <= element.y + element.h


@pytest.mark.parametrize("parts", [(), PARTS])
def test_bigger_and_smaller_logos_are_drawn(fonts, parts) -> None:
    def width(size: int) -> int:
        t = _template(parts=parts, logo_scale=size)
        left, _, right, _ = _red_box(t, fonts, [_logo(100, 100)] * 2)
        return right - left

    assert width(50) < width(100) < width(150)


# --- wide logos ---


@pytest.mark.parametrize("parts", [(), PARTS])
def test_wide_logo_gets_the_area_of_a_square_one(fonts, parts) -> None:
    logo = [_logo(300, 100)]
    square = _red_box(_template(parts=parts), fonts, [_logo(100, 100)])
    off = _red_box(_template(parts=parts), fonts, logo)
    on = _red_box(_template(parts=parts, wide_logos=True, logo_max_width=60), fonts, logo)
    assert on[2] - on[0] > off[2] - off[0]
    assert off[3] - off[1] < on[3] - on[1] < square[3] - square[1]
    assert _area(on) == pytest.approx(_area(square), rel=0.03)


@pytest.mark.parametrize("parts", [(), PARTS])
def test_square_logos_do_not_change(fonts, parts) -> None:
    logo = [_logo(100, 100)]
    assert _red_box(_template(parts=parts), fonts, logo) == _red_box(
        _template(parts=parts, wide_logos=True), fonts, logo
    )


@pytest.mark.parametrize("parts", [(), PARTS])
def test_transparent_margins_do_not_count(fonts, parts) -> None:
    t = _template(parts=parts, wide_logos=True)
    assert _red_box(t, fonts, [_logo(300, 100, margin=80)]) == _red_box(
        t, fonts, [_logo(300, 100)]
    )


def test_an_invisible_logo_is_skipped(fonts) -> None:
    out = io.BytesIO()
    Image.new("RGBA", (50, 50)).save(out, "PNG")
    assert _red_box(_template(wide_logos=True), fonts, [out.getvalue()]) is None


@pytest.mark.parametrize("parts", [(), PARTS])
@pytest.mark.parametrize("side", ["left", "right"])
def test_logos_share_one_centre_line(fonts, parts, side) -> None:
    t = _template(parts=parts, wide_logos=True, logo_side=side)
    shapes = [_logo(400, 100), _logo(100, 100), _logo(60, 100)]
    centres = []
    for index, logo in enumerate(shapes):
        # The others stay in the picture (green) and take part in the alignment.
        logos: list[bytes | None] = [_logo(400, 100, color=(0, 255, 0))] * 3
        logos[index] = logo
        left, _, right, _ = _red_box(t, fonts, logos)
        centres.append((left + right) / 2)
        if index == 0 and not parts:
            row = lineup_layout(3, _lineup(t), t.lineup).rows[0]
            assert (left == row.x) if side == "left" else (right == row.x + row.w)
    assert max(centres) - min(centres) <= 1


@pytest.mark.parametrize("parts", [(), PARTS])
def test_the_largest_width_limits_wide_logos(fonts, parts) -> None:
    for percent in (10, 20, 30):
        t = _template(parts=parts, wide_logos=True, logo_scale=200, logo_max_width=percent)
        left, _, right, _ = _red_box(t, fonts, [_logo(1000, 100)])
        row_w = lineup_layout(1, _lineup(t), t.lineup).rows[0].w
        assert right - left == pytest.approx(row_w * percent / 100, abs=2)


@pytest.mark.parametrize("parts", [(), PARTS, tuple(
    replace(p, x=20, w=80) if p.kind == "logo" else
    replace(p, x=0, w=100) if p.kind == "name" else p for p in PARTS
)])
@pytest.mark.parametrize("count", [2, 10])
def test_wide_logo_stays_in_its_row(fonts, parts, count) -> None:
    t = _template(parts=parts, wide_logos=True, logo_scale=200)
    layout = lineup_layout(count, _lineup(t), t.lineup)
    for index in (0, count - 1):
        logos: list[bytes | None] = [None] * count
        logos[index] = _logo(1000, 60)
        row = layout.rows[index]
        left, top, right, bottom = _red_box(t, fonts, logos)
        assert row.x <= left and right <= row.x + row.w
        assert row.y <= top and bottom <= row.y + row.h


@pytest.mark.parametrize("parts", [(), PARTS])
def test_a_longer_name_leaves_less_room(fonts, parts) -> None:
    t = _template(parts=parts, wide_logos=True, logo_scale=200, logo_max_width=60)
    logo = [_logo(1000, 100)]
    short = _red_box(t, fonts, logo, "DJ")
    long = _red_box(t, fonts, logo, "A long DJ name here")
    assert short[0] < long[0]


@pytest.mark.parametrize("parts", [(), PARTS])
def test_wide_logo_never_covers_text(fonts, parts) -> None:
    """The poster without a logo and with one differ only right of the text."""
    t = _template(parts=parts, wide_logos=True, logo_scale=200)

    def draw(logo: bytes | None) -> Image.Image:
        slots = (SlotData(time="21:00", name="Some DJ", genre="Techno", logo=logo),)
        return render_image(PosterData(texts={}, slots=slots), t, None, {}, fonts)

    plain, logoed = draw(None), draw(_logo(1000, 100))
    bright = plain.convert("L").point(lambda v: 255 * (v > 60))
    text_right = bright.getbbox()[2]
    left = _red_box(t, fonts, [_logo(1000, 100)], "Some DJ")[0]
    assert left > text_right
    assert plain.crop((0, 0, text_right, 1920)).tobytes() == logoed.crop(
        (0, 0, text_right, 1920)).tobytes()


# --- ratio ---


def test_ratio_sizes() -> None:
    assert RATIOS == {"9:16": 1920, "2:3": 1620, "5:7": 1512, "3:4": 1440, "4:5": 1350}
    assert canvas_size(default_template()) == (1080, 1920)


def _with_ratio(ratio: str) -> Template:
    factor = RATIOS[ratio] / 1920
    base = default_template()
    return replace(base, ratio=ratio, elements=tuple(
        replace(e, y=int(e.y * factor), h=max(20, int(e.h * factor))) for e in base.elements
    ))


@pytest.mark.parametrize("ratio", list(RATIOS))
def test_poster_has_the_chosen_size(fonts, ratio) -> None:
    t = from_json(to_json(_with_ratio(ratio)))
    assert t.ratio == ratio
    image = Image.open(io.BytesIO(render(sample_data(6, t), t, _logo(1080, 1920), {}, fonts)))
    assert image.size == (1080, RATIOS[ratio])


def test_a_box_below_a_shorter_poster_is_refused() -> None:
    with pytest.raises(TemplateError, match="outside the poster"):
        from_json(to_json(replace(default_template(), ratio="4:5")))


# --- JSON ---


def test_defaults_are_not_stored_so_digests_hold(fonts) -> None:
    stored = json.loads(to_json(default_template()))
    assert "ratio" not in stored
    assert not {"logo_scale", "wide_logos", "logo_max_width"} & stored["lineup"].keys()
    t = default_template()
    changed = replace(t, lineup=replace(
        t.lineup, logo_scale=150, wide_logos=True, logo_max_width=50
    ))
    assert from_json(to_json(changed)) == changed
    data = sample_data(2, t)
    assert input_digest(data, t, {}, fonts) != input_digest(data, changed, {}, fonts)


@pytest.mark.parametrize("change", [
    {"ratio": "16:9"}, {"lineup": {"logo_scale": 49}}, {"lineup": {"logo_scale": 201}},
    {"lineup": {"wide_logos": 1}}, {"lineup": {"logo_max_width": 9}},
    {"lineup": {"logo_max_width": 61}},
])
def test_invalid_values_are_refused(change) -> None:
    data = json.loads(to_json(default_template()))
    data["lineup"] |= change.pop("lineup", {})
    with pytest.raises(TemplateError):
        from_json(json.dumps(data | change))
