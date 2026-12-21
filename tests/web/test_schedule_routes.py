"""Tests for the schedule pages of the admin page (routes, forms, escaping, apply)."""
import datetime

import aiohttp
import pytest

from bot.results import ActionResult
from bot.services.schedule import ScheduleDate
from bot.services.schedule_rules import Rule
from bot.services.schedule_settings import (
    SAVE_FAILED,
    SAVED,
    SAVED_EVENTS_LATER,
    GridSettings,
    SchedulePlan,
)
from bot.ui import texts
from bot.web import schedule_page
from bot.web.auth import SessionManager
from bot.web.schedule_page import (
    PendingView,
    RuleView,
    ScheduleOverview,
    SchedulePageService,
    plan_digest,
)
from tests.notion.factories import make_event
from tests.web.test_app import FakeService, _auth, make_client

DAY = datetime.date(2026, 12, 5)
EVENT = make_event(
    event_id="2026-12-05 Rave Night", page_id="uid-1", date=DAY,
    genre="Techno", location="Hall A", notes="Bring <b>water</b>",
)
RULE = Rule(3, "location", "Hall B", 2, DAY)


class FakeSchedule:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.pending_changes: list[PendingView] = []
        self.result = ActionResult(True, "Done.")
        self.event = EVENT
        self.events = [ScheduleDate(DAY, EVENT), ScheduleDate(DAY + datetime.timedelta(7), None)]
        self.plan = SchedulePlan(False, [], [], 0, None)
        self.numbers = {3: 1, 9: 2}

    async def overview(self):
        return ScheduleOverview(
            True, 7, "2026-12-05", 6, {"genre": "House"},
            [RuleView(RULE, "Rave Night · 05.12.2026")],
            self.events, self.events, len(self.pending_changes),
        )

    async def set_clean_old(self, on):
        self.calls.append(("clean", on))
        return self.result

    async def has_pending(self):
        return bool(self.pending_changes)

    async def set_defaults(self, name, genre, location):
        self.calls.append(("defaults", name, genre, location))
        return self.result

    async def add_rule(self, field, value, every, start):
        self.calls.append(("add", field, value, every, start))
        return self.result

    async def edit_rule(self, rule_id, field, value, every, start):
        self.calls.append(("edit", rule_id, field, value, every, start))
        return self.result

    async def remove_rule(self, rule_id):
        self.calls.append(("remove", rule_id))
        return self.result

    async def get_rule(self, rule_id):
        return RuleView(RULE, "Rave Night · 05.12.2026") if rule_id == 3 else None

    async def anchor_options(self, current=None):
        return [("Rave Night · 05.12.2026", "2026-12-05")]

    async def get_event(self, uid):
        return self.event if uid == "uid-1" else None

    async def set_event(self, uid, name, genre, location, note, original=None):
        self.calls.append(("event", uid, name, genre, location, note))
        self.original = original
        return self.result

    async def pending(self):
        return self.pending_changes

    async def apply(self, choice, picks, shown):
        self.calls.append(("apply", choice, picks, shown))
        return self.result

    parse_settings = staticmethod(SchedulePageService.parse_settings)

    async def preview_change(self, new):
        self.calls.append(("preview", new))
        return self.plan

    async def change_context(self):
        return STORED, dict(self.numbers)

    async def confirm_change(self, new, drops, digest):
        self.calls.append(("confirm", new, drops, digest))
        return self.result


def _service() -> FakeService:
    service = FakeService()
    service.schedule = FakeSchedule()
    return service


def _form(csrf: str, **fields) -> aiohttp.FormData:
    form = aiohttp.FormData()
    form.add_field("csrf", csrf)
    for key, value in fields.items():
        for item in value if isinstance(value, list) else [value]:
            form.add_field(key, item)
    return form


