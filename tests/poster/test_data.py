import datetime
from dataclasses import replace

import pytest

from bot.notion.models import EventInfo, SlotInfo
from bot.poster.data import (
    PosterData,
    SlotData,
    build_poster_data,
    fill_placeholders,
    image_key,
    input_digest,
    sample_data,
    sample_logo,
)
from bot.poster.fonts import FontLibrary
from bot.poster.template import Element, Template, default_template

ZONE = "Europe/Berlin"


@pytest.fixture(scope="module")
def fonts() -> FontLibrary:
    return FontLibrary()


def _event(**changes) -> EventInfo:
    slots = tuple(
        SlotInfo(f"s{n}", n, f"dj{n}", f"Notion DJ {n}", 100 + n) for n in range(1, 4)
    )
    event = EventInfo(
        page_id="uid1",
        event_id="2026-11-14 Rave Night",
        date=datetime.date(2026, 11, 14),
        status="Planned",
        genre="Techno",
        notes="Bring water",
        slot_count=3,
        start=datetime.time(21, 0),
        slot_minutes=90,
        slots=slots,
        location="Club Void",
    )
    return replace(event, **changes)


NAMES = {101: "Alpha", 102: "Bravo", 103: "Charlie"}
LOGOS = {101: b"logo-a"}


def _texts(template: Template, **changes) -> dict[str, str]:
    return build_poster_data(_event(**changes), NAMES, LOGOS, template, ZONE).texts


def test_build_data_placeholders():
    template = default_template()
    texts = _texts(template)
    assert texts["title"] == "Rave Night"
    assert texts["date"] == "Saturday 14.11.2026 · CET"
    assert texts["subtitle"] == "Club Void"
    assert texts["footer"] == "Please use an optimized Avatar"
    assert _texts(template, location=None)["subtitle"] == ""
    assert _texts(template, location="")["subtitle"] == ""

    data = build_poster_data(_event(), NAMES, LOGOS, template, ZONE)
    assert data.slots == (
        SlotData("21:00", "Alpha", "Techno", b"logo-a"),
        SlotData("22:30", "Bravo", "Techno", None),
        SlotData("00:00", "Charlie", "Techno", None),
    )
    twelve = build_poster_data(
        _event(), NAMES, LOGOS, replace(template, time_format="12h"), ZONE
    )
    assert [s.time for s in twelve.slots] == ["9pm", "10:30pm", "12am"]


def test_names_fall_back_to_the_slot_name():
    data = build_poster_data(_event(), {}, {}, default_template(), ZONE)
    assert [s.name for s in data.slots] == ["Notion DJ 1", "Notion DJ 2", "Notion DJ 3"]


def test_placeholder_rules():
    values = {"genre": "", "location": "Void", "dj_count": "3"}
    assert fill_placeholders("{genre} · {location}", values) == "Void"
    assert fill_placeholders("{location} · {genre}", values) == "Void"
    assert fill_placeholders("{location} · {genre} · {dj_count} DJs", values) == "Void · 3 DJs"
    assert fill_placeholders("{unknown} {location}", values) == "{unknown} Void"
    assert fill_placeholders("{genre}", values) == ""


def test_other_formats_and_placeholders():
    template = default_template()
    title = next(e for e in template.elements if e.id == "title")
    custom = replace(title, text="{start_time} {genre} {notes} {dj_count} {timezone}")
    elements = tuple(custom if e.id == "title" else e for e in template.elements)
    texts = _texts(replace(template, elements=elements, date_format="iso"))
    assert texts["title"] == "21:00 Techno Bring water 3 CET"
    assert texts["date"] == "2026-11-14 · CET"
    texts = _texts(replace(template, elements=elements, date_format="dmy", time_format="12h"))
    assert texts["title"].startswith("9pm ")
    assert texts["date"] == "14.11.2026 · CET"
    summer = _texts(template, date=datetime.date(2026, 7, 4))
    assert summer["date"] == "Saturday 04.07.2026 · CEST"


def test_sample_data_counts():
    for count in (1, 6, 20, 100):
        data = sample_data(count, default_template())
        assert len(data.slots) == count
        assert all(s.name and s.time for s in data.slots)
        assert data.texts["title"]


