"""Admin history: every state-changing admin page route records one entry after success.

The routes run against a fake service whose results carry a ``Change`` (what the real
services report when something changed); the fake's ``record_history`` collects the
entries. Refused posts (CSRF, maintenance, invalid input) and results without a change
record nothing. The poster routes run against the real poster page service.
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest

from bot.poster.template import default_template, to_json
from bot.results import ActionResult, Change
from bot.services.dj_admin import DjResult
from bot.services.history import OWNER
from bot.services.history_actions import ACTIONS
from bot.services.schedule_settings import GridSettings, SchedulePlan
from bot.web.auth import SessionManager
from bot.web.service import (
    ANN_SETTINGS_SAVED,
    DE_FONT_SAVED,
    DE_SETTINGS_SAVED,
    DE_TEMPLATE_SAVED,
    DJA_SAVED,
)
from tests.web import test_poster_routes as poster_tests
from tests.web.test_app import PASSWORD, FakeService, _auth, make_client

ADMIN = "222222222222222222"
CHANGE = Change("did the thing", "before", "after", 3)
BACKUP_BYTES = b"\x1f\x8b-backup-file-content-SECRET-ROWS"
LOGO_BYTES = b"\x89PNG-logo-file-content-SECRET"
GRID = GridSettings(True, 14, None, 6)


@dataclass
class Recorded:
    actor: Any
    action: str
    summary: str
    kw: dict[str, Any]


class Recorder:
    """The history recorder of a fake service."""

    def __init__(self) -> None:
        self.entries: list[Recorded] = []

    async def record_history(self, actor: Any, action: str, summary: str, **kw: Any) -> None:
        self.entries.append(Recorded(actor, action, summary, kw))


class FakeDjs:
    def __init__(self, owner: ChangeService) -> None:
        self._owner = owner
        self.logos: list[bytes | None] = []

    def _result(self, **kw: Any) -> DjResult:
        if not self._owner.ok:
            return DjResult(False, "Refused.")
        if self._owner.change is None:  # a result that names no DJ records nothing
            kw.pop("dj_name", None)
        return DjResult(True, "Done.", **kw)

    async def list_djs(self) -> list:
        return []

    async def get_dj(self, dj_id: int) -> dict:
        return {"discord_user_id": dj_id, "dj_name": "Mara"}

    async def add_dj(self, **kw: Any) -> DjResult:
        self.logos.append(kw.get("logo"))
        return self._result(dj_name="Mara")

    async def edit_dj(self, **kw: Any) -> DjResult:
        self.logos.append(kw.get("logo"))
        changes = self._owner.dj_changes
        return self._result(dj_name="Mara", changes=changes)

    async def delete_dj(self, **kw: Any) -> DjResult:
        return self._result(dj_name="Mara", count=2)


class FakeSchedule:
    def __init__(self, owner: ChangeService) -> None:
        self._owner = owner

    def _r(self) -> ActionResult:
        return self._owner.result()

    async def set_clean_old(self, on: bool) -> ActionResult:
        return self._r()

    async def has_pending(self) -> bool:
        return False

    async def set_defaults(self, name: str, genre: str, location: str) -> ActionResult:
        return self._r()

    async def add_rule(self, *args: Any) -> ActionResult:
        return self._r()

    async def get_rule(self, rule_id: int) -> Any:
        rule = SimpleNamespace(id=rule_id, field="genre", anchor=datetime.date(2026, 12, 5))
        return SimpleNamespace(rule=rule, label="Rave")

    async def edit_rule(self, *args: Any) -> ActionResult:
        return self._r()

    async def anchor_options(self, current: Any = None) -> list:
        return []

    async def remove_rule(self, rule_id: int) -> ActionResult:
        return self._r()

    async def get_event(self, uid: str) -> Any:
        return SimpleNamespace(page_id=uid)

    async def set_event(self, *args: Any) -> ActionResult:
        return self._r()

    async def apply(self, choice: str, picks: list, shown: list) -> ActionResult:
        return self._r()

    @staticmethod
    def parse_settings(raw: dict) -> tuple[GridSettings | None, str | None]:
        return GRID, None

    async def preview_change(self, new: GridSettings) -> SchedulePlan:
        return SchedulePlan(False, [], [], 0, None)

    async def change_context(self) -> tuple[GridSettings, dict]:
        return GRID, {}

    async def confirm_change(self, new: Any, drops: Any, digest: str) -> ActionResult:
        return self._r()


class FakeEvents:
    def __init__(self, owner: ChangeService) -> None:
        self._owner = owner

    async def page(self, past: bool, order: str) -> None:
        return None  # the page itself is not under test

    async def book(self, uid: str, slot: int, dj_id: int) -> ActionResult:
        return self._owner.result()

    async def cancel(self, uid: str, slot: int, dj_id: int) -> ActionResult:
        return self._owner.result()

    async def cancel_event(self, uid: str) -> ActionResult:
        return self._owner.result()


class FakeTransfer:
    """The DJ transfer service: apply answers like the real one (change only when written)."""

    def __init__(self, owner: ChangeService) -> None:
        from bot.services.dj_transfer import PreviewStore

        self._owner = owner
        self.store = PreviewStore()

    async def apply(self, token: str, choices: Any, *, admin_name: str) -> Any:
        from bot.services.dj_transfer import ImportResult

        if not self._owner.ok:
            return ImportResult(False, "Refused.")
        return ImportResult(True, "Done.", added=["Mara"], change=self._owner.change)


class ChangeService(FakeService, Recorder):
    """Every admin page write of the real service, answering with ``CHANGE``."""

    def __init__(self) -> None:
        FakeService.__init__(self)
        Recorder.__init__(self)
        self.ok = True
        self.change: Change | None = CHANGE
        self.message = "Done."
        self.paused: str | None = None
        self.dj_changes: tuple = (("name", "Old", "Mara"),)
        self.received: list[Any] = []
        self.djs = FakeDjs(self)
        self.schedule = FakeSchedule(self)
        self.events = FakeEvents(self)
        self.transfer = FakeTransfer(self)

    def result(self, message: str | None = None) -> ActionResult:
        if not self.ok:
            return ActionResult(False, "Refused.")
        return ActionResult(True, message or self.message, change=self.change)

    def maintenance(self) -> str | None:
        return self.paused

    async def _r(self, *args: Any, message: str | None = None) -> ActionResult:
        self.received.append(args)
        return self.result(message)

    async def add_admin(self, raw: str) -> ActionResult:
        return await self._r(raw)

    async def remove_admin(self, raw: str) -> ActionResult:
        return await self._r(raw)

    async def save_admin_rights(self, raw: str, keys: list, version: str) -> ActionResult:
        return await self._r(raw)

    async def use_default_rights(self, raw: str) -> ActionResult:
        return await self._r(raw)

    async def save_default_rights(self, keys: list, version: str) -> ActionResult:
        return await self._r()

    async def booking_rules(self) -> Any:
        from bot.policy import BookingRules

        return BookingRules()

    async def set_booking_rules(self, raw: dict) -> ActionResult:
        return await self._r(raw)

    async def announcements(self) -> None:
        return None

    async def save_announcement_settings(self, raw: dict) -> ActionResult:
        return await self._r(raw, message=ANN_SETTINGS_SAVED)

    async def add_rule(self, raw: dict) -> ActionResult:
        from bot.web.service import ANN_RULE_ADDED

        return await self._r(raw, message=ANN_RULE_ADDED)

    async def get_announcement_rule(self, rule_id: int) -> Any:
        return SimpleNamespace(id=rule_id)

    async def edit_rule(self, rule_id: int, raw: dict) -> ActionResult:
        from bot.web.service import ANN_RULE_UPDATED

        return await self._r(raw, message=ANN_RULE_UPDATED)

    async def remove_rule(self, rule_id: int) -> ActionResult:
        from bot.web.service import ANN_RULE_REMOVED

        return await self._r(rule_id, message=ANN_RULE_REMOVED)

    async def save_template(self, kind: str, text: str) -> ActionResult:
        from bot.web.service import ann_template_saved

        return await self._r(kind, text, message=ann_template_saved(kind))

    async def discord_events(self) -> None:
        return None

    async def save_discord_events_enabled(self, raw: dict) -> ActionResult:
        return await self._r(raw, message=DE_SETTINGS_SAVED)

    async def save_discord_event_template(self, text: str) -> ActionResult:
        return await self._r(text, message=DE_TEMPLATE_SAVED)

    async def save_discord_event_font(self, font_id: str) -> ActionResult:
        return await self._r(font_id, message=DE_FONT_SAVED)

    async def dj_applications(self) -> None:
        return None

    async def save_dj_applications(self, raw: dict) -> ActionResult:
        return await self._r(raw, message=DJA_SAVED)

    async def clear_dj_decline(self, application_id: int) -> ActionResult:
        from bot.ui import texts

        return await self._r(application_id, message=texts.DJ_REVIEW_CLEARED_REPLY)

    async def recreate_notion(self) -> ActionResult:
        return await self._r()

    async def import_backup(self, data: bytes) -> ActionResult:
        return await self._r(len(data))

    async def rebuild_from_notion(self) -> ActionResult:
        return await self._r()

    async def resync_all(self) -> ActionResult:
        return await self._r()

    async def retry_import(self) -> ActionResult:
        return await self._r()

    async def resolve_issue(self, raw_id: str, choice: str) -> ActionResult:
        return await self._r(raw_id, choice)


def _upload(name: str, data: bytes, filename: str) -> dict[str, Any]:
    return {"__file__": (name, data, filename)}


# (route key, path posted to, form fields, refused while paused)
CASES: list[tuple[str, str, dict[str, Any], bool]] = [
    ("web:POST /admins/add", "/admins/add", {"id": ADMIN}, False),
    ("web:POST /admins/remove", "/admins/remove", {"id": ADMIN}, False),
    ("web:POST /admins/rights", "/admins/rights", {"id": ADMIN, "version": "v"}, True),
    ("web:POST /admins/rights/reset", "/admins/rights/reset", {"id": ADMIN}, True),
    ("web:POST /admins/rights/defaults", "/admins/rights/defaults", {"version": "v"}, True),
    ("web:POST /djs/add", "/djs/add",
     {"name": "Mara", **_upload("logo", LOGO_BYTES, "logo.png")}, True),
    ("web:POST /djs/edit", "/djs/edit",
     {"id": "5", "name": "Mara", **_upload("logo", LOGO_BYTES, "logo.png")}, True),
    ("web:POST /djs/delete", "/djs/delete", {"id": "5"}, True),
    ("web:POST /booking-rules", "/booking-rules", {"slot_limit_max": "3"}, True),
    ("web:POST /announcements", "/announcements", {"channel": ""}, True),
    ("web:POST /announcements/settings", "/announcements/settings", {"channel": ""}, True),
    ("web:POST /announcements/rules/add", "/announcements/rules/add",
     {"days": "2", "time": "18:00"}, True),
    ("web:POST /announcements/rules/{id}/edit", "/announcements/rules/4/edit",
     {"days": "2", "time": "18:00"}, True),
    ("web:POST /announcements/rules/{id}/remove", "/announcements/rules/4/remove", {}, True),
    ("web:POST /announcements/templates/{kind}/save", "/announcements/templates/general/save",
     {"text": "Hello {event}"}, True),
    ("web:POST /discord-events/settings", "/discord-events/settings", {"enabled": "on"}, True),
    ("web:POST /discord-events/template/save", "/discord-events/template/save",
     {"text": "Hello"}, True),
    ("web:POST /discord-events/font", "/discord-events/font", {"font": "orbitron"}, True),
    ("web:POST /dj-applications/settings", "/dj-applications/settings", {"enabled": "on"}, True),
    ("web:POST /dj-applications/clear", "/dj-applications/clear", {"id": "12"}, True),
    ("web:POST /events/book", "/events/book", {"uid": "u", "slot": "2", "dj": "5"}, True),
    ("web:POST /events/cancel", "/events/cancel", {"uid": "u", "slot": "2", "dj": "5"}, True),
    ("web:POST /events/cancel-event", "/events/cancel-event", {"uid": "u"}, True),
    ("web:POST /schedule/defaults", "/schedule/defaults", {"genre": "House"}, True),
    ("web:POST /schedule/rules/add", "/schedule/rules/add",
     {"field": "genre", "value": "House", "every": "2", "start": "2026-12-05"}, True),
    ("web:POST /schedule/rules/{id}/edit", "/schedule/rules/3/edit",
     {"value": "Techno", "every": "2", "start": "2026-12-05"}, True),
    ("web:POST /schedule/rules/{id}/remove", "/schedule/rules/3/remove", {}, True),
    ("web:POST /schedule/events/{uid}", "/schedule/events/u1",
     {"genre": "House", "location": "", "note": ""}, True),
    ("web:POST /schedule/apply", "/schedule/apply", {"choice": "all", "shown": "u1:genre"}, True),
    ("web:POST /schedule/settings", "/schedule/settings",
     {"enabled": "on", "interval": "14", "first_date": "", "lookahead": "6"}, True),
    ("web:POST /schedule/lineup", "/schedule/lineup", {"clean_old": "on"}, True),
    ("web:POST /schedule/settings/confirm", "/schedule/settings/confirm",
     {"enabled": "on", "interval": "14", "first_date": "", "lookahead": "6", "digest": "d"},
     True),
    ("web:POST /djs/import/apply", "/djs/import/apply", {"token": "t", "choice_1": "use"}, True),
    ("web:POST /notion/recreate", "/notion/recreate", {}, False),
    ("web:POST /backup/import", "/backup/import",
     _upload("backup", BACKUP_BYTES, "x.ravebot.json.gz"), False),
    ("web:POST /sync/rebuild", "/sync/rebuild", {}, False),
    ("web:POST /sync/resync", "/sync/resync", {}, False),
    ("web:POST /sync/retry-import", "/sync/retry-import", {}, False),
    ("web:POST /sync/issues/{id}", "/sync/issues/7", {"choice": "notion"}, False),
]

POSTER_KEYS = {
    "web:POST /poster/settings",
    "web:POST /poster/template/save",
    "web:POST /poster/template/reset",
    "web:POST /poster/presets/save",
    "web:POST /poster/presets/update",
    "web:POST /poster/presets/delete",
    "web:POST /poster/assets/add",
    "web:POST /poster/assets/remove",
}


def _form(csrf: str, fields: dict[str, Any]) -> aiohttp.FormData:
    form = aiohttp.FormData()
    form.add_field("csrf", csrf)
    for name, value in fields.items():
        if name == "__file__":
            field, data, filename = value
            form.add_field(field, data, filename=filename, content_type="application/octet-stream")
        else:
            form.add_field(name, value)
    return form


async def _post(service: Any, path: str, fields: dict[str, Any], csrf: str | None = None):
    sessions = SessionManager(secret=b"k" * 32)
    headers, good = _auth(sessions)
    async with make_client(service, sessions) as client:
        resp = await client.post(
            path, headers=headers, data=_form(csrf or good, fields), allow_redirects=False
        )
        await resp.read()
    return resp


def test_every_recorded_web_key_has_a_case() -> None:
    recorded = {k for k, a in ACTIONS.items() if k.startswith("web:") and a.exempt is None}
    cases = {key for key, *_ in CASES}
    assert len(cases) == len(CASES)
    assert cases | POSTER_KEYS == recorded


@pytest.mark.parametrize(("key", "path", "fields", "pausable"), CASES)
async def test_a_successful_post_records_one_entry(key, path, fields, pausable) -> None:
    service = ChangeService()
    await _post(service, path, fields)
    assert len(service.entries) == 1, service.entries
    entry = service.entries[0]
    assert entry.actor == OWNER and entry.action == key
    assert entry.summary


@pytest.mark.parametrize(("key", "path", "fields", "pausable"), CASES)
async def test_a_result_without_a_change_records_nothing(key, path, fields, pausable) -> None:
    service = ChangeService()
    service.change = None
    service.dj_changes = ()
    await _post(service, path, fields)
    assert service.entries == []


@pytest.mark.parametrize(("key", "path", "fields", "pausable"), CASES)
async def test_a_refused_result_records_nothing(key, path, fields, pausable) -> None:
    service = ChangeService()
    service.ok = False
    await _post(service, path, fields)
    assert service.entries == []


@pytest.mark.parametrize(("key", "path", "fields", "pausable"), CASES)
async def test_a_wrong_csrf_records_nothing(key, path, fields, pausable) -> None:
    service = ChangeService()
    resp = await _post(service, path, fields, csrf="wrong")
    assert resp.status == 403 and service.entries == []


@pytest.mark.parametrize(
    ("key", "path", "fields", "pausable"), [c for c in CASES if c[3]]
)
async def test_maintenance_records_nothing(key, path, fields, pausable) -> None:
    service = ChangeService()
    service.paused = "A backup import is running."
    await _post(service, path, fields)
    assert service.entries == []


async def test_the_change_values_are_recorded() -> None:
    service = ChangeService()
    await _post(service, "/booking-rules", {"slot_limit_max": "3"})
    entry = service.entries[0]
    assert (entry.summary, entry.kw) == (
        "did the thing", {"old": "before", "new": "after", "count": 3}
    )


async def test_values_left_none_are_not_passed() -> None:
    service = ChangeService()
    service.change = Change("cleared it")
    await _post(service, "/booking-rules", {"slot_limit_max": "3"})
    assert service.entries[0].kw == {}


async def test_invalid_input_in_the_route_records_nothing() -> None:
    service = ChangeService()
    await _post(service, "/admins/add", {})
    await _post(service, "/dj-applications/clear", {"id": "abc"})
    await _post(service, "/events/book", {"uid": "u", "slot": "x", "dj": "5"})
    await _post(service, "/djs/add", {"name": "Mara", "discord_id": "1", "discord_name": "m"})
    await _post(service, "/backup/import", {})
    assert service.entries == []


async def test_a_failing_recorder_does_not_break_the_route() -> None:
    service = ChangeService()

    async def boom(*args: Any, **kw: Any) -> None:
        raise RuntimeError("history down")

    service.record_history = boom  # type: ignore[method-assign]
    resp = await _post(service, "/booking-rules", {"slot_limit_max": "3"})
    assert resp.status == 303


async def test_a_service_without_a_recorder_still_works() -> None:
    resp = await _post(FakeService(), "/admins/add", {"id": ADMIN})
    assert resp.status == 200


# --- DJs: the shared DJ service's result becomes the entry ---


async def test_dj_entries_name_the_dj_and_never_the_logo() -> None:
    service = ChangeService()
    for path, fields in (
        ("/djs/add", {"name": "Mara", **_upload("logo", LOGO_BYTES, "logo.png")}),
        ("/djs/edit", {"id": "5", "name": "Mara", **_upload("logo", LOGO_BYTES, "l.png")}),
        ("/djs/delete", {"id": "5"}),
    ):
        await _post(service, path, fields)
    assert [(e.summary, e.kw) for e in service.entries] == [
        ("added DJ Mara", {}),
        ("changed name of DJ Mara", {"old": "Old", "new": "Mara"}),
        ("removed DJ Mara", {"count": 2}),
    ]
    assert service.djs.logos == [LOGO_BYTES, LOGO_BYTES]
    assert "SECRET" not in repr(service.entries)


async def test_dj_edit_of_several_fields_and_a_logo_has_no_values() -> None:
    service = ChangeService()
    service.dj_changes = (("name", "Old", "Mara"), ("logo", None, None))
    await _post(service, "/djs/edit", {"id": "5", "name": "Mara"})
    assert [(e.summary, e.kw) for e in service.entries] == [("changed name, logo of DJ Mara", {})]


async def test_dj_delete_without_bookings_has_no_count() -> None:
    service = ChangeService()

    async def delete_dj(**kw: Any) -> DjResult:
        return DjResult(True, "Deleted Mara.", dj_name="Mara")

    service.djs.delete_dj = delete_dj  # type: ignore[method-assign]
    await _post(service, "/djs/delete", {"id": "5"})
    assert [(e.summary, e.kw) for e in service.entries] == [("removed DJ Mara", {})]


# --- secrets ---


async def test_login_records_nothing_and_never_the_password() -> None:
    service = ChangeService()
    sessions = SessionManager(secret=b"k" * 32)
    async with make_client(service, sessions) as client:
        await client.post("/login", data={"password": PASSWORD}, allow_redirects=False)
        await client.post("/login", data={"password": "wrong"}, allow_redirects=False)
    assert service.entries == []


async def test_backup_entry_holds_no_file_content() -> None:
    service = ChangeService()
    service.change = Change("restored a backup", count=12)
    await _post(service, "/backup/import", _upload("backup", BACKUP_BYTES, "b.gz"))
    assert [(e.summary, e.kw) for e in service.entries] == [
        ("restored a backup", {"count": 12})
    ]
    assert service.received == [(len(BACKUP_BYTES),)]
    assert "SECRET" not in repr(service.entries)


# --- posters: the real poster page service ---


class PosterRecorder(poster_tests.PosterFake, Recorder):
    def __init__(self) -> None:
        poster_tests.PosterFake.__init__(self)
        Recorder.__init__(self)


async def _poster_post(service: Any, path: str, fields: dict[str, Any]):
    return await _post(service, path, fields)


async def test_poster_template_confirmation_page_records_nothing(store) -> None:
    service = PosterRecorder()
    edited = to_json(_moved_template())
    await _poster_post(service, "/poster/template/save", {"template": edited})
    await _poster_post(service, "/poster/template/reset", {})
    assert service.entries == []


async def test_poster_settings_record_old_and_new(store) -> None:
    service = PosterRecorder()
    switches = {"enabled": "on", "general": "on", "start": "on"}
    await _poster_post(service, "/poster/settings", switches)
    await _poster_post(service, "/poster/settings", switches)  # no change
    assert [(e.action, e.summary, e.kw) for e in service.entries] == [
        ("web:POST /poster/settings", "changed the poster switch", {"old": "off", "new": "on"})
    ]


async def test_poster_settings_refused_records_nothing(store) -> None:
    service = PosterRecorder()
    await _poster_post(service, "/poster/settings", {"channel": "abc"})
    service.paused = "Paused."
    await _poster_post(service, "/poster/settings", {"enabled": "on"})
    assert service.entries == []


async def test_poster_template_saved_with_a_new_layout(store) -> None:
    service = PosterRecorder()
    store.template = None
    edited = to_json(_moved_template())
    await _poster_post(service, "/poster/template/save", {"template": edited, "confirm": "1"})
    # The same layout again changes nothing
    await _poster_post(service, "/poster/template/save", {"template": edited, "confirm": "1"})
    await _poster_post(service, "/poster/template/reset", {"confirm": "1"})
    await _poster_post(service, "/poster/template/reset", {"confirm": "1"})
    assert [(e.action, e.summary) for e in service.entries] == [
        ("web:POST /poster/template/save", "changed the poster template"),
        ("web:POST /poster/template/reset", "reset the poster template to the default"),
    ]


def _moved_template():
    from dataclasses import replace

    template = default_template()
    first = template.elements[0]
    return replace(template, elements=(replace(first, x=first.x + 7), *template.elements[1:]))


async def test_poster_presets_save_update_delete(store) -> None:
    service = PosterRecorder()
    raw = to_json(default_template())
    await _poster_post(service, "/poster/presets/save", {"name": " Mine ", "template": raw})
    ref = "custom:1"
    await _poster_post(service, "/poster/presets/update", {"preset": ref, "template": raw})
    moved = to_json(_moved_template())
    await _poster_post(service, "/poster/presets/update", {"preset": ref, "template": moved})
    await _poster_post(service, "/poster/presets/delete", {"preset": ref})
    await _poster_post(service, "/poster/presets/delete", {"preset": ref})  # gone: refused
    await _poster_post(service, "/poster/presets/save", {"name": "", "template": raw})
    assert [(e.action, e.summary) for e in service.entries] == [
        ("web:POST /poster/presets/save", "saved poster preset Mine"),
        ("web:POST /poster/presets/update", "updated poster preset Mine"),
        ("web:POST /poster/presets/delete", "deleted poster preset Mine"),
    ]


def _png() -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 10, 10)).save(out, format="PNG")
    return out.getvalue()


async def test_poster_assets_record_the_name_never_the_file(store) -> None:
    service = PosterRecorder()
    png = _png()
    await _poster_post(
        service, "/poster/assets/add",
        {"kind": "image", "name": "Stage", **_upload("file", png, "stage.png")},
    )
    await _poster_post(
        service, "/poster/assets/add", {"kind": "club_logo", **_upload("file", png, "c.png")}
    )
    await _poster_post(service, "/poster/assets/add", {"kind": "image"})  # no file: refused
    await _poster_post(service, "/poster/assets/remove", {"id": "1"})
    await _poster_post(service, "/poster/assets/remove", {"id": "1"})  # gone: nothing
    assert [(e.action, e.summary, e.kw) for e in service.entries] == [
        ("web:POST /poster/assets/add", "added the poster image Stage", {}),
        ("web:POST /poster/assets/add", "added the poster club logo c.png", {}),
        ("web:POST /poster/assets/remove", "removed the poster image Stage", {}),
    ]
    assert png not in repr(service.entries).encode()


@pytest.fixture
def store(monkeypatch):
    return poster_tests.store.__wrapped__(monkeypatch)  # type: ignore[attr-defined]