async def test_schedule_page_lists_defaults_rules_and_events() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()
    service.schedule.pending_changes = [PendingView("uid-1", "genre", "x")]
    async with make_client(service, sessions) as client:
        text = await (await client.get("/schedule", headers=headers)).text()
        dash = await (await client.get("/", headers=headers)).text()
    assert 'value="House"' in text
    assert "#3" in text and "Hall B" in text and "/schedule/rules/3/edit" in text
    assert "/schedule/rules/3/remove" in text
    assert "Techno" in text and "Hall A" in text and "/schedule/events/uid-1" in text
    assert "1 upcoming event differ from the rules" in text and "/schedule/apply" in text
    assert "Not created yet" in text
    assert 'href="/schedule"' in dash


async def test_schedule_requires_login() -> None:
    async with make_client(_service()) as client:
        resp = await client.get("/schedule", allow_redirects=False)
        post = await client.post("/schedule/defaults", data={"genre": "x"}, allow_redirects=False)
    assert resp.status == 303 and resp.headers["Location"] == "/login"
    assert post.status == 303


@pytest.mark.parametrize(
    "path",
    ["/schedule/defaults", "/schedule/rules/add", "/schedule/rules/3/edit",
     "/schedule/rules/3/remove", "/schedule/events/uid-1", "/schedule/apply",
     "/schedule/settings", "/schedule/settings/confirm"],
)
async def test_post_without_csrf_refused(path) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(path, headers=headers, data=_form("wrong"))
    assert resp.status == 403
    assert service.schedule.calls == []


async def test_add_rule_conflict_rerenders_with_message() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.result = ActionResult(
        False, "This rule collides with #3 (x). Remove that rule first."
    )
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/schedule/rules/add", headers=headers,
            data=_form(csrf, field="location", value="Hall C", every="2", start="2026-12-05"),
            allow_redirects=False,
        )
        text = await resp.text()
    assert resp.status == 400 and "collides with #3" in text and 'value="Hall C"' in text


async def test_add_rule_redirects_to_apply_when_pending() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.pending_changes = [PendingView("uid-1", "genre", "x")]
    data = dict(field="genre", value="House", every="1", start="2026-12-05")
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/schedule/rules/add", headers=headers, data=_form(csrf, **data), allow_redirects=False
        )
        assert resp.status == 303
        assert resp.headers["Location"] == "/schedule/apply?done=rule-added"
        service.schedule.pending_changes = []
        resp = await client.post(
            "/schedule/rules/add", headers=headers, data=_form(csrf, **data), allow_redirects=False
        )
        assert resp.status == 303 and resp.headers["Location"] == "/schedule?done=rule-added"
        page = await (await client.get(resp.headers["Location"], headers=headers)).text()
        assert "The rule was added." in page
    assert service.schedule.calls[0] == ("add", "genre", "House", "1", "2026-12-05")


async def test_apply_selected_applies_only_picks() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.pending_changes = [
        PendingView("uid-1", "genre", "a"), PendingView("uid-2", "location", "b"),
    ]
    async with make_client(service, sessions) as client:
        page = await (await client.get("/schedule/apply", headers=headers)).text()
        resp = await client.post(
            "/schedule/apply", headers=headers,
            data=_form(csrf, choice="selected", pick=["uid-2:location"],
                       shown=["uid-1:genre", "uid-2:location"]),
            allow_redirects=False,
        )
    assert "Apply to all" in page and "Apply selected" in page and "Keep all as they are" in page
    assert resp.status == 303 and resp.headers["Location"].endswith("done=applied")
    assert service.schedule.calls == [
        ("apply", "selected", ["uid-2:location"], ["uid-1:genre", "uid-2:location"])
    ]


async def test_event_edit_empty_field_clears() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        form = await (await client.get("/schedule/events/uid-1", headers=headers)).text()
        resp = await client.post(
            "/schedule/events/uid-1", headers=headers,
            data=_form(csrf, name="Special", genre="", location="Hall A", note=""),
            allow_redirects=False,
        )
        missing = await client.get("/schedule/events/nope", headers=headers)
    assert 'value="Techno"' in form and "Bring &lt;b&gt;water" in form
    assert resp.status == 303 and resp.headers["Location"] == "/schedule?done=event-saved"
    assert service.schedule.calls == [("event", "uid-1", "Special", "", "Hall A", "")]
    assert missing.status == 404