def test_digest_changes_only_with_content(fonts: FontLibrary):
    template = default_template()
    assets = {"club_logo": b"club", "qr": b"qr"}

    def digest(event=None, names=NAMES, logos=LOGOS, tpl=template, assets=assets) -> str:
        data = build_poster_data(event or _event(), names, logos, tpl, ZONE)
        return input_digest(data, tpl, assets, fonts)

    base = digest()
    assert digest() == base
    assert digest(names={**NAMES, 101: "Alphonse"}) != base
    assert digest(logos={101: b"other"}) != base
    assert digest(event=_event(event_id="2026-11-14 Other Night")) != base
    title = next(e for e in template.elements if e.id == "title")
    red = tuple(replace(title, color="#FF0000") if e is title else e for e in template.elements)
    assert digest(tpl=replace(template, elements=red)) != base
    assert digest(assets={**assets, "qr": b"qr2"}) != base
    assert digest(event=_event(notes="Something else")) == base


def test_digest_includes_used_font_files():
    from tests.poster.test_fonts import FONT_DIR

    data = PosterData(texts={"title": "x"}, slots=())
    template = default_template()
    title = next(e for e in template.elements if e.id == "title")
    elements = tuple(replace(title, font="mine") if e is title else e for e in template.elements)
    custom = replace(template, elements=elements)
    one = FontLibrary({"mine": (FONT_DIR / "orbitron.ttf").read_bytes()})
    two = FontLibrary({"mine": (FONT_DIR / "audiowide.ttf").read_bytes()})
    assert input_digest(data, custom, {}, one) != input_digest(data, custom, {}, two)
    # A builtin id cannot be replaced by an upload.
    same = FontLibrary({"michroma": (FONT_DIR / "audiowide.ttf").read_bytes()})
    assert input_digest(data, template, {}, same) == input_digest(data, template, {}, one)


def _with(template: Template, element_id: str, **changes) -> Template:
    elements = tuple(
        replace(e, **changes) if e.id == element_id else e for e in template.elements
    )
    return replace(template, elements=elements)


def test_digest_ignores_content_that_is_not_drawn(fonts: FontLibrary):
    from bot.poster.template import Element

    note_box = Element("text1", "text", 32, 1500, 1016, 60, enabled=False, text="{notes}")
    template = default_template()
    template = replace(template, elements=(*template.elements, note_box))

    def digest(tpl, event=None, logos=LOGOS, assets=None) -> str:
        data = build_poster_data(event or _event(), NAMES, logos, tpl, ZONE)
        return input_digest(data, tpl, assets or {"club_logo": b"c", "qr": b"q"}, fonts)

    # Disabled text element using {notes}.
    assert digest(template) == digest(template, event=_event(notes="Other"))
    enabled = _with(template, "text1", enabled=True)
    assert digest(enabled) != digest(enabled, event=_event(notes="Other"))
    # Disabled club logo and QR code.
    hidden = _with(_with(template, "club_logo", enabled=False), "qr", enabled=False)
    assert digest(hidden) == digest(hidden, assets={"club_logo": b"c2", "qr": b"q2"})
    assert digest(template) != digest(template, assets={"club_logo": b"c2", "qr": b"q2"})
    # Disabled lineup: names, logos and slot times are not drawn.
    no_lineup = _with(template, "lineup", enabled=False)
    assert digest(no_lineup) == digest(no_lineup, logos={}, event=_event(slot_minutes=30))
    assert digest(template) != digest(template, event=_event(slot_minutes=30))


def test_sample_data_has_logos():
    data = sample_data(20, default_template())
    assert len(data.slots) == 20
    for slot in data.slots:
        assert slot.logo is not None
        assert slot.logo.startswith(b"\x89PNG")


def test_sample_logos_differ_by_colour():
    assert sample_logo(1) != sample_logo(2)


def test_sample_logo_is_cached():
    assert sample_logo(3) is sample_logo(3)


