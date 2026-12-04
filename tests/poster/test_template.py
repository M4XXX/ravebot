import json
from dataclasses import replace

import pytest

from bot.poster.template import (
    CANVAS,
    Element,
    LineupPart,
    LineupStyle,
    Template,
    TemplateError,
    asset_users,
    default_template,
    from_json,
    to_json,
)

OLD_RAW = (
    '{"elements": [{"id": "title", "type": "title", "x": 32, "y": 116, "w": 1016, "h": 90, "enabled": true, "text": "{title}", "font": "michroma", "color": "#FFFFFF", "size": 75}, {"id": "date", "type": "date", "x": 32, "y": 234, "w": 1016, "h": 52, "enabled": true, "text": "{date} · {timezone}", "font": "michroma", "color": "#FFFFFF", "size": 43}, {"id": "subtitle", "type": "subtitle", "x": 32, "y": 314, "w": 1016, "h": 52, "enabled": true, "text": "{location}", "font": "michroma", "color": "#FFFFFF", "size": 43}, {"id": "lineup", "type": "lineup", "x": 32, "y": 422, "w": 1016, "h": 1018, "enabled": true, "text": "", "font": "michroma", "color": "#FFFFFF", "size": 43}, {"id": "club_logo", "type": "club_logo", "x": 32, "y": 1628, "w": 194, "h": 194, "enabled": true, "text": "", "font": "michroma", "color": "#FFFFFF", "size": 43}, {"id": "qr", "type": "qr", "x": 854, "y": 1628, "w": 194, "h": 194, "enabled": true, "text": "", "font": "michroma", "color": "#FFFFFF", "size": 43}, {"id": "footer", "type": "footer", "x": 32, "y": 1854, "w": 1016, "h": 50, "enabled": true, "text": "Please use an optimized Avatar", "font": "michroma", "color": "#FFFFFF", "size": 36}], "lineup": {"name_font": "michroma", "detail_font": "michroma", "max_name_size": 100, "show_genre": true, "show_logos": true, "logo_side": "right", "two_column_above": 8}, "darken": 20, "outline": true, "date_format": "weekday_dmy", "time_format": "24h"}'  # noqa: E501
)


def _data() -> dict:
    return json.loads(to_json(default_template()))


def _element(data: dict, element_id: str) -> dict:
    return next(e for e in data["elements"] if e["id"] == element_id)


def _text_box(n: int) -> dict:
    return {"id": f"text{n}", "type": "text", "x": 0, "y": 0, "w": 100, "h": 50}


def test_default_template_boxes():
    template = default_template()

    assert CANVAS == (1080, 1920)
    boxes = {e.type: (e.x, e.y, e.w, e.h, e.size, e.text) for e in template.elements}
    lineup = boxes.pop("lineup")
    club_logo = boxes.pop("club_logo")
    qr = boxes.pop("qr")
    assert lineup[:4] == (32, 422, 1016, 1018)
    assert club_logo[:4] == (32, 1628, 194, 194)
    assert qr[:4] == (854, 1628, 194, 194)
    assert boxes == {
        "title": (32, 116, 1016, 90, 75, "{title}"),
        "date": (32, 234, 1016, 52, 43, "{date} · {timezone}"),
        "subtitle": (32, 314, 1016, 52, 43, "{location}"),
        "footer": (32, 1854, 1016, 50, 36, "Please use an optimized Avatar"),
    }
    assert len(template.elements) == 7
    assert all(e.id == e.type and e.enabled for e in template.elements)
    assert all(e.font == "michroma" and e.color == "#FFFFFF" for e in template.elements)
    assert template.lineup == LineupStyle()
    assert (template.darken, template.outline) == (20, True)
    assert (template.date_format, template.time_format) == ("weekday_dmy", "24h")


def test_json_round_trip():
    default = default_template()
    own = Element(
        id="own", type="text", x=0, y=0, w=20, h=20, enabled=False,
        text="Grüße ねこ", font="orbitron", color="#a0B1c2", size=8,
    )
    template = Template(
        elements=(*default.elements, own),
        lineup=replace(default.lineup, logo_side="left", show_genre=False, two_column_above=1),
        darken=90,
        outline=False,
        date_format="iso",
        time_format="12h",
    )

    assert from_json(to_json(default)) == default
    assert from_json(to_json(template)) == template