async def test_event_form_sends_the_values_it_first_showed() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        form = await (await client.get("/schedule/events/uid-1", headers=headers)).text()
        await client.post(
            "/schedule/events/uid-1", headers=headers,
            data=_form(
                csrf, genre="Techno", location="", note="x",
                orig_name="Rave Night", orig_genre="Techno", orig_location="", orig_note="",
            ),
            allow_redirects=False,
        )
    assert 'name="orig_genre" value="Techno"' in form
    assert service.schedule.original == {
        "name": "Rave Night", "genre": "Techno", "location": "", "note": "",
    }


async def test_values_are_html_escaped() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()
    service.schedule.event = make_event(
        event_id="2026-12-05 Rave Night", page_id="uid-1", date=DAY,
        genre="<script>alert(1)</script>", location='"><img src=x>',
    )
    service.schedule.events = [ScheduleDate(DAY, service.schedule.event)]
    async with make_client(service, sessions) as client:
        text = await (await client.get("/schedule", headers=headers)).text()
        form = await (await client.get("/schedule/events/uid-1", headers=headers)).text()
    for page in (text, form):
        assert "<script>alert" not in page and "<img src=x>" not in page
    assert "&lt;script&gt;" in text


async def test_rule_edit_and_remove_flow() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        edit = await (await client.get("/schedule/rules/3/edit", headers=headers)).text()
        remove = await (await client.get("/schedule/rules/3/remove", headers=headers)).text()
        gone = await client.get("/schedule/rules/9/edit", headers=headers)
        await client.post(
            "/schedule/rules/3/edit", headers=headers,
            data=_form(csrf, value="Hall X", every="3", start="2026-12-05"),
        )
        await client.post("/schedule/rules/3/remove", headers=headers, data=_form(csrf))
    assert 'value="Hall B"' in edit and "Remove rule #3" in remove
    assert gone.status == 404
    assert service.schedule.calls == [
        ("edit", 3, "location", "Hall X", "3", "2026-12-05"), ("remove", 3),
    ]


@pytest.mark.parametrize(
    ("path", "fields"),
    [
        ("/schedule/defaults", {"genre": "x", "location": "y"}),
        ("/schedule/rules/add",
         {"field": "genre", "value": "x", "every": "1", "start": "2026-12-05"}),
        ("/schedule/rules/3/edit", {"value": "x", "every": "1", "start": "2026-12-05"}),
        ("/schedule/rules/3/remove", {}),
        ("/schedule/events/uid-1", {"genre": "x", "location": "", "note": ""}),
        ("/schedule/apply", {"choice": "all"}),
        ("/schedule/settings", {"interval": "14", "lookahead": "6", "first_date": ""}),
        ("/schedule/settings/confirm",
         {"interval": "14", "lookahead": "6", "first_date": "", "digest": "x"}),
    ],
)
async def test_schedule_writes_refused_in_maintenance(path, fields) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.maintenance = lambda: texts.MAINTENANCE
    async with make_client(service, sessions) as client:
        resp = await client.post(path, headers=headers, data=_form(csrf, **fields))
        assert resp.status == 503
        assert texts.MAINTENANCE in await resp.text()
    assert service.schedule.calls == []


async def test_remove_and_defaults_redirect_and_keep_does_not_loop() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        gone = await client.post(
            "/schedule/rules/3/remove", headers=headers, data=_form(csrf), allow_redirects=False
        )
        service.schedule.pending_changes = [PendingView("uid-1", "genre", "x")]
        keep = await client.post(
            "/schedule/apply", headers=headers,
            data=_form(csrf, choice="keep", shown=["uid-1:genre"]), allow_redirects=False,
        )
        unknown = await client.get("/schedule?done=%3Cb%3E", headers=headers)
        page = await unknown.text()
    assert gone.headers["Location"] == "/schedule?done=rule-removed"
    assert keep.status == 303 and keep.headers["Location"] == "/schedule?done=kept"
    assert unknown.status == 200 and "%3Cb%3E" not in page and 'class="msg ok' not in page


