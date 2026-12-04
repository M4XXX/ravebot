"""Foreign (Notion-sourced) event names are escaped in admin-log and lineup texts."""
from unittest.mock import MagicMock, patch

from bot.ui import texts

NAME = "**x** <@&123> @everyone"


def _assert_neutral(text: str) -> None:
    assert "<@&123>" not in text and "@everyone" not in text and "**x**" not in text


def test_discord_event_report_texts_escape_the_event_name() -> None:
    err = RuntimeError("boom")
    _assert_neutral(texts.discord_event_not_recorded(NAME))
    _assert_neutral(texts.discord_event_update_failed(NAME, err))
    _assert_neutral(texts.discord_event_delete_failed(NAME, err))
    _assert_neutral(texts.discord_event_cover_refused(NAME))


def test_event_pick_line_escapes_the_event_name() -> None:
    event = MagicMock()
    with patch.object(texts, "ts", return_value="<t:1:D>"), patch.object(
        texts, "event_name", return_value=NAME
    ):
        _assert_neutral(texts.event_pick_line(1, event, False))