def _parts_template(*, genre: bool, logo: bool, show_genre: bool, show_logos: bool) -> Template:
    from bot.poster.template import LineupPart

    base = default_template()
    parts = (
        LineupPart("time", 0, 14),
        LineupPart("name", 16, 50),
        LineupPart("genre", 68, 16, enabled=genre),
        LineupPart("logo", 86, 12, enabled=logo),
    )
    style = replace(base.lineup, parts=parts, show_genre=show_genre, show_logos=show_logos)
    return replace(base, lineup=style)


def _parts_digest(tpl: Template, fonts: FontLibrary, *, logo=b"a", genre="House") -> str:
    data = build_poster_data(_event(), NAMES, {101: logo}, tpl, ZONE)
    first = replace(data.slots[0], genre=genre)
    data = replace(data, slots=(first, *data.slots[1:]))
    return input_digest(data, tpl, {}, fonts)


def test_digest_with_parts_follows_the_part_switches(fonts: FontLibrary):
    drawn = _parts_template(genre=True, logo=True, show_genre=False, show_logos=False)
    base = _parts_digest(drawn, fonts)
    assert _parts_digest(drawn, fonts, logo=b"other") != base
    assert _parts_digest(drawn, fonts, genre="Techno") != base


def test_digest_with_parts_ignores_content_of_disabled_parts(fonts: FontLibrary):
    hidden = _parts_template(genre=False, logo=False, show_genre=True, show_logos=True)
    base = _parts_digest(hidden, fonts)
    assert _parts_digest(hidden, fonts, logo=b"other") == base
    assert _parts_digest(hidden, fonts, genre="Techno") == base


DEFAULT_DIGEST = "843ec2ae74f1cd0657dddc8e22b2ea659cbc9a00580e2470d448171d157ef674"


def test_default_digest_is_unchanged(fonts: FontLibrary):
    # Guard: regenerate only on a deliberate change of what the digest covers.
    t = default_template()
    assert input_digest(sample_data(6, t), t, {}, fonts) == DEFAULT_DIGEST


def _image_template(asset: int = 4, enabled: bool = True, title_asset: int = 0) -> Template:
    base = default_template()
    elements = tuple(
        replace(e, source="image", asset=title_asset) if e.id == "title" and title_asset else e
        for e in base.elements
    )
    image = Element(id="img1", type="image", x=10, y=10, w=100, h=100, asset=asset, enabled=enabled)
    return replace(base, elements=(*elements, image))


def _idigest(t: Template, assets: dict, fonts: FontLibrary) -> str:
    return input_digest(sample_data(6, t), t, assets, fonts)


def test_image_key():
    assert image_key(7) == "image:7"


def test_digest_of_image_elements(fonts: FontLibrary):
    t = _image_template()
    base = _idigest(t, {"image:4": b"a"}, fonts)
    assert _idigest(t, {"image:4": b"a"}, fonts) == base
    assert _idigest(t, {"image:4": b"b"}, fonts) != base
    assert _idigest(t, {}, fonts) != base
    assert _idigest(t, {"image:4": b"a", "image:5": b"x"}, fonts) == base


def test_digest_ignores_unused_image_assets(fonts: FontLibrary):
    none = _image_template(asset=0)
    assert _idigest(none, {"image:4": b"a"}, fonts) == _idigest(none, {"image:4": b"b"}, fonts)
    off = _image_template(enabled=False)
    assert _idigest(off, {"image:4": b"a"}, fonts) == _idigest(off, {"image:4": b"b"}, fonts)


def test_digest_with_an_unused_image_element_adds_only_the_template(fonts: FontLibrary):
    t = _image_template(asset=0)
    with_assets = _idigest(t, {"image:4": b"a"}, fonts)
    assert with_assets == _idigest(t, {}, fonts)


def test_image_elements_add_no_text(fonts: FontLibrary):
    t = _image_template()
    data = sample_data(6, t)
    more = replace(data, texts={**data.texts, "img1": "Hello"})
    assert input_digest(more, t, {}, fonts) == input_digest(data, t, {}, fonts)


def test_title_image_is_part_of_the_digest(fonts: FontLibrary):
    t = _image_template(asset=0, title_asset=4)
    base = _idigest(t, {"image:4": b"a"}, fonts)
    assert _idigest(t, {"image:4": b"b"}, fonts) != base
    assert _idigest(t, {}, fonts) != base