async def test_apply_accepts_a_body_with_104_changes_and_other_posts_stay_small() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    shown = [f"{'0123456789abcdef' * 2}-{i // 2}:{'genre' if i % 2 else 'location'}"
             for i in range(104)]
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/schedule/apply", headers=headers,
            data=_form(csrf, choice="all", shown=shown, pick=shown), allow_redirects=False,
        )
        big = await client.post(
            "/schedule/defaults", headers=headers,
            data=_form(csrf, genre="x" * 5000), allow_redirects=False,
        )
    assert resp.status == 303
    assert service.schedule.calls[0][3] == shown
    assert big.status == 413


@pytest.mark.parametrize(
    ("path", "fields"),
    [
        ("/schedule/defaults", {"genre": "x", "location": "y"}),
        ("/schedule/rules/add",
         {"field": "genre", "value": "x", "every": "1", "start": "2026-12-05"}),
        ("/schedule/rules/3/edit", {"value": "x", "every": "1", "start": "2026-12-05"}),
        ("/schedule/rules/3/remove", {}),
        ("/schedule/events/uid-1", {"genre": "x", "location": "", "note": ""}),
        ("/schedule/apply", {"choice": "all"}),
        ("/schedule/settings", {"interval": "14", "lookahead": "6", "first_date": ""}),
        ("/schedule/settings/confirm",
         {"interval": "14", "lookahead": "6", "first_date": "", "digest": "x"}),
    ],
)
async def test_schedule_posts_without_service_show_not_ready(path, fields) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = FakeService()
    service.schedule = None
    async with make_client(service, sessions) as client:
        resp = await client.post(path, headers=headers, data=_form(csrf, **fields))
        assert resp.status == 503
        assert texts.SCHEDULE_NOT_READY in await resp.text()


# --- the editable Schedule tile ----------------------------------------------------

RULE_B = Rule(9, "genre", "Techno", 4, DAY)
MOVED = Rule(3, "location", "Hall B", 2, DAY + datetime.timedelta(14))
SETTINGS = {"enabled": "on", "interval": "14", "first_date": "", "lookahead": "6"}
NEW_GRID = GridSettings(True, 14, None, 6)
STORED = GridSettings(True, 7, DAY, 6)  # FakeSchedule.change_context


def _changing_plan() -> SchedulePlan:
    return SchedulePlan(True, [(RULE, MOVED)], [(RULE, RULE_B)], 2, None)


async def test_schedule_tile_is_an_edit_form() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()
    service.schedule.events = [ScheduleDate(DAY, None)]  # no scheduled event yet
    async with make_client(service, sessions) as client:
        text = await (await client.get("/schedule", headers=headers)).text()
    start = text.index('action="/schedule/settings"')
    tile = text[start:text.index("</form>", start)]
    head = tile[tile.index('<div class="cardhead">'):tile.index('<div class="fld')]
    assert "<h3>Schedule</h3>" in head and 'role="switch"' in head and 'name="enabled"' in head
    assert "checked" in head
    assert 'type="number"' in tile and 'name="interval"' in tile and 'value="7"' in tile
    assert 'name="lookahead"' in tile and 'value="6"' in tile
    assert '<input class="in" type="date" id="f-first_date" name="first_date" ' \
        'value="2026-12-05"' in tile
    assert 'max="365"' in tile and 'max="52"' in tile
    row = tile[tile.index('<div class="idrow end">'):]
    assert 'name="lookahead"' in row.split("</div><div", 1)[0]
    assert '<button class="btn" type="submit">Save</button>' in row.split("</div><div", 1)[0]
    assert "Change these with /setup" not in text