def test_accepts_boundary_values():
    data = _data()
    data["darken"] = 0
    data["elements"] += [_text_box(n) for n in range(10)]
    _element(data, "title").update(x=0, y=0, w=1080, h=1920, size=300, text="x" * 200)
    data["lineup"].update(max_name_size=8, two_column_above=100)

    template = from_json(json.dumps(data))

    assert len(template.elements) == 17


def _set(element_id: str, **values):
    return lambda d: _element(d, element_id).update(values)


def _top(**values):
    return lambda d: d.update(values)


def _lineup(**values):
    return lambda d: d["lineup"].update(values)


def _shape(kind: str, n: int = 0, **values) -> dict:
    box = {"id": f"{kind}{n}", "type": kind, "x": 0, "y": 0, "w": 100, "h": 100}
    return {**box, **values}


def _four_parts() -> list[dict]:
    return [
        {"kind": "time", "x": 0, "w": 20},
        {"kind": "name", "x": 20, "w": 50},
        {"kind": "genre", "x": 70, "w": 20},
        {"kind": "logo", "x": 90, "w": 10},
    ]


def _parts(index: int, **values):
    def mutate(d: dict) -> None:
        parts = _four_parts()
        parts[index].update(values)
        d["lineup"]["parts"] = parts

    return mutate


INVALID = {
    "darken_low": _top(darken=-1),
    "darken_high": _top(darken=91),
    "size_low": _set("title", size=7),
    "size_high": _set("title", size=301),
    "x_negative": _set("title", x=-1),
    "y_negative": _set("title", y=-1),
    "past_right_edge": _set("title", x=65),
    "past_bottom_edge": _set("footer", y=1871),
    "too_narrow": _set("title", w=19),
    "too_low": _set("title", h=19),
    "color_name": _set("title", color="white"),
    "color_short": _set("title", color="#FFF"),
    "color_not_hex": _set("title", color="#GGGGGG"),
    "color_trailing_newline": _set("title", color="#FFFFFF\n"),
    "too_many_text_boxes": lambda d: d["elements"].extend(_text_box(n) for n in range(11)),
    "missing_element": lambda d: d["elements"].remove(_element(d, "qr")),
    "duplicate_element_type": lambda d: d["elements"].append(
        {**_element(d, "qr"), "id": "qr2"}
    ),
    "unknown_element_type": _set("title", type="banner"),
    "duplicate_id": _set("date", id="title"),
    "logo_side": _lineup(logo_side="top"),
    "two_column_low": _lineup(two_column_above=0),
    "two_column_high": _lineup(two_column_above=101),
    "max_name_size_low": _lineup(max_name_size=7),
    "max_name_size_high": _lineup(max_name_size=301),
    "time_format": _top(time_format="48h"),
    "date_format": _top(date_format="mdy"),
    "text_too_long": _set("title", text="x" * 201),
    "unknown_top_key": _top(extra=1),
    "unknown_element_key": _set("title", extra=1),
    "unknown_lineup_key": _lineup(extra=1),
    "missing_elements_key": lambda d: d.pop("elements"),
    "missing_element_key": lambda d: _element(d, "title").pop("x"),
    "int_as_string": _set("title", x="32"),
    "int_as_float": _set("title", x=32.0),
    "int_as_bool": _top(darken=True),
    "bool_as_int": _top(outline=1),
    "str_as_null": _set("title", text=None),
    "choice_as_list": _top(time_format=["24h"]),
    "elements_not_list": _top(elements={}),
    "element_not_object": lambda d: d["elements"].append("title"),
    "lineup_not_object": _top(lineup=None),
    "glow_one": _set("title", glow=1),
    "glow_high": _set("title", glow=41),
    "glow_negative": _set("title", glow=-2),
    "shadow_x_high": _set("title", shadow_x=21),
    "shadow_y_low": _set("title", shadow_y=-21),
    "shadow_blur_high": _set("title", shadow_blur=21),
    "shadow_blur_low": _set("title", shadow_blur=-1),
    "shadow_opacity_high": _set("title", shadow_opacity=101),
    "shadow_opacity_low": _set("title", shadow_opacity=-1),
    "gradient_angle_high": _set("title", gradient_angle=361),
    "gradient_angle_low": _set("title", gradient_angle=-1),
    "thickness_zero": _set("title", thickness=0),
    "thickness_high": _set("title", thickness=41),
    "radius_high": _set("title", radius=201),
    "radius_low": _set("title", radius=-1),
    "frame_too_thick": lambda d: d["elements"].append(
        {**_shape("frame", h=50), "thickness": 26}
    ),
    "glow_color_name": _set("title", glow_color="red"),
    "shadow_color_short": _set("title", shadow_color="#12"),
    "gradient_color_bad": _set("title", gradient_color="x"),
    "glow_bool_as_int": _set("title", glow=True),
    "shadow_as_int": _set("title", shadow=1),
    "gradient_as_int": _set("title", gradient=1),
    "thickness_bool": _set("title", thickness=True),
    "eleven_lines": lambda d: d["elements"].extend(_shape("line", n) for n in range(11)),
    "eleven_frames": lambda d: d["elements"].extend(_shape("frame", n) for n in range(11)),
    "part_x_high": _parts(0, x=101),
    "part_x_negative": _parts(0, x=-1),
    "part_w_zero": _parts(0, w=0),
    "part_over_row": _parts(0, x=60, w=41),
    "part_align_top": _parts(0, align="top"),
    "part_place_middle": _parts(2, place="middle"),
    "part_color_bad": _parts(0, color="red"),
    "part_enabled_int": _parts(0, enabled=1),
    "part_x_bool": _parts(0, x=True),
    "name_above": _parts(1, place="above"),
    "logo_below": _parts(3, place="below"),
    "duplicate_part_kind": _parts(3, kind="time"),
    "unknown_part_kind": _parts(3, kind="bio"),
    "three_parts": lambda d: d["lineup"].update(parts=_four_parts()[:3]),
    "five_parts": lambda d: d["lineup"].update(parts=[*_four_parts(), _four_parts()[0]]),
    "part_unknown_key": _parts(0, extra=1),
    "part_missing_kind": lambda d: d["lineup"].update(
        parts=[{k: v for k, v in p.items() if k != "kind"} for p in _four_parts()]
    ),
    "time_colors_five": _lineup(time_colors=["#FF0000"] * 5),
    "time_colors_bad": _lineup(time_colors=["#FF0000", "red"]),
    "time_colors_non_string": _lineup(time_colors=["#FF0000", 5]),
    "time_colors_not_list": _lineup(time_colors="#FF0000"),
    "time_run_zero": _lineup(time_run=0),
    "time_run_high": _lineup(time_run=13),
    "time_run_bool": _lineup(time_run=True),
    "genre_follows_int": _lineup(genre_follows_time=1),
    "parts_not_list": _lineup(parts={}),
    "parts_null": _lineup(parts=None),
    "part_not_object": lambda d: d["lineup"].update(parts=[*_four_parts()[:3], "logo"]),
}


