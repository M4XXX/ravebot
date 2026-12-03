"""Tests for the pure part of bot/services/discord_events.py."""
import dataclasses
import datetime

from bot.services import announcement_template as at
from bot.services import discord_events as de

NOW = datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC)


def _event(**kw):
    return dataclasses.replace(at.sample_event(), **kw)


def _u16(text):
    return len(text.encode("utf-16-le")) // 2


def test_constants():
    assert (de.NAME_LIMIT, de.LOCATION_LIMIT, de.NO_LOCATION) == (100, 100, "To be announced")


def test_name_is_event_id():
    assert de.build_fields(_event(event_id="Rave"), "{title}", NOW).name == "Rave"


def test_long_name_is_cut_with_ellipsis():
    name = de.build_fields(_event(event_id="n" * 150), "x", NOW).name
    assert name == "n" * 99 + "…"


def test_name_cut_counts_utf16_and_keeps_emoji_whole():
    name = de.build_fields(_event(event_id="\U0001f7e2" * 150), "x", NOW).name
    assert _u16(name) <= 100
    assert name == "\U0001f7e2" * 49 + "…"


def test_location_default_and_cut():
    assert de.build_fields(_event(location=None), "x", NOW).location == de.NO_LOCATION
    assert de.build_fields(_event(location=""), "x", NOW).location == de.NO_LOCATION
    assert de.build_fields(_event(location="Hall"), "x", NOW).location == "Hall"
    assert de.build_fields(_event(location="l" * 150), "x", NOW).location == "l" * 99 + "…"
    loc = de.build_fields(_event(location="\U0001f7e2" * 150), "x", NOW).location
    assert _u16(loc) <= 100
    assert loc == "\U0001f7e2" * 49 + "…"


def test_exact_limit_untouched():
    assert de.build_fields(_event(event_id="n" * 100), "x", NOW).name == "n" * 100


def test_times():
    ev = _event()
    f = de.build_fields(ev, "x", NOW)
    assert f.start == ev.slot_start(0)
    assert f.end == at.event_end(ev)


def test_description_is_fitted_render():
    ev = _event()
    tpl = at.DEFAULT_TEMPLATES[at.DISCORD_EVENT]
    f = de.build_fields(ev, tpl, NOW)
    assert f.description == at.fit_description(at.render(tpl, ev, at.DISCORD_EVENT, NOW))


def test_description_never_exceeds_1000_utf16_units():
    ev = _event(slot_count=200, slots=())
    f = de.build_fields(ev, "{lineup}", NOW)
    assert _u16(f.description) <= 1000


def test_digest_stable_and_sensitive():
    f = de.build_fields(_event(), "x", NOW)
    base = de.fields_digest(f, 5)
    assert de.fields_digest(dataclasses.replace(f), 5) == base
    for change in (
        {"name": "other"},
        {"start": f.start + datetime.timedelta(minutes=1)},
        {"end": f.end + datetime.timedelta(minutes=1)},
        {"location": "else"},
        {"description": "other"},
    ):
        assert de.fields_digest(dataclasses.replace(f, **change), 5) != base
    assert de.fields_digest(f, 6) != base
    assert de.fields_digest(f, None) != base
