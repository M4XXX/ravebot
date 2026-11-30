"""Tests for bot/poster/rules.py."""
import datetime

import pytest

from bot.db.posters import Background
from bot.poster.rules import (
    PosterState,
    choose_background,
    is_approved,
    picture_for_edit,
    picture_for_new,
)

ADMINS = {1, 2}


@pytest.mark.parametrize(
    ("votes", "approved"),
    [
        ({}, False),
        ({1: "accept"}, True),
        ({1: "accept", 2: "accept"}, True),
        ({1: "block"}, False),
        ({1: "accept", 2: "block"}, False),
        ({1: "accept", 9: "block"}, True),  # non-admin block is ignored
        ({9: "accept"}, False),  # non-admin accept does not approve
    ],
)
def test_is_approved(votes, approved):
    assert is_approved(votes, ADMINS.__contains__) is approved


def _state(poster_id, approved=False, fresh=True, closed=False):
    return PosterState(poster_id, approved, fresh, closed)


@pytest.mark.parametrize(
    ("latest", "expected"),
    [
        (None, None),
        (_state(2, approved=True), 2),
        (_state(2), None),
        (_state(2, approved=True, fresh=False), None),
        # a closed review cannot be blocked: never attached anew
        (_state(2, approved=True, closed=True), None),
    ],
)
def test_picture_for_new(latest, expected):
    assert picture_for_new(latest) == expected


@pytest.mark.parametrize(
    ("latest", "shown", "expected"),
    [
        (None, None, None),
        # new version approved and fresh replaces the old picture
        (_state(2, approved=True), _state(1, approved=True, fresh=False), 2),
        (_state(2, approved=True), None, 2),
        # new version pending: the old approved picture stays
        (_state(2), _state(1, approved=True, fresh=False), 1),
        (_state(2), None, None),
        # the shown picture got blocked
        (_state(2), _state(1, fresh=False), None),
        (_state(1), _state(1), None),
        # latest is stale, the shown one is still approved
        (
            _state(1, approved=True, fresh=False),
            _state(1, approved=True, fresh=False),
            1,
        ),
        (_state(2, approved=True, fresh=False), None, None),
        (None, _state(1, approved=True, fresh=False), 1),
        # the shown version stays while approved, even if its review is closed
        (_state(2, approved=True, closed=True), _state(1, approved=True, closed=True), 1),
        (_state(2, approved=True, closed=True), None, None),
    ],
)
def test_picture_for_edit(latest, shown, expected):
    assert picture_for_edit(latest, shown) == expected


def _time(day):
    return datetime.datetime(2026, 11, day, tzinfo=datetime.UTC)


def _bg(attachment_id, posted, used=None, state="ok"):
    return Background(
        attachment_id=attachment_id,
        guild_id=1,
        channel_id=2,
        message_id=3,
        posted_at=_time(posted),
        state=state,
        last_used_at=None if used is None else _time(used),
    )


def _choose(backgrounds, tried=(), assigned=()):
    chosen = choose_background(backgrounds, set(tried), set(assigned))
    return None if chosen is None else chosen.attachment_id


def test_no_background():
    assert _choose([]) is None


def test_only_ok_backgrounds_are_chosen():
    backgrounds = [_bg(1, 3, state="rejected"), _bg(2, 2, state="removed"), _bg(3, 1)]
    assert _choose(backgrounds) == 3
    assert _choose(backgrounds[:2]) is None


def test_newest_unused_first():
    backgrounds = [_bg(1, 9, used=1), _bg(2, 2), _bg(3, 5)]
    assert _choose(backgrounds) == 3


def test_least_recently_used_when_all_used():
    backgrounds = [_bg(1, 9, used=8), _bg(2, 2, used=4), _bg(3, 5, used=6)]
    assert _choose(backgrounds) == 2


def test_tried_backgrounds_are_excluded():
    backgrounds = [_bg(1, 1), _bg(2, 2)]
    assert _choose(backgrounds, tried={2}) == 1
    assert _choose(backgrounds, tried={1, 2}) is None


def test_assigned_backgrounds_are_skipped_while_others_exist():
    backgrounds = [_bg(1, 1, used=1), _bg(2, 2)]
    assert _choose(backgrounds, assigned={2}) == 1


def test_assigned_backgrounds_are_used_when_nothing_else_remains():
    backgrounds = [_bg(1, 1), _bg(2, 2)]
    assert _choose(backgrounds, assigned={1, 2}) == 2
    assert _choose(backgrounds, tried={2}, assigned={1}) == 1
