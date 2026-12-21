import pytest

from bot.services.dj_validation import (
    HOST_WARNING,
    MAX_LINK_LENGTH,
    MAX_NAME_LENGTH,
    MAX_VRCHAT_LENGTH,
    SHAPE_WARNING,
    check_link,
    check_name,
    check_optional_link,
    check_vrchat,
    clean_text,
    name_error,
    normalize_link,
    stream_link_ok,
)


def test_limits() -> None:
    assert MAX_NAME_LENGTH == 80
    assert MAX_VRCHAT_LENGTH == 80
    assert MAX_LINK_LENGTH == 500


def test_stream_link_ok_true() -> None:
    assert stream_link_ok("twitch.tv/x")
    assert stream_link_ok("https://www.YouTube.com/c/x")
    assert stream_link_ok("rtspt://stream.vrcdn.live/live/x")


def test_stream_link_ok_false() -> None:
    assert not stream_link_ok("example.com/live")
    assert not stream_link_ok("")


def test_normalize_link() -> None:
    assert normalize_link("twitch.tv/x") == "https://twitch.tv/x"
    assert normalize_link("http://twitch.tv/x") == "http://twitch.tv/x"
    assert normalize_link("  HTTPS://Twitch.tv/x ") == "HTTPS://Twitch.tv/x"


def test_normalize_link_keeps_any_scheme() -> None:
    assert normalize_link("rtspt://stream.vrcdn.live/x") == "rtspt://stream.vrcdn.live/x"
    assert normalize_link("  rtmp://stream.vrcdn.live/x ") == "rtmp://stream.vrcdn.live/x"


def test_clean_text() -> None:
    assert clean_text("  Neon   Fox ") == "Neon Fox"


def test_name_error() -> None:
    assert name_error("") == "empty"
    assert name_error("   ") == "empty"
    assert name_error("x" * 81) == "too_long"
    assert name_error("x" * 80) is None


def test_check_link_with_spaces_warns_and_keeps_the_text() -> None:
    res = check_link("my stream", "stream link")
    assert res.value == "https://my stream" and res.error is None
    assert res.warnings == (SHAPE_WARNING,)


def test_check_link_unknown_host_warns() -> None:
    res = check_link("mixcloud.com/x", "stream link")
    assert res.value == "https://mixcloud.com/x" and res.warnings == (HOST_WARNING,)
    assert HOST_WARNING == "Not a Twitch, YouTube or VRCDN link. It is saved as typed."


def test_check_link_known_host_has_no_warnings() -> None:
    res = check_link("twitch.tv/a", "stream link")
    assert res.value == "https://twitch.tv/a" and res.error is None and res.warnings == ()


def test_check_link_keeps_other_schemes_with_host_warning() -> None:
    res = check_link("rtmp://host/live", "stream link")
    assert res.value == "rtmp://host/live" and res.warnings == (HOST_WARNING,)


def test_check_link_missing_host_warns() -> None:
    res = check_link("https://", "stream link")
    assert res.error is None and res.warnings == (SHAPE_WARNING,)


def test_check_link_refuses_empty_and_too_long() -> None:
    assert check_link("  ", "stream link").error == "The stream link is required."
    assert check_link("", "stream link").value is None
    long = check_link("twitch.tv/" + "x" * 500, "stream link")
    assert long.value is None and long.error == "The stream link is too long."


def test_check_optional_link() -> None:
    assert check_optional_link(None).value is None and check_optional_link("  ").error is None
    res = check_optional_link("two words")
    assert res.value == "https://two words" and res.warnings == (SHAPE_WARNING,)


# --- characters that cannot be stored or that hide in a name ---


@pytest.mark.parametrize(
    "char",
    ["\x00", "\x07", "\x7f", "\x9f", "\u00ad", "\u061c", "\u200b", "\u200e", "\u200f",
     "\u202a", "\u202e", "\u2060", "\u2066", "\u2069", "\ufeff", "\ud800", "\udfff"],
)
def test_control_and_direction_characters_are_removed(char: str) -> None:
    assert clean_text(f"{char}Neon{char}Fox {char} One") == "NeonFox One"
    assert name_error(char) == "empty"
    assert check_name(f"Neon{char}Fox") == ("NeonFox", None)
    assert check_vrchat(char) == (None, None)
    assert normalize_link(f"twitch.tv/{char}x") == "https://twitch.tv/x"
    assert check_link(f"twitch.tv/{char}x{char}", "stream link").value == "https://twitch.tv/x"
    assert check_link(char, "stream link").error == "The stream link is required."
    assert check_optional_link(f" {char} ").value is None


@pytest.mark.parametrize("char", ["\n", "\t", "\r", "\x1f", "\x85", "\u2028", "\u2029"])
def test_whitespace_controls_become_a_space(char: str) -> None:
    assert clean_text(f"Neon{char}Fox") == "Neon Fox"
    assert check_link(f"my{char}stream", "stream link").value == "https://my stream"


def test_the_name_limit_counts_only_kept_characters() -> None:
    assert check_name("x" * 80 + "\x00") == ("x" * 80, None)


def test_joiners_are_kept_inside_a_name_but_a_name_of_joiners_is_empty() -> None:
    singer = "DJ \U0001f469\u200d\U0001f3a4"  # an emoji made of two joined ones
    assert clean_text(singer) == singer
    assert clean_text("\u0646\u200c\u0645") == "\u0646\u200c\u0645"
    assert name_error("\u200d\u200c") == "empty"
    assert clean_text("Neon\u200d \u200d") == "Neon"