@pytest.mark.parametrize("mutate", INVALID.values(), ids=INVALID.keys())
def test_rejects_out_of_range(mutate):
    data = _data()
    mutate(data)

    with pytest.raises(TemplateError):
        from_json(json.dumps(data))


@pytest.mark.parametrize(
    "raw",
    ["", "not json", "[]", "null", "[" * 100_000],
    ids=["empty", "garbage", "array", "null", "too_deep"],
)
def test_rejects_unreadable_json(raw):
    with pytest.raises(TemplateError):
        from_json(raw)


def test_template_error_is_value_error():
    assert issubclass(TemplateError, ValueError)


STRING_FIELDS = {
    "id": lambda d, v: _element(d, "title").update(id=v),
    "text": lambda d, v: _element(d, "title").update(text=v),
    "font": lambda d, v: _element(d, "title").update(font=v),
    "name_font": lambda d, v: d["lineup"].update(name_font=v),
    "detail_font": lambda d, v: d["lineup"].update(detail_font=v),
}


@pytest.mark.parametrize("value", ["a\ud800", "a\x00"], ids=["surrogate", "nul"])
@pytest.mark.parametrize("mutate", STRING_FIELDS.values(), ids=STRING_FIELDS.keys())
def test_rejects_unstorable_strings(mutate, value):
    data = _data()
    mutate(data, value)

    with pytest.raises(TemplateError):
        from_json(json.dumps(data))


@pytest.mark.parametrize("key", ["k\ud800", "k\x00"], ids=["surrogate", "nul"])
@pytest.mark.parametrize(
    "target",
    [lambda d: d, lambda d: _element(d, "title"), lambda d: d["lineup"]],
    ids=["template", "element", "lineup"],
)
def test_unknown_key_is_escaped_in_error(target, key):
    data = _data()
    target(data)[key] = 1

    with pytest.raises(TemplateError) as caught:
        from_json(json.dumps(data))

    message = str(caught.value)
    assert message.encode("utf-8")
    assert "\x00" not in message
    assert ascii(key) in message


