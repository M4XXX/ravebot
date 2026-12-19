"""Tests for PosterService.cover_for: the Discord event cover from a poster version."""
import io
from dataclasses import replace

import pytest
from PIL import Image

from bot.db import posters as db_posters
from bot.poster.cover import COVER_SIZE
from bot.poster.template import default_template, to_json
from tests.notion.factories import make_event
from tests.services.test_posters import Env


@pytest.fixture
def env(monkeypatch) -> Env:
    return Env(monkeypatch)


def _background() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (900, 1200), "#336699").save(out, "JPEG")
    return out.getvalue()


async def _poster(env: Env, background: bytes | None) -> int:
    poster = await db_posters.create_poster(env.ctx.db, "ev1", "digest", 11, background, b"img")
    return poster.id


async def test_cover_is_a_jpeg_of_cover_size(env) -> None:
    pid = await _poster(env, _background())
    event = make_event(event_id="2026-12-05 Rave", genre="Techno", location="Main Hall")
    cover = await env.service.cover_for(pid, event, "michroma")
    assert cover is not None
    image = Image.open(io.BytesIO(cover))
    assert image.format == "JPEG" and image.size == COVER_SIZE


async def test_missing_background_copy_gives_none(env) -> None:
    pid = await _poster(env, None)
    assert await env.service.cover_for(pid, make_event(), "michroma") is None


async def test_event_without_genre_and_location_does_not_raise(env) -> None:
    pid = await _poster(env, _background())
    event = make_event(genre=None, location=None)
    cover = await env.service.cover_for(pid, event, "michroma")
    assert cover is not None and Image.open(io.BytesIO(cover)).size == COVER_SIZE


async def test_the_font_changes_the_cover(env) -> None:
    pid = await _poster(env, _background())
    covers = {
        await env.service.cover_for(pid, make_event(), font) for font in ("michroma", "orbitron")
    }
    assert len(covers) == 2


async def test_cover_font_is_the_title_font_unless_one_is_chosen(env, monkeypatch) -> None:
    base = default_template()
    template = replace(base, elements=tuple(
        replace(e, font="audiowide") if e.type == "title" else e for e in base.elements
    ))

    async def get_template(db, guild_id):
        return to_json(template)

    monkeypatch.setattr(db_posters, "get_template", get_template)
    assert await env.service.cover_font() == "audiowide"
    assert await env.service.cover_font("orbitron") == "orbitron"
    assert await env.service.cover_font("upload:99") == "audiowide"  # removed font
