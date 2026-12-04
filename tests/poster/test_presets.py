import re
from dataclasses import replace

import pytest

from bot.poster.data import sample_data
from bot.poster.fonts import BUILTIN_IDS, FontLibrary
from bot.poster.presets import (
    BUILTIN_NAMES,
    BUILTIN_PRESETS,
    MAX_PRESET_NAME,
    PRESET_NAME_BUILTIN,
    PRESET_NAME_CONTROL,
    PRESET_NAME_LENGTH,
    PRESET_NAME_TAKEN,
    BuiltinPreset,
    builtin_preset,
    preset_name_error,
    without_images,
)
from bot.poster.render import TEXT_TYPES, lineup_layout, part_boxes
from bot.poster.template import (
    CANVAS,
    IMAGE_TYPE,
    SINGLE_TYPES,
    Element,
    LineupPart,
    Template,
    default_template,
    from_json,
    to_json,
)

ALLOWED_PLACEHOLDERS = {
    "title", "date", "timezone", "location", "genre", "start_time", "notes", "dj_count",
}
FORBIDDEN_WORDS = ("dark side", "verrückt", "club neon", "placeholder club")
Rect = tuple[int, int, int, int]  # x, y, w, h


@pytest.fixture(scope="module")
def fonts() -> FontLibrary:
    return FontLibrary()


def _overlap(a: Rect, b: Rect) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def _inside(inner: Rect, outer: Rect) -> bool:
    return (
        inner[0] >= outer[0]
        and inner[1] >= outer[1]
        and inner[0] + inner[2] <= outer[0] + outer[2]
        and inner[1] + inner[3] <= outer[1] + outer[3]
    )