def test_old_template_json_round_trips_unchanged():
    raw = to_json(default_template())
    assert "frost" not in raw and "detail_above" not in raw
    assert to_json(from_json(raw)) == raw


def test_frost_fields_are_stored_when_used():
    t = default_template()
    qr = next(e for e in t.elements if e.type == "qr")
    t2 = replace(
        t,
        elements=tuple(
            replace(e, frost=True, frost_tone=-40) if e is qr else e for e in t.elements
        ),
    )
    data = json.loads(to_json(t2))
    stored = next(e for e in data["elements"] if e["type"] == "qr")
    assert stored["frost"] is True and stored["frost_tone"] == -40
    assert "frost_blur" not in stored
    assert from_json(to_json(t2)) == t2


@pytest.mark.parametrize(
    ("field", "value"),
    [("frost_blur", -1), ("frost_blur", 41), ("frost_tone", -101), ("frost_tone", 101)],
)
def test_frost_ranges_refused(field, value):
    data = _data()
    _element(data, "qr")[field] = value
    with pytest.raises(TemplateError):
        from_json(json.dumps(data))


@pytest.mark.parametrize(
    ("field", "value"),
    [("frost_blur", 0), ("frost_blur", 40), ("frost_tone", -100), ("frost_tone", 100)],
)
def test_frost_range_limits_accepted(field, value):
    data = _data()
    _element(data, "qr")[field] = value
    qr = next(e for e in from_json(json.dumps(data)).elements if e.id == "qr")
    assert getattr(qr, field) == value


def test_frost_wrong_type_refused():
    data = _data()
    _element(data, "qr")["frost"] = 1
    with pytest.raises(TemplateError):
        from_json(json.dumps(data))


def test_detail_above_stored_only_when_true():
    t = default_template()
    assert "detail_above" not in json.loads(to_json(t))["lineup"]
    t2 = replace(t, lineup=replace(t.lineup, detail_above=True))
    assert json.loads(to_json(t2))["lineup"]["detail_above"] is True
    assert from_json(to_json(t2)) == t2


def test_old_stored_json_still_parses():
    old_raw = OLD_RAW
    assert to_json(from_json(old_raw)) == old_raw
    assert from_json(old_raw) == default_template()



def _with_elements(t: Template, *extra: Element) -> Template:
    return replace(t, elements=(*t.elements, *extra))


def test_new_keys_left_out_at_default():
    raw = to_json(default_template())
    assert raw == OLD_RAW
    for key in (
        "thickness", "radius", "glow", "shadow", "gradient", "parts", "time_colors",
        "time_run", "genre_follows_time",
    ):
        assert f'"{key}' not in raw


def test_new_keys_stored_when_used():
    t = default_template()
    glow = Element("g", "text", 0, 0, 100, 50, glow=12, glow_color="#00FFFF")
    shadow = Element(
        "s", "text", 0, 0, 100, 50, shadow=True, shadow_x=-5, shadow_y=6, shadow_blur=0,
        shadow_color="#112233", shadow_opacity=80,
    )
    gradient = Element(
        "gr", "text", 0, 0, 100, 50, gradient=True, gradient_color="#FF00FF", gradient_angle=0
    )
    frame = Element("f", "frame", 0, 0, 100, 100, thickness=6, radius=20)
    line = Element("l", "line", 0, 0, 100, 20)
    t2 = _with_elements(t, glow, shadow, gradient, frame, line)
    data = json.loads(to_json(t2))
    stored = {e["id"]: e for e in data["elements"]}
    assert stored["g"]["glow"] == 12 and stored["g"]["glow_color"] == "#00FFFF"
    assert "shadow" not in stored["g"] and "thickness" not in stored["g"]
    assert stored["s"]["shadow_x"] == -5 and stored["s"]["shadow_blur"] == 0
    assert stored["gr"]["gradient_angle"] == 0 and "gradient_color" in stored["gr"]
    assert stored["f"]["thickness"] == 6 and stored["f"]["radius"] == 20
    assert "thickness" not in stored["l"]
    assert from_json(to_json(t2)) == t2


def test_lineup_parts_and_time_colours_round_trip():
    parts = (
        LineupPart("time", x=0, w=20, align="right", color="#FF0000"),
        LineupPart("name", x=20, w=50, align="center"),
        LineupPart("genre", enabled=False, x=70, w=20, place="below"),
        LineupPart("logo", x=90, w=10),
    )
    style = LineupStyle(
        parts=parts, time_colors=("#FF0000", "#0000FF"), time_run=3, genre_follows_time=True
    )
    t = replace(default_template(), lineup=style)
    stored = json.loads(to_json(t))["lineup"]
    assert stored["time_colors"] == ["#FF0000", "#0000FF"]
    assert stored["time_run"] == 3 and stored["genre_follows_time"] is True
    assert len(stored["parts"]) == 4
    assert from_json(to_json(t)) == t


