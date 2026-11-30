"""Render a sample event poster with the real poster renderer (for the README).

Run from the repository root:
    uv run python docs/assets/src/render_poster.py OUT.jpg

Default template, six sample DJs with generated logos, and a generated neon background
(no photo is shipped), with a sample footer text. Club logo and QR code stay empty.
"""
import dataclasses
import io
import sys

from PIL import Image, ImageDraw, ImageFilter

from bot.poster.data import sample_data
from bot.poster.fonts import FontLibrary
from bot.poster.render import render_image
from bot.poster.template import default_template

W, H = 1080, 1920


def background() -> bytes:
    """A dark purple gradient with a few blurred neon lights."""
    image = Image.new("RGB", (W, H))
    draw = ImageDraw.Draw(image)
    for y in range(H):
        t = y / H
        draw.line([(0, y), (W, y)], fill=(int(30 + 40 * t), int(10 + 8 * t), int(70 + 50 * t)))
    lights = Image.new("RGB", (W, H))
    glow = ImageDraw.Draw(lights)
    for (x, y, r), colour in zip(
        ((180, 300, 260), (900, 650, 320), (300, 1350, 300), (860, 1700, 240)),
        ((124, 92, 255), (42, 212, 255), (255, 70, 180), (124, 92, 255)),
        strict=True,
    ):
        glow.ellipse((x - r, y - r, x + r, y + r), fill=colour)
    lights = lights.filter(ImageFilter.GaussianBlur(140))
    image = Image.blend(image, lights, 0.45)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


template = default_template()
template = dataclasses.replace(
    template,
    elements=tuple(
        dataclasses.replace(e, text="Stream on twitch.tv/ravegalaxy") if e.id == "footer" else e
        for e in template.elements
    ),
)
fonts = FontLibrary()
poster = render_image(sample_data(6, template), template, background(), {}, fonts)
poster.resize((W // 2, H // 2), Image.Resampling.LANCZOS).save(sys.argv[1], quality=88)