async def test_switch_and_lookahead_only_apply_without_confirmation() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/schedule/settings", headers=headers,
            data=_form(csrf, interval="7", first_date="", lookahead="9"), allow_redirects=False,
        )
        shown = await (await client.get(resp.headers["Location"], headers=headers)).text()
    assert resp.status == 303 and resp.headers["Location"] == "/schedule?done=settings"
    grid = GridSettings(False, 7, None, 9)
    assert service.schedule.calls == [
        ("preview", grid),
        ("confirm", grid, frozenset(), plan_digest(service.schedule.plan, STORED, grid)),
    ]
    assert SAVED in shown


async def test_saved_but_events_later_has_its_own_message() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.result = ActionResult(True, SAVED_EVENTS_LATER)
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/schedule/settings", headers=headers, data=_form(csrf, **SETTINGS),
            allow_redirects=False,
        )
        shown = await (await client.get(resp.headers["Location"], headers=headers)).text()
    assert resp.headers["Location"] == "/schedule?done=settings-later"
    assert SAVED_EVENTS_LATER in shown


async def test_interval_change_shows_the_confirmation() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.plan = _changing_plan()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/schedule/settings", headers=headers, data=_form(csrf, **SETTINGS),
            allow_redirects=False,
        )
        text = await resp.text()
    assert resp.status == 200
    assert [c[0] for c in service.schedule.calls] == ["preview"]  # nothing stored
    assert "Confirm schedule change" in text
    assert "One event every 7 days → 14 days." in text
    assert "05.12.2026 → 19.12.2026" in text and "Rule 1" in text
    assert "2 new events will be created" in text
    assert 'action="/schedule/settings/confirm"' in text
    digest = plan_digest(service.schedule.plan, STORED, NEW_GRID)
    assert f'<input type="hidden" name="digest" value="{digest}">' in text
    assert f'<input type="hidden" name="csrf" value="{csrf}">' in text
    for name, value in (("enabled", "on"), ("interval", "14"), ("first_date", ""),
                        ("lookahead", "6")):
        assert f'<input type="hidden" name="{name}" value="{value}">' in text
    assert 'type="radio" name="keep_0" value="a"' in text
    assert 'type="radio" name="keep_0" value="b"' in text
    assert "Keep rule 1 (remove rule 2)" in text and "Keep rule 2 (remove rule 1)" in text
    assert "checked" not in text[text.index('name="keep_0"') - 40:]
    assert '<button class="btn g" type="submit" name="resolve_all" value="1">' \
        "Resolve all: keep the earlier rule</button>" in text
    assert '<a class="btn g cancel" href="/schedule">Cancel</a>' in text


async def test_resolve_all_preselects_the_lower_rule_number() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.plan = _changing_plan()
    service.schedule.numbers = {3: 2, 9: 1}  # rule 9 is shown as rule 1: the earlier one
    digest = plan_digest(service.schedule.plan, STORED, NEW_GRID)
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/schedule/settings/confirm", headers=headers,
            data=_form(csrf, **SETTINGS, digest=digest, resolve_all="1"),
        )
        text = await resp.text()
    assert resp.status == 200
    assert 'name="keep_0" value="b" checked' in text
    assert 'name="keep_0" value="a" checked' not in text
    assert not any(c[0] == "confirm" for c in service.schedule.calls)


async def test_confirm_passes_the_dropped_rule_and_hands_over_to_apply() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.plan = _changing_plan()
    digest = plan_digest(service.schedule.plan, STORED, NEW_GRID)
    async with make_client(service, sessions) as client:
        done = await client.post(
            "/schedule/settings/confirm", headers=headers,
            data=_form(csrf, **SETTINGS, digest=digest, keep_0="b"), allow_redirects=False,
        )
        service.schedule.pending_changes = [PendingView("uid-1", "genre", "x")]
        pending = await client.post(
            "/schedule/settings/confirm", headers=headers,
            data=_form(csrf, **SETTINGS, digest=digest, keep_0="a"), allow_redirects=False,
        )
    assert done.status == 303 and done.headers["Location"] == "/schedule?done=settings"
    assert pending.headers["Location"] == "/schedule/apply?done=settings"
    confirms = [c for c in service.schedule.calls if c[0] == "confirm"]
    assert confirms == [
        ("confirm", NEW_GRID, frozenset({3}), digest),
        ("confirm", NEW_GRID, frozenset({9}), digest),
    ]