def _drawn_boxes(t: Template, count: int) -> list[tuple[str, Rect]]:
    """Every enabled drawn box of the template for count DJs, as (label, x, y, w, h)."""
    boxes: list[tuple[str, Rect]] = []
    for e in t.elements:
        if not e.enabled:
            continue
        if e.type in (*TEXT_TYPES, IMAGE_TYPE, "club_logo", "qr"):
            boxes.append((e.id, (e.x, e.y, e.w, e.h)))
        elif e.type == "line":
            thickness = min(e.thickness, e.h)
            boxes.append((e.id, (e.x, e.y + (e.h - thickness) // 2, e.w, thickness)))
        elif e.type == "lineup":
            layout = lineup_layout(count, e, t.lineup)
            box = (e.x, e.y, e.w, e.h)
            for index, row in enumerate(layout.rows):
                if t.lineup.parts:
                    parts = [
                        (p.kind, (p.x, p.y, p.w, p.h))
                        for p in part_boxes(row, t.lineup, layout.name_size, layout.detail_size)
                    ]
                else:
                    parts = [(p.kind, (p.x, p.y, p.w, p.h)) for p in layout.parts(row)]
                for kind, rect in parts:
                    assert _inside(rect, box), f"{e.id} row {index} {kind} leaves the lineup"
                    boxes.append((f"{e.id}[{index}].{kind}", rect))
    return boxes


def _inner(frame: Rect, thickness: int) -> Rect:
    x, y, w, h = frame
    return (x + thickness, y + thickness, max(0, w - 2 * thickness), max(0, h - 2 * thickness))


def check_preset(t: Template) -> None:
    assert from_json(to_json(t)) == t
    check_layout(t)


def check_layout(t: Template) -> None:
    """The box checks of check_preset; also usable on templates that skip validation."""
    canvas = (0, 0, *CANVAS)
    frames = [(e, (e.x, e.y, e.w, e.h)) for e in t.elements if e.enabled and e.type == "frame"]
    for count in range(1, 13):
        boxes = _drawn_boxes(t, count)
        for label, rect in boxes:
            assert _inside(rect, canvas), f"{label} leaves the canvas ({count} DJs)"
            for frame, outer in frames:
                inner = _inner(outer, frame.thickness)
                assert _inside(rect, inner) or not _overlap(rect, outer), (
                    f"{label} crosses frame {frame.id} ({count} DJs)"
                )
        for i, (label_a, a) in enumerate(boxes):
            for label_b, b in boxes[i + 1:]:
                assert not _overlap(a, b), f"{label_a} overlaps {label_b} ({count} DJs)"


def _move(t: Template, element_id: str, **changes) -> Template:
    return replace(t, elements=tuple(
        replace(e, **changes) if e.id == element_id else e for e in t.elements
    ))


def _texts(t: Template) -> list[str]:
    return [e.text for e in t.elements]


def test_check_preset_accepts_the_default_template():
    check_preset(default_template())


def test_check_preset_rejects_date_on_title():
    t = default_template()
    title = next(e for e in t.elements if e.id == "title")
    with pytest.raises(AssertionError):
        check_preset(_move(t, "date", x=title.x, y=title.y))


def test_check_preset_rejects_line_across_subtitle():
    t = default_template()
    subtitle = next(e for e in t.elements if e.id == "subtitle")
    line = Element("rule", "line", 32, subtitle.y + 10, 1016, 30, thickness=6)
    with pytest.raises(AssertionError):
        check_preset(replace(t, elements=(*t.elements, line)))


def test_check_preset_accepts_line_beside_subtitle():
    t = default_template()
    line = Element("rule", "line", 32, 380, 1016, 20, thickness=4)
    check_preset(replace(t, elements=(*t.elements, line)))


def test_check_preset_rejects_text_half_inside_frame():
    t = default_template()
    frame = Element("box", "frame", 32, 1450, 500, 150, thickness=6)
    text = Element("half", "text", 400, 1480, 400, 50, text="{notes}")
    with pytest.raises(AssertionError):
        check_preset(replace(t, elements=(*t.elements, frame, text)))


def test_check_preset_accepts_text_inside_frame():
    t = default_template()
    frame = Element("box", "frame", 32, 1450, 500, 150, thickness=6)
    text = Element("in", "text", 60, 1480, 400, 50, text="{notes}")
    check_preset(replace(t, elements=(*t.elements, frame, text)))


def test_check_layout_rejects_element_off_canvas():
    # Validation keeps boxes on the poster, so this builds the template unvalidated.
    t = default_template()
    with pytest.raises(AssertionError, match="leaves the canvas"):
        check_layout(_move(t, "qr", x=CANVAS[0] - 100))


def _with_parts(t: Template, *parts: LineupPart) -> Template:
    return replace(t, lineup=replace(t.lineup, parts=parts))


_PARTS = (
    LineupPart("time", 0, 20),
    LineupPart("name", 22, 58),
    LineupPart("genre", 22, 58, place="below"),
    LineupPart("logo", 82, 18, align="right"),
)


def test_check_preset_accepts_default_with_parts():
    check_preset(_with_parts(default_template(), *_PARTS))


def test_check_preset_rejects_part_outside_shrunken_lineup():
    # Two columns do not fit into a lineup of the smallest width: rows leave the box.
    t = _move(_with_parts(default_template(), *_PARTS), "lineup", w=20)
    with pytest.raises(AssertionError, match="leaves the lineup"):
        check_preset(t)


def test_check_preset_rejects_overlapping_parts():
    parts = (LineupPart("time", 0, 40), *_PARTS[1:])
    with pytest.raises(AssertionError, match=r"lineup\[0\]\.\w+ overlaps lineup\[0\]"):
        check_preset(_with_parts(default_template(), *parts))


@pytest.mark.parametrize("preset", BUILTIN_PRESETS, ids=lambda p: p.key)
def test_builtin_preset_passes_the_checks(preset: BuiltinPreset):
    check_preset(preset.template)


@pytest.mark.parametrize("preset", BUILTIN_PRESETS, ids=lambda p: p.key)
def test_builtin_preset_uses_bundled_fonts_and_no_images(preset: BuiltinPreset):
    t = preset.template
    fonts_used = {e.font for e in t.elements} | {t.lineup.name_font, t.lineup.detail_font}
    assert fonts_used <= set(BUILTIN_IDS)
    assert all(e.asset == 0 and e.source == "text" for e in t.elements)


@pytest.mark.parametrize("preset", BUILTIN_PRESETS, ids=lambda p: p.key)
def test_builtin_preset_texts_are_neutral(preset: BuiltinPreset):
    for text in _texts(preset.template):
        assert set(re.findall(r"\{(\w+)\}", text)) <= ALLOWED_PLACEHOLDERS
        assert not any(word in text.lower() for word in FORBIDDEN_WORDS)


@pytest.mark.parametrize("preset", BUILTIN_PRESETS, ids=lambda p: p.key)
@pytest.mark.parametrize("count", [1, 6, 12])
def test_builtin_preset_renders(preset: BuiltinPreset, count: int, fonts: FontLibrary):
    from bot.poster.render import render_image

    t = preset.template
    assert render_image(sample_data(count, t), t, None, {}, fonts).size == (1080, 1920)


def test_standard_is_the_default_template():
    standard = builtin_preset("standard")
    assert standard is not None
    assert standard.template == default_template()
    assert to_json(standard.template) == to_json(default_template())
    assert standard.name == "Standard"
    assert BUILTIN_PRESETS[-1] is standard


TRACED = ("logo-column", "centred-columns", "time-and-genre", "framed-boxes")


def test_builtin_order_keys_and_names():
    assert [p.key for p in BUILTIN_PRESETS] == [*TRACED, "standard"]
    assert BUILTIN_NAMES == (
        "Logo column", "Centred columns", "Time and genre", "Framed boxes", "Standard",
    )


def _template(key: str) -> Template:
    preset = builtin_preset(key)
    assert preset is not None
    return preset.template


def _of_type(t: Template, element_type: str) -> list[Element]:
    return [e for e in t.elements if e.type == element_type]


def _part(t: Template, kind: str) -> LineupPart:
    return next(p for p in t.lineup.parts if p.kind == kind)


def _enabled_texts(t: Template) -> list[str]:
    return [e.text for e in t.elements if e.enabled and e.type == "text"]


@pytest.mark.parametrize("key", TRACED)
def test_traced_preset_uses_parts_with_logo_column_right(key: str):
    t = _template(key)
    assert {e.type for e in t.elements} >= set(SINGLE_TYPES)
    assert t.lineup.parts
    logo = _part(t, "logo")
    assert logo.enabled
    assert logo.x + logo.w == 100
    assert logo.align == "right"


def test_logo_column_structure():
    t = _template("logo-column")
    images = _of_type(t, IMAGE_TYPE)
    assert [e.id for e in images] == ["badge"]
    badge = images[0]
    assert badge.x >= CANVAS[0] // 2 and badge.y + badge.h <= CANVAS[1] // 2
    assert _part(t, "time").place == "above"
    assert _part(t, "genre").place == "below"
    assert _part(t, "name").align == "left"
    assert len(_of_type(t, "line")) >= 1


def test_centred_columns_structure():
    t = _template("centred-columns")
    name, time = _part(t, "name"), _part(t, "time")
    assert name.align == "right"
    assert name.x < time.x
    assert not _part(t, "genre").enabled
    assert len(_of_type(t, "line")) == 2
    assert "Lineup" in _enabled_texts(t)
    assert "{notes}" in _enabled_texts(t)


def test_time_and_genre_structure():
    t = _template("time-and-genre")
    assert len(t.lineup.time_colors) == 2
    assert t.lineup.time_run == 3
    assert t.lineup.genre_follows_time
    assert _part(t, "genre").place == "below"
    assert next(e for e in t.elements if e.type == "date").text == "{date} · {timezone}"
    assert len(_of_type(t, "line")) >= 2


def test_framed_boxes_structure():
    t = _template("framed-boxes")
    frames = _of_type(t, "frame")
    assert len(frames) >= 5
    assert all(f.enabled and f.glow > 0 for f in frames)
    assert _part(t, "genre").place == "below"


@pytest.mark.parametrize("key", [k for k in (*TRACED, "standard") if k != "framed-boxes"])
def test_only_framed_boxes_glows(key: str):
    assert all(e.glow == 0 for e in _template(key).elements)


def test_unknown_key_and_unique_keys_and_names():
    assert builtin_preset("nope") is None
    keys = [p.key for p in BUILTIN_PRESETS]
    assert len(set(keys)) == len(keys)
    assert BUILTIN_NAMES == tuple(p.name for p in BUILTIN_PRESETS)
    assert len(set(BUILTIN_NAMES)) == len(BUILTIN_NAMES)


@pytest.mark.parametrize("name", ["My layout", " padded ", "ä" * 40])
def test_valid_names(name: str):
    assert preset_name_error(name, []) is None


@pytest.mark.parametrize("name", ["", "   ", "x" * 41])
def test_name_length(name: str):
    assert preset_name_error(name, []) == PRESET_NAME_LENGTH
    assert MAX_PRESET_NAME == 40


@pytest.mark.parametrize("name", ["a\tb", "a b", "a\x00b", "a\ud800b", "a b"])
def test_name_control(name: str):
    assert preset_name_error(name, []) == PRESET_NAME_CONTROL


def test_name_builtin_and_taken():
    assert preset_name_error("standard", []) == PRESET_NAME_BUILTIN
    assert preset_name_error("LOGO COLUMN", []) == PRESET_NAME_BUILTIN
    for preset in BUILTIN_PRESETS:
        assert preset_name_error(preset.name.upper(), []) == PRESET_NAME_BUILTIN
        assert preset_name_error(f" {preset.name.lower()} ", []) == PRESET_NAME_BUILTIN
    assert preset_name_error("mine", ["Mine"]) == PRESET_NAME_TAKEN
    assert preset_name_error("straße", ["STRASSE"]) == PRESET_NAME_TAKEN


def test_without_images_clears_assets_only():
    t = default_template()
    t = replace(t, elements=(
        *(replace(e, asset=5, source="image") if e.type == "title" else e for e in t.elements),
        Element("pic", "image", 10, 10, 100, 100, asset=7),
    ))
    out = without_images(t)
    assert all(e.asset == 0 for e in out.elements)
    assert [replace(e, asset=0) for e in t.elements] == [replace(e, asset=0) for e in out.elements]
    assert next(e for e in out.elements if e.type == "title").source == "image"
