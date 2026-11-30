from pathlib import Path

import pytest

from bot.poster.fonts import BUILTIN_IDS, DEFAULT_FONT, FontLibrary, check_font

FONT_DIR = Path(__file__).resolve().parents[2] / "bot" / "poster" / "fonts"


@pytest.fixture(scope="module")
def fonts() -> FontLibrary:
    return FontLibrary()


def _cmaps_by_family() -> dict[str, set[int]]:
    from fontTools.ttLib import TTFont

    cmaps = {}
    for path in FONT_DIR.glob("*.ttf"):
        font = TTFont(path, lazy=True)
        cmaps[font["name"].getBestFamilyName()] = set(font.getBestCmap())
    return cmaps


def test_runs_fall_back_per_character(fonts: FontLibrary):
    runs = fonts.runs("DJ ねこ", "michroma", 40)
    assert len(runs) >= 2
    assert "".join(text for text, _ in runs) == "DJ ねこ"
    cmaps = _cmaps_by_family()
    for text, font in runs:
        family = font.getname()[0]
        assert family in cmaps, family
        assert all(ord(char) in cmaps[family] for char in text), (text, family)


def test_ids_builtin_first_and_uploads_after(fonts: FontLibrary):
    upload = (FONT_DIR / "orbitron.ttf").read_bytes()
    library = FontLibrary({"my_font": upload, "broken": b"not a font"})
    assert library.ids()[: len(BUILTIN_IDS)] == list(BUILTIN_IDS)
    assert "my_font" in library.ids()
    assert "broken" not in library.ids()
    assert fonts.ids() == list(BUILTIN_IDS)


def test_unknown_font_uses_default(fonts: FontLibrary):
    assert fonts.digest("nope") == fonts.digest(DEFAULT_FONT)
    assert fonts.digest("orbitron") != fonts.digest(DEFAULT_FONT)


def test_every_font_file_has_its_licence():
    for font in FONT_DIR.glob("*.ttf"):
        licence = font.with_name(f"{font.stem}.OFL.txt")
        assert licence.is_file(), font.name
        assert "SIL Open Font License, Version 1.1" in licence.read_text(encoding="utf-8")
    assert not list(FONT_DIR.glob("*thnocentric*"))


def test_fonts_are_loaded_from_files_not_copied_per_size():
    upload = (FONT_DIR / "orbitron.ttf").read_bytes()
    library = FontLibrary({"mine": upload})
    for font_id, text in (("michroma", "DJ ねこ"), ("mine", "Mine")):
        for size in (20, 21):
            for _, font in library.runs(text, font_id, size):
                assert isinstance(font.path, str), font_id
                assert not hasattr(font, "font_bytes"), font_id


def test_check_font_accepts_a_real_font_and_refuses_everything_else():
    assert check_font((FONT_DIR / "orbitron.ttf").read_bytes())
    assert not check_font(b"this is only a text file named .ttf")
    assert not check_font(b"")
    assert not check_font((FONT_DIR / "orbitron.ttf").read_bytes()[:2000])


def test_a_removed_upload_renders_with_the_default_font():
    data = (FONT_DIR / "orbitron.ttf").read_bytes()
    with_upload = FontLibrary({"upload:7": data})
    assert "upload:7" in with_upload.ids()
    assert with_upload.resolve("upload:7") == "upload:7"
    without = FontLibrary()
    assert without.resolve("upload:7") == DEFAULT_FONT
    assert without.digest("upload:7") == without.digest(DEFAULT_FONT)
    assert without.runs("DJ", "upload:7", 30)


def test_an_upload_changes_the_poster_digest():
    from dataclasses import replace

    from bot.poster.data import input_digest, sample_data
    from bot.poster.template import default_template

    template = default_template()
    template = replace(
        template,
        elements=tuple(
            replace(e, font="upload:7") for e in template.elements
        ),
    )
    data = sample_data(3, template)
    before = input_digest(data, template, {}, FontLibrary())
    upload = FontLibrary({"upload:7": (FONT_DIR / "orbitron.ttf").read_bytes()})
    assert input_digest(data, template, {}, upload) != before