@pytest.mark.parametrize(
    ("message", "stale"),
    [(schedule_page.SCHEDULE_CHANGED, True), (schedule_page.CHOOSE_ALL, False),
     (SAVE_FAILED, False)],
)
async def test_refused_confirm_shows_the_confirmation_again(message, stale) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.plan = _changing_plan()
    service.schedule.result = ActionResult(False, message)
    digest = plan_digest(service.schedule.plan, STORED, NEW_GRID)
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/schedule/settings/confirm", headers=headers,
            data=_form(csrf, **SETTINGS, digest="stale" if stale else digest, keep_0="b"),
        )
        text = await resp.text()
    assert resp.status == 400
    assert message in text and "Confirm schedule change" in text
    assert f'name="digest" value="{digest}"' in text  # the fresh plan to review
    # the choice made is kept unless the plan it pointed at changed
    assert ('name="keep_0" value="b" checked' in text) is not stale


@pytest.mark.parametrize(
    ("fields", "label"),
    [
        ({"interval": "0"}, "One event every (days)"),
        ({"lookahead": "0"}, "Future events kept ready"),
        ({"lookahead": "999999"}, "Future events kept ready"),
        ({"first_date": "2026-02-31"}, "First event date"),
        ({"interval": "<b>x</b>"}, "One event every (days)"),
    ],
)
async def test_bad_settings_rerender_the_tile_and_store_nothing(fields, label) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.events = [ScheduleDate(DAY, None)]  # the first date field is shown
    async with make_client(service, sessions) as client:
        for path in ("/schedule/settings", "/schedule/settings/confirm"):
            resp = await client.post(
                path, headers=headers,
                data=_form(csrf, **{**SETTINGS, **fields}, digest="x"),
            )
            text = await resp.text()
            assert resp.status == 400
            assert label in text and 'action="/schedule/settings"' in text
            assert "<b>x</b>" not in text
    typed = next(iter(fields.values()))
    if "<" not in typed:
        assert f'value="{typed}"' in text
    assert service.schedule.calls == []


async def test_plan_refusal_rerenders_the_tile() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.plan = SchedulePlan(True, [], [], 0, texts.SETUP_RULES_NO_GRID)
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/schedule/settings", headers=headers, data=_form(csrf, **SETTINGS)
        )
        text = await resp.text()
    assert resp.status == 400 and "work out the dates of the new schedule" in text
    assert [c[0] for c in service.schedule.calls] == ["preview"]


async def test_confirm_body_may_hold_many_choices_and_settings_stays_small() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.plan = _changing_plan()
    choices = {f"keep_{i}": "a" for i in range(600)}
    async with make_client(service, sessions) as client:
        many = await client.post(
            "/schedule/settings/confirm", headers=headers,
            data=_form(csrf, **SETTINGS, digest="x", **choices), allow_redirects=False,
        )
        big = await client.post(
            "/schedule/settings", headers=headers,
            data=_form(csrf, **SETTINGS, pad="x" * 5000), allow_redirects=False,
        )
    assert many.status == 303
    assert big.status == 413


