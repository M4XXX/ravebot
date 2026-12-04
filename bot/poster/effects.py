"""Poster effects: drop shadow, glow and gradient fill, all painted from an L mask.

Pillow only. Masks are canvas sized (255 where the element has ink); the heavy work
(blur, screen blend) is limited to the mask's bounding box plus the blur reach.
"""
import math
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageFilter

from bot.poster.template import Element

GLOW_GAIN = 2  # brightens the blurred mask so thin strokes still glow
BLUR_REACH = 3  # a Gaussian is negligible beyond this many radii


@dataclass(frozen=True)
class Effects:
    glow: int
    glow_color: str
    shadow: bool
    shadow_x: int
    shadow_y: int
    shadow_blur: int
    shadow_color: str
    shadow_opacity: int
    gradient: bool
    gradient_color: str
    gradient_angle: int


def effects_of(element: Element) -> Effects | None:
    """The element's effects, or None when none is switched on."""
    if element.glow == 0 and not element.shadow and not element.gradient:
        return None
    return Effects(
        glow=element.glow,
        glow_color=element.glow_color,
        shadow=element.shadow,
        shadow_x=element.shadow_x,
        shadow_y=element.shadow_y,
        shadow_blur=element.shadow_blur,
        shadow_color=element.shadow_color,
        shadow_opacity=element.shadow_opacity,
        gradient=element.gradient,
        gradient_color=element.gradient_color,
        gradient_angle=element.gradient_angle,
    )


def paint_behind(canvas: Image.Image, mask: Image.Image, fx: Effects, own_color: str) -> None:
    """Paint the drop shadow, then the glow, of mask into canvas (in place)."""
    if mask.getbbox() is None:
        return
    if fx.shadow:
        _paint_shadow(canvas, mask, fx)
    if fx.glow:
        _paint_glow(canvas, mask, fx.glow_color or own_color, fx.glow)


def _paint_shadow(canvas: Image.Image, mask: Image.Image, fx: Effects) -> None:
    shifted = Image.new("L", mask.size, 0)
    shifted.paste(mask, (fx.shadow_x, fx.shadow_y))
    if fx.shadow_blur:
        shifted = _blurred(shifted, fx.shadow_blur)
    alpha = fx.shadow_opacity / 100
    shifted = shifted.point([round(value * alpha) for value in range(256)])
    canvas.paste(fx.shadow_color, mask=shifted)


def _paint_glow(canvas: Image.Image, mask: Image.Image, color: str, radius: int) -> None:
    box = _reach(mask, radius)
    if box is None:
        return
    area = canvas.crop(box)
    halo = mask.crop(box).filter(ImageFilter.GaussianBlur(radius))
    halo = halo.point([min(255, value * GLOW_GAIN) for value in range(256)])
    lit = ImageChops.screen(area, Image.new("RGB", area.size, color))
    area.paste(lit, mask=halo)
    canvas.paste(area, box[:2])


def _reach(mask: Image.Image, radius: int) -> tuple[int, int, int, int] | None:
    """Mask bounding box grown by the blur reach, clipped to the mask."""
    bbox = mask.getbbox()
    if bbox is None:
        return None
    grow = BLUR_REACH * radius + 1
    return (
        max(bbox[0] - grow, 0), max(bbox[1] - grow, 0),
        min(bbox[2] + grow, mask.width), min(bbox[3] + grow, mask.height),
    )


def _blurred(mask: Image.Image, radius: int) -> Image.Image:
    box = _reach(mask, radius)
    if box is None:
        return mask
    out = Image.new("L", mask.size, 0)
    out.paste(mask.crop(box).filter(ImageFilter.GaussianBlur(radius)), box[:2])
    return out


def paint_gradient(
    canvas: Image.Image,
    mask: Image.Image,
    box: tuple[int, int, int, int],
    fx: Effects,
    own_color: str,
) -> None:
    """Paste a gradient from own_color to fx.gradient_color across box, through mask.

    Angle 0 runs left to right, 90 top to bottom; the first and last pixel line of the
    box carry exactly the two colours (at 0 and 90 degrees).
    """
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return
    ramp = _ramp((width, height), fx.gradient_angle)
    fill = Image.composite(
        Image.new("RGB", ramp.size, fx.gradient_color), Image.new("RGB", ramp.size, own_color),
        ramp,
    )
    canvas.paste(fill, (left, top), mask.crop(box))


def _ramp(size: tuple[int, int], angle: int) -> Image.Image:
    """L image, 0 at the start of the gradient direction and 255 at its end."""
    width, height = size
    cos, sin = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    # Pixel indices 0..width-1 and 0..height-1 span the ramp; extent is its length.
    extent = max(abs((width - 1) * cos) + abs((height - 1) * sin), 1e-9)
    # Distance along the direction of pixel (x, y), measured from the box centre.
    cx, cy = (width - 1) / 2, (height - 1) / 2
    # Source rows of linear_gradient hold their own index; sample row = t * 255.
    # Pillow maps pixel (x, y) to the source at its centre (+0.5 on both sides).
    scale = 255 / extent
    a, b = cos * scale, sin * scale
    base = 127.5 - (cx * cos + cy * sin) * scale
    # source_y(x, y) = a * (x + 0.5) + b * (y + 0.5) + c, with a pixel row k centred on k + 0.5
    c = base + 0.5 - (a + b) * 0.5
    source = Image.linear_gradient("L")
    ramp = source.transform(
        size, Image.Transform.AFFINE, (0, 0, 128, a, b, c), resample=Image.Resampling.BILINEAR
    )
    # Bilinear rounding can leave the ends one step short; pin them to exactly 0 and 255.
    return ramp.point([_pin_ends(value) for value in range(256)])


def _pin_ends(value: int) -> int:
    if value <= 1:
        return 0
    if value >= 254:
        return 255
    return round((value - 1) * 255 / 253)