def test_empty_parts_and_colours_left_out():
    t = replace(default_template(), lineup=LineupStyle(time_run=2))
    stored = json.loads(to_json(t))["lineup"]
    assert "parts" not in stored and "time_colors" not in stored
    assert stored["time_run"] == 2


def test_shapes_are_not_single_elements():
    data = _data()
    data["elements"].extend(_shape("line", n) for n in range(10))
    data["elements"].extend(_shape("frame", n) for n in range(10))
    template = from_json(json.dumps(data))
    assert sum(e.type == "line" for e in template.elements) == 10
    assert sum(e.type == "frame" for e in template.elements) == 10


def test_frame_thickness_limit_accepted():
    data = _data()
    data["elements"].append({**_shape("frame", h=50), "thickness": 25})
    assert from_json(json.dumps(data))


def test_glow_limits_accepted():
    for glow in (0, 2, 40):
        data = _data()
        _element(data, "title")["glow"] = glow
        assert from_json(json.dumps(data))


def test_stored_template_without_new_keys_equals_defaults():
    assert from_json(OLD_RAW) == default_template()
    assert from_json(OLD_RAW).lineup == LineupStyle()


def _image(n: int, **kw) -> dict:
    return {"id": f"image{n}", "type": "image", "x": 0, "y": 0, "w": 100, "h": 100, **kw}


def test_image_keys_left_out_at_default():
    raw = to_json(default_template())
    assert raw == OLD_RAW
    assert '"asset"' not in raw
    assert '"source"' not in raw


def test_image_and_title_source_round_trip():
    t = default_template()
    title = replace(t.elements[0], source="image", asset=7)
    t = replace(
        t, elements=(title, *t.elements[1:], Element("image1", "image", 700, 80, 300, 300, asset=7))
    )
    raw = to_json(t)
    assert '"asset": 7' in raw
    assert '"source": "image"' in raw
    assert from_json(raw) == t


def test_ten_images_accepted_eleven_refused():
    data = _data()
    data["elements"] += [_image(n) for n in range(10)]
    assert from_json(json.dumps(data))
    data["elements"].append(_image(10))
    with pytest.raises(TemplateError, match="At most 10 image elements are allowed."):
        from_json(json.dumps(data))


def _set(element_id, **kw):
    def mutate(data):
        _element(data, element_id).update(kw)
    return mutate


@pytest.mark.parametrize(
    "mutate",
    [
        _set("title", asset=-1),
        _set("title", asset=2**31),
        _set("title", asset=True),
        _set("title", asset="1"),
        _set("title", source="logo"),
        _set("date", source="image"),
        _set("date", source="image", asset=1),
        _set("club_logo", asset=3),
        _set("lineup", asset=3),
    ],
)
def test_image_fields_refused(mutate):
    data = _data()
    mutate(data)
    with pytest.raises(TemplateError):
        from_json(json.dumps(data))


@pytest.mark.parametrize(
    "extra",
    [
        {"type": "text", "source": "image"},
        {"type": "text", "asset": 3},
        {"type": "image", "source": "image"},
        {"type": "image", "asset": -1},
        {"type": "image", "asset": 2**31},
        {"type": "image", "asset": True},
    ],
)
def test_image_fields_refused_on_added_elements(extra):
    data = _data()
    data["elements"].append({"id": "x", "x": 0, "y": 0, "w": 100, "h": 100, **extra})
    with pytest.raises(TemplateError):
        from_json(json.dumps(data))


def test_asset_zero_accepted():
    data = _data()
    _element(data, "title").update(source="image", asset=0)
    data["elements"].append(_image(1, asset=0))
    assert from_json(json.dumps(data))


def test_asset_max_accepted():
    data = _data()
    data["elements"].append(_image(1, asset=2**31 - 1))
    assert from_json(json.dumps(data))


def test_asset_users():
    data = _data()
    _element(data, "title").update(source="image", asset=5)
    data["elements"] += [_image(1, asset=5), _image(2, asset=6)]
    t = from_json(json.dumps(data))
    assert asset_users(t, 5) == ("title", "image1")
    assert asset_users(t, 9) == ()