async def test_resolve_all_resolves_three_rules_on_one_event() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    rule_c = Rule(11, "genre", "House", 1, DAY)
    service.schedule.plan = SchedulePlan(
        True, [], [(RULE, RULE_B), (RULE, rule_c), (RULE_B, rule_c)], 0, None
    )
    service.schedule.numbers = {3: 1, 9: 2, 11: 3}
    digest = plan_digest(service.schedule.plan, STORED, NEW_GRID)
    async with make_client(service, sessions) as client:
        text = await (await client.post(
            "/schedule/settings/confirm", headers=headers,
            data=_form(csrf, **SETTINGS, digest=digest, resolve_all="1"),
        )).text()
        checked = {
            i: v for i in range(3) for v in "ab"
            if f'name="keep_{i}" value="{v}" checked' in text
        }
        resp = await client.post(
            "/schedule/settings/confirm", headers=headers,
            data=_form(csrf, **SETTINGS, digest=digest,
                       **{f"keep_{i}": v for i, v in checked.items()}),
            allow_redirects=False,
        )
    assert checked[0] == "a" and checked[1] == "a"  # rule 1 is kept against 2 and 3
    assert len(checked) == 3
    assert resp.status == 303
    confirms = [c for c in service.schedule.calls if c[0] == "confirm"]
    assert confirms == [("confirm", NEW_GRID, frozenset({9, 11}), digest)]


async def test_non_ascii_digit_choice_is_ignored_not_a_crash() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.plan = _changing_plan()
    service.schedule.result = ActionResult(False, schedule_page.CHOOSE_ALL)
    digest = plan_digest(service.schedule.plan, STORED, NEW_GRID)
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/schedule/settings/confirm", headers=headers,
            data=_form(csrf, **SETTINGS, digest=digest, **{"keep_\u00b2": "a"}),
        )
        text = await resp.text()
    assert resp.status == 400 and schedule_page.CHOOSE_ALL in text
    confirms = [c for c in service.schedule.calls if c[0] == "confirm"]
    assert confirms == [("confirm", NEW_GRID, frozenset(), digest)]


async def test_confirmation_lists_events_left_off_the_grid() -> None:
    from tests.notion.factories import make_event

    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    off = ScheduleDate(DAY, make_event(event_id="2026-12-05 <i>Club</i> Night", date=DAY))
    service.schedule.plan = SchedulePlan(True, [], [], 0, None, [off])
    async with make_client(service, sessions) as client:
        text = await (await client.post(
            "/schedule/settings", headers=headers, data=_form(csrf, **SETTINGS)
        )).text()
    assert "not on the new grid" in text and "they stay as they are" in text
    assert "&lt;i&gt;Club&lt;/i&gt; Night \u00b7 05.12.2026" in text
    assert "<i>Club</i>" not in text


async def test_confirmation_without_off_grid_events_has_no_such_line() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.plan = _changing_plan()
    async with make_client(service, sessions) as client:
        text = await (await client.post(
            "/schedule/settings", headers=headers, data=_form(csrf, **SETTINGS)
        )).text()
    assert "Confirm schedule change" in text and "not on the new grid" not in text


async def test_confirmation_escapes_rule_values() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    evil = Rule(9, "genre", "<b>x</b>", 4, DAY)
    service.schedule.plan = SchedulePlan(True, [(evil, evil)], [(RULE, evil)], 0, None)
    async with make_client(service, sessions) as client:
        text = await (await client.post(
            "/schedule/settings", headers=headers, data=_form(csrf, **SETTINGS)
        )).text()
    assert "<b>x</b>" not in text and "&lt;b&gt;x&lt;/b&gt;" in text


async def test_save_defaults_button_sits_in_the_location_row() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        text = await (await client.get("/schedule", headers=headers)).text()
    start = text.index('action="/schedule/defaults"')
    assert '<div class="idrow end">' in text[start:]
    row = text[start:].split('<div class="idrow end">', 1)[1].split('<div class="idhelp">', 1)[0]
    assert 'name="genre"' in row and 'name="location"' in row and ">Save</button>" in row
    assert row.index('name="genre"') < row.index('name="location"') < row.index(">Save</button>")
    assert "Optional" not in row and "max. 80 characters" not in row


