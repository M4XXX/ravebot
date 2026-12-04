
import pytest
from PIL import Image, ImageChops, ImageDraw

from bot.poster.effects import Effects, effects_of, paint_behind, paint_gradient
from bot.poster.template import Element


def _element(**changes) -> Element:
    return Element(id="e", type="title", x=0, y=0, w=10, h=10, **changes)


def _mask(size=(200, 200), box=(80, 80, 119, 119)) -> Image.Image:
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rectangle(box, fill=255)
    return mask


def test_effects_of_none_for_defaults():
    assert effects_of(_element()) is None


@pytest.mark.parametrize(
    "changes", [{"glow": 10}, {"shadow": True}, {"gradient": True}]
)
def test_effects_of_each_single_feature(changes):
    fx = effects_of(_element(**changes))
    assert isinstance(fx, Effects)
    for key, value in changes.items():
        assert getattr(fx, key) == value


def test_shadow_changes_pixels_only_at_offset_mask():
    canvas = Image.new("RGB", (200, 200), (255, 255, 255))
    before = canvas.copy()
    fx = effects_of(_element(shadow=True, shadow_x=10, shadow_y=6, shadow_blur=0,
                             shadow_opacity=100))
    paint_behind(canvas, _mask(), fx, "#FF0000")
    assert canvas.getpixel((129, 90)) == (0, 0, 0)
    assert canvas.getpixel((90, 90)) == (0, 0, 0)  # inside both mask and offset mask
    changed = ImageChops.difference(canvas, before).getbbox()
    assert changed == (90, 86, 130, 126)


def test_shadow_opacity_blends():
    canvas = Image.new("RGB", (200, 200), (200, 200, 200))
    fx = effects_of(_element(shadow=True, shadow_blur=0, shadow_opacity=50,
                             shadow_color="#000000"))
    paint_behind(canvas, _mask(), fx, "#FF0000")
    assert canvas.getpixel((100, 100)) == (100, 100, 100)


def test_black_mask_leaves_canvas_untouched():
    canvas = Image.new("RGB", (100, 100), (10, 20, 30))
    fx = effects_of(_element(shadow=True, glow=20))
    paint_behind(canvas, Image.new("L", (100, 100), 0), fx, "#FF0000")
    assert canvas.tobytes() == Image.new("RGB", (100, 100), (10, 20, 30)).tobytes()


def test_glow_lights_outside_and_stays_within_margin():
    glow = 12
    canvas = Image.new("RGB", (300, 300), (0, 0, 0))
    mask = _mask((300, 300), (130, 130, 169, 169))
    paint_behind(canvas, mask, effects_of(_element(glow=glow)), "#00FF00")
    assert canvas.getpixel((125, 150))[1] > 0  # just outside the shape
    # GaussianBlur(radius=glow) is negligible beyond 3 x glow; the extent is
    # glow px of reach plus a margin of 2 x glow for the tails.
    margin = 3 * glow
    bbox = ImageChops.difference(canvas, Image.new("RGB", canvas.size)).getbbox()
    assert bbox is not None
    left, top, right, bottom = bbox
    assert left >= 130 - margin and top >= 130 - margin
    assert right <= 170 + margin and bottom <= 170 + margin


def test_glow_uses_glow_color_else_own_color():
    mask = _mask()
    own = Image.new("RGB", (200, 200))
    paint_behind(own, mask, effects_of(_element(glow=10)), "#FF0000")
    assert own.getpixel((76, 100))[0] > 0 and own.getpixel((76, 100))[1:] == (0, 0)
    own_c = Image.new("RGB", (200, 200))
    paint_behind(own_c, mask, effects_of(_element(glow=10, glow_color="#0000FF")), "#FF0000")
    assert own_c.getpixel((76, 100))[2] > 0 and own_c.getpixel((76, 100))[:2] == (0, 0)


def test_glow_at_canvas_edge_does_not_raise():
    canvas = Image.new("RGB", (100, 100), (5, 5, 5))
    paint_behind(canvas, _mask((100, 100), (0, 0, 99, 99)), effects_of(_element(glow=40)),
                 "#FFFFFF")


def test_gradient_angle_zero_runs_left_to_right():
    canvas = Image.new("RGB", (100, 60), (0, 0, 0))
    mask = Image.new("L", (100, 60), 255)
    fx = effects_of(_element(gradient=True, gradient_color="#0000FF", gradient_angle=0))
    paint_gradient(canvas, mask, (0, 0, 100, 60), fx, "#FF0000")
    for y in (0, 30, 59):
        assert canvas.getpixel((0, y)) == (255, 0, 0)
        assert canvas.getpixel((99, y)) == (0, 0, 255)
    middle = canvas.getpixel((50, 10))
    assert 100 < middle[0] < 160 and 100 < middle[2] < 160


def test_gradient_angle_ninety_runs_top_to_bottom():
    canvas = Image.new("RGB", (60, 100), (0, 0, 0))
    mask = Image.new("L", (60, 100), 255)
    fx = effects_of(_element(gradient=True, gradient_color="#0000FF", gradient_angle=90))
    paint_gradient(canvas, mask, (0, 0, 60, 100), fx, "#FF0000")
    for x in (0, 30, 59):
        assert canvas.getpixel((x, 0)) == (255, 0, 0)
        assert canvas.getpixel((x, 99)) == (0, 0, 255)


def test_gradient_only_through_mask_and_inside_box():
    canvas = Image.new("RGB", (100, 100), (7, 7, 7))
    mask = _mask((100, 100), (20, 20, 79, 79))
    fx = effects_of(_element(gradient=True, gradient_angle=45))
    paint_gradient(canvas, mask, (30, 30, 70, 70), fx, "#FF0000")
    changed = ImageChops.difference(canvas, Image.new("RGB", (100, 100), (7, 7, 7))).getbbox()
    assert changed is not None
    assert changed[0] >= 30 and changed[1] >= 30 and changed[2] <= 70 and changed[3] <= 70


def test_gradient_box_beyond_canvas_does_not_raise():
    canvas = Image.new("RGB", (50, 50), (0, 0, 0))
    mask = Image.new("L", (50, 50), 255)
    fx = effects_of(_element(gradient=True, gradient_angle=200))
    paint_gradient(canvas, mask, (-20, -20, 90, 90), fx, "#FF0000")
    paint_gradient(canvas, mask, (10, 10, 11, 11), fx, "#FF0000")