@pytest.mark.parametrize(("fields", "on"), [({"clean_old": "on"}, True), ({}, False)])
async def test_clean_old_messages_switch_is_saved(fields, on) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post("/schedule/lineup", headers=headers, data=_form(csrf, **fields),
                                 allow_redirects=False)
        page = await (await client.get(resp.headers["Location"], headers=headers)).text()
    assert resp.status == 303 and ("clean", on) in service.schedule.calls
    assert (schedule_page.CLEAN_ON if on else schedule_page.CLEAN_OFF) in page
    assert "Clean old messages in the DJ channel" in page


@pytest.mark.parametrize(("fields", "on"), [({"clean_old": "on"}, True), ({}, False)])
async def test_clean_old_messages_switch_answers_the_script_with_json(fields, on) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/schedule/lineup", headers=headers | {"Accept": "application/json"},
            data=_form(csrf, **fields), allow_redirects=False,
        )
        data = await resp.json()
    assert resp.status == 200 and ("clean", on) in service.schedule.calls
    assert data["ok"] is True and data["message"]


async def test_clean_old_messages_tile_warns_and_needs_no_save_button() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        text = await (await client.get("/schedule", headers=headers)).text()
    tile = text.split('action="/schedule/lineup"', 1)[1].split("</form>", 1)[0]
    assert tile.startswith(" data-autosave")
    assert "cannot be restored" in tile.split('data-confirm-text="', 1)[1].split('"', 1)[0]
    assert "Save" not in tile.split("<noscript>", 1)[0]  # only without JavaScript


async def test_schedule_tile_shows_the_next_event_instead_of_the_first_date() -> None:
    """Once a scheduled event is upcoming a first date has no effect; the stored value is
    sent along unchanged."""
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.schedule.events = [
        ScheduleDate(DAY - datetime.timedelta(7), None), ScheduleDate(DAY, EVENT)
    ]
    async with make_client(service, sessions) as client:
        text = await (await client.get("/schedule", headers=headers)).text()
        # A refused save keeps the stored date, whatever was posted
        refused = await client.post(
            "/schedule/settings", headers=headers,
            data=_form(csrf, interval="x", lookahead="6", first_date="1999-01-01"),
        )
        again = await refused.text()
    assert refused.status == 400
    for page in (text, again):
        assert 'type="date" id="f-first_date"' not in page
        assert '<input type="hidden" name="first_date" value="2026-12-05">' in page
        assert "Next scheduled event: <b>Sat 05.12.2026</b>." in page
        assert "New events follow every 7 days after the latest one." in page


@pytest.mark.parametrize(("enabled", "interval", "text"), [
    (True, 1, "New events follow every day after the latest one."),
    (False, 7, "Scheduled events are off: no new ones are added."),
])
def test_next_event_line(enabled, interval, text) -> None:
    from bot.web.pages import render_schedule

    overview = ScheduleOverview(
        enabled, interval, None, 6, {}, [], [ScheduleDate(DAY, EVENT)], [], 0
    )
    page = render_schedule(overview, [], "t")
    assert text in page and '<input type="hidden" name="first_date" value="">' in page


async def test_event_name_fields_and_review_hint() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        page = await (await client.get("/schedule", headers=headers)).text()
        form = await (await client.get("/schedule/events/uid-1", headers=headers)).text()
        await client.post("/schedule/defaults", headers=headers, allow_redirects=False,
                          data=_form(csrf, name="House Nation", genre="", location=""))
        service.schedule.pending_changes = [
            PendingView("uid-1", "name", "a", True), PendingView("uid-1", "genre", "b"),
            PendingView("uid-2", "name", "c", False),
        ]
        apply = await (await client.get("/schedule/apply", headers=headers)).text()
    assert ">Event name</label>" in page and 'name="name"' in page
    assert 'name="name" value="Rave Night"' in form or 'value="Rave Night"' in form
    assert 'name="orig_name" value="Rave Night"' in form
    assert ("defaults", "House Nation", "", "") in service.schedule.calls
    assert "1 of the renamed events has a poster" in apply
