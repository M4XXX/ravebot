"""Admin history: the admin page services report what really changed.

Each write returns its ``Change`` on the result (the route records it); a save that
changes nothing, a refusal and a failure report none. The services run against the
in-memory stores of the page tests.
"""
from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from bot.policy import BookingRules
from bot.results import ActionResult, Change, field_change, settings_change
from bot.services.admin_rights import RIGHT_KEYS, rights_version
from bot.services.announcement_template import DEFAULT_TEMPLATES, DISCORD_EVENT, GENERAL
from bot.services.history import Reply
from bot.services.schedule_rules import Rule
from bot.services.schedule_settings import GridSettings
from bot.ui import texts
from bot.web import schedule_page
from tests.notion.factories import make_event
from tests.web import test_admin_rights_routes as rights_tests
from tests.web import test_announcements_routes as ann_tests
from tests.web import test_discord_events_page as de_tests
from tests.web import test_dj_applications_page as dja_tests
from tests.web import test_events_service as events_tests
from tests.web import test_schedule_page_service as schedule_tests
from tests.web import test_service as service_tests

# --- the helpers -----------------------------------------------------------------------


def test_settings_change_one_value() -> None:
    assert settings_change([("the channel", None, "#news"), ("the switch", True, True)]) == (
        Change("changed the channel", "none", "#news")
    )


def test_settings_change_several_values_are_named() -> None:
    change = settings_change(
        [("the channel", "#a", "#b"), ("the switch", False, True), ("the x", 1, 2)]
    )
    assert change == Change(
        "changed the channel, the switch and the x",
        "channel: #a; switch: off; x: 1",
        "channel: #b; switch: on; x: 2",
    )


def test_settings_change_without_a_difference_is_none() -> None:
    assert settings_change([("the switch", True, True)]) is None
    assert field_change([("genre", "a", "a")], "x") is None


def test_field_change_has_values_for_one_field_only() -> None:
    assert field_change([("genre", "a", "b")], "Rave") == Change("changed genre of Rave", "a", "b")
    assert field_change([("genre", "a", "b"), ("note", "", "n")], "Rave") == Change(
        "changed genre, note of Rave"
    )


def test_a_change_does_not_alter_result_equality() -> None:
    assert ActionResult(True, "Saved.", change=Change("x")) == ActionResult(True, "Saved.")


# --- admins and rights -------------------------------------------------------------------


async def test_add_and_remove_admin_name_the_person() -> None:
    bot = service_tests._bot(service_tests._guild(), user=service_tests._user())
    ctx = service_tests._ctx()
    svc = service_tests._svc(bot=bot, ctx=ctx)
    with service_tests._patch_add(), service_tests._patch_active():
        added = await svc.add_admin(str(service_tests.UID))
        again = await svc.add_admin(str(service_tests.UID))
    assert added.change == Change("added admin Glob")
    assert not again.ok and again.change is None
    with patch(
        "bot.services.admin_registry.remove_web_admin", AsyncMock(return_value=True)
    ), service_tests._patch_active():
        removed = await svc.remove_admin(str(service_tests.UID))
    assert removed.change == Change("removed admin Glob")
    assert (await svc.remove_admin("nope")).change is None


@pytest.fixture
def rights_store(monkeypatch):
    return rights_tests.store.__wrapped__(monkeypatch)  # type: ignore[attr-defined]


async def test_rights_changes_count_the_switches(rights_store) -> None:
    with patch(
        "bot.services.admin_management.bot_is_active", AsyncMock(return_value=True)
    ):
        env = await rights_tests._env(rights_store)
        svc = env.service
        added = str(rights_tests.ADDED)
        keys = sorted(RIGHT_KEYS)[2:]  # two switches off
        saved = await svc.save_admin_rights(added, keys, rights_version())
        same = await svc.save_admin_rights(added, keys, rights_version())
        stale = await svc.save_admin_rights(added, keys, "old")
        reset = await svc.use_default_rights(added)
        reset_again = await svc.use_default_rights(added)
        defaults = await svc.save_default_rights(sorted(RIGHT_KEYS)[1:], rights_version())
        defaults_same = await svc.save_default_rights(sorted(RIGHT_KEYS)[1:], rights_version())
    assert saved.change == Change("changed the rights of Luna", count=2)
    assert same.ok and same.change is None
    assert stale.change is None
    assert reset.change == Change("reset the rights of Luna to the default rights", count=2)
    assert reset_again.ok and reset_again.change is None
    assert defaults.change == Change("changed the default rights", count=1)
    assert defaults_same.ok and defaults_same.change is None


async def test_default_like_custom_set_counts_no_switch(rights_store) -> None:
    with patch(
        "bot.services.admin_management.bot_is_active", AsyncMock(return_value=True)
    ):
        env = await rights_tests._env(rights_store)
        result = await env.service.save_admin_rights(
            str(rights_tests.ADDED), list(RIGHT_KEYS), rights_version()
        )
    assert result.ok and result.change is None


# --- booking rules -----------------------------------------------------------------------


async def test_booking_rules_record_the_changed_values() -> None:
    svc = service_tests._svc()
    stored = {"rules": BookingRules()}

    async def current(db, bot):
        return stored["rules"]

    async def save(db, guild_id, rules):
        stored["rules"] = rules

    form = {"slot_limit_enabled": "on", "slot_limit_max": "3",
            "cancel_cutoff_enabled": "on", "cancel_cutoff_minutes": "60"}
    with patch("bot.web.service.current_rules", current), patch("bot.web.service.save_rules", save):
        changed = await svc.set_booking_rules(form)
        same = await svc.set_booking_rules(form)
        bad = await svc.set_booking_rules({**form, "slot_limit_max": "x"})
    assert changed.change == Change("changed the slots per DJ and event", "2", "3")
    assert same.ok and same.change is None
    assert not bad.ok and bad.change is None


# --- announcements -----------------------------------------------------------------------


@pytest.fixture
def ann_store(monkeypatch):
    return ann_tests.store.__wrapped__(monkeypatch)  # type: ignore[attr-defined]


async def test_announcement_settings(ann_store) -> None:
    svc = ann_tests.AnnService().real
    channel = str(ann_tests.CHANNEL_ID)
    first = await svc.save_announcement_settings({"channel": channel, GENERAL: "on"})
    same = await svc.save_announcement_settings({"channel": channel, GENERAL: "on"})
    publish = await svc.save_announcement_settings(
        {"channel": channel, GENERAL: "on", "publish": "on"}
    )
    bad = await svc.save_announcement_settings({"channel": "abc"})
    assert first.change == Change(
        "changed the announcement channel and the general announcement",
        "announcement channel: none; general announcement: off",
        "announcement channel: #announcements; general announcement: on",
    )
    assert same.ok and same.change is None
    assert publish.change == Change(
        "changed publishing announcements to following servers", "off", "on"
    )
    assert not bad.ok and bad.change is None


async def test_announcement_rules(ann_store) -> None:
    svc = ann_tests.AnnService().real
    added = await svc.add_rule({"days": "3", "time": "18:00"})
    edited = await svc.edit_rule(1, {"days": "2", "time": "18:00"})
    same = await svc.edit_rule(1, {"days": "2", "time": "18:00"})
    removed = await svc.remove_rule(1)
    gone = await svc.remove_rule(1)
    invalid = await svc.add_rule({"days": "x", "time": "18:00"})
    assert added.change == Change("added announcement rule #1: 3 days before at 18:00")
    assert edited.change == Change(
        "changed days before of announcement rule #1: 2 days before at 18:00", "3", "2"
    )
    assert same.ok and same.change is None
    assert removed.change == Change("removed announcement rule #1: 2 days before at 18:00")
    assert gone.change is None and invalid.change is None


async def test_announcement_templates(ann_store) -> None:
    svc = ann_tests.AnnService().real
    saved = await svc.save_template(GENERAL, "Hi {title}")
    same = await svc.save_template(GENERAL, "Hi {title}")
    bad = await svc.save_template(GENERAL, "Hi {titel}")
    reset = await svc.save_template(GENERAL, "  ")
    reset_again = await svc.save_template(GENERAL, "")
    assert saved.change == Change(
        "changed the general announcement template", DEFAULT_TEMPLATES[GENERAL], "Hi {title}"
    )
    assert same.ok and same.change is None
    assert not bad.ok and bad.change is None
    assert reset.change == Change(
        "reset the general announcement template to the default",
        "Hi {title}", DEFAULT_TEMPLATES[GENERAL],
    )
    assert reset_again.ok and reset_again.change is None


# --- Discord events ------------------------------------------------------------------------


@pytest.fixture
def de_store(monkeypatch):
    return de_tests.store.__wrapped__(monkeypatch)  # type: ignore[attr-defined]


async def test_discord_events_switch_and_template(de_store) -> None:
    svc = de_tests.DeService().real
    on = await svc.save_discord_events_enabled({"enabled": "on"})
    on_again = await svc.save_discord_events_enabled({"enabled": "on"})
    off = await svc.save_discord_events_enabled({})
    saved = await svc.save_discord_event_template("{title} tonight")
    same = await svc.save_discord_event_template("{title} tonight")
    reset = await svc.save_discord_event_template("")
    assert on.change == Change("switched Discord events on", "off", "on")
    assert on_again.ok and on_again.change is None
    assert off.change == Change("switched Discord events off", "on", "off")
    assert saved.change == Change(
        "changed the Discord event template", DEFAULT_TEMPLATES[DISCORD_EVENT], "{title} tonight"
    )
    assert same.ok and same.change is None
    assert reset.change == Change(
        "reset the Discord event template to the default",
        "{title} tonight", DEFAULT_TEMPLATES[DISCORD_EVENT],
    )


# --- DJ applications -----------------------------------------------------------------------


@pytest.fixture
def dja_store(monkeypatch):
    return dja_tests.store.__wrapped__(monkeypatch)  # type: ignore[attr-defined]


async def test_dj_application_settings(dja_store) -> None:
    dja_tests._ready(dja_store)
    svc = dja_tests.DjaService().real
    channel = str(dja_tests.CHANNEL_ID)
    on = await svc.save_dj_applications({"enabled": "on", "review": "on", "channel": channel})
    same = await svc.save_dj_applications({"enabled": "on", "review": "on", "channel": channel})
    review_off = await svc.save_dj_applications({"enabled": "on", "channel": channel})
    assert on.change == Change("changed the DJ application switch", "off", "on")
    assert same.ok and same.change is None
    assert review_off.change == Change("changed the DJ application review", "on", "off")


async def test_a_refused_switch_still_records_the_saved_channel(dja_store) -> None:
    dja_store.dj_role = None  # the switch cannot go on
    svc = dja_tests.DjaService().real
    result = await svc.save_dj_applications(
        {"enabled": "on", "review": "on", "channel": str(dja_tests.CHANNEL_ID)}
    )
    assert not result.ok
    assert result.change == Change("changed the DJ application channel", "none", "#dj-apply")


async def test_clear_decline_names_the_person(dja_store) -> None:
    fake = dja_tests.DjaService()
    fake.dj_service.clear_from_page = AsyncMock(
        return_value=Reply(texts.DJ_REVIEW_CLEARED_REPLY, "Mara")
    )
    cleared = await fake.real.clear_dj_decline(5)
    fake.dj_service.clear_from_page = AsyncMock(return_value=texts.DJ_REVIEW_NOT_DECLINED)
    refused = await fake.real.clear_dj_decline(5)
    assert cleared.change == Change("cleared the decline of Mara")
    assert refused.change is None


# --- data and sync ------------------------------------------------------------------------


async def test_data_operations_report_one_entry() -> None:
    svc = service_tests._svc()
    ctx = svc._ctx
    restored = ActionResult(True, "Restored.", change=Change("restored a backup", count=9))
    with patch("bot.web.service.import_database", AsyncMock(return_value=restored)):
        assert (await svc.import_backup(b"x")).change == Change("restored a backup", count=9)
    with patch("bot.web.service.import_database", AsyncMock(side_effect=RuntimeError("x"))):
        assert (await svc.import_backup(b"x")).change is None

    ctx.sync_cycle = SimpleNamespace(
        resync_all=AsyncMock(return_value=4),
        resolve_issue=AsyncMock(return_value=ActionResult(True, "Kept.")),
    )
    resynced = await svc.resync_all()
    assert resynced.change == Change("queued all records for Notion again", count=4)
    resolved = await svc.resolve_issue("7", "notion")
    assert resolved.change == Change("resolved sync conflict #7: kept the Notion value")
    ctx.sync_cycle.resolve_issue = AsyncMock(return_value=ActionResult(False, "Gone."))
    assert (await svc.resolve_issue("7", "notion")).change is None

    ctx.notion_problem = "gone"
    ctx.notion_recover = AsyncMock(return_value=None)
    assert (await svc.recreate_notion()).change == Change("created new Notion databases")
    ctx.notion_recover = AsyncMock(return_value="denied")
    assert (await svc.recreate_notion()).change is None


def _rebuild_patches(report):
    return (
        patch("bot.sync.rebuild.write_safety_export", AsyncMock(return_value="/x.json.gz")),
        patch("bot.sync.rebuild._import_and_restore_logos", AsyncMock(return_value=report)),
        patch("bot.sync.rebuild.ensure_mirror", AsyncMock()),
        patch("bot.sync.rebuild.maintenance.resync_dj_applications", AsyncMock()),
    )


async def test_rebuild_entry_counts_come_from_the_real_rebuild() -> None:
    """The real rebuild posts (and clears) its report; the entry still has the counts."""
    from bot.sync.notion_import import ImportResult
    from bot.sync.rebuild import RebuildReport

    svc = service_tests._svc()
    ctx = svc._ctx
    ctx.notion_client = object()
    ctx.log_service.log_notice = AsyncMock()
    imported = ImportResult(ok=True, events=3, slots=5, djs=2, problems=[])
    a, b, c, d = _rebuild_patches(RebuildReport(imported))
    with a, b, c, d:
        result = await svc.rebuild_from_notion()
    assert result.ok
    assert result.change == Change(
        "rebuilt the data from Notion: 3 events, 5 slots, 2 DJs", count=10
    )
    ctx.log_service.log_notice.assert_awaited_once()  # the summary is still posted
    assert ctx.rebuild_report is None


async def test_refused_rebuild_does_not_post_a_waiting_report() -> None:
    svc = service_tests._svc()
    ctx = svc._ctx  # no Notion client: refused
    waiting = object()
    ctx.rebuild_report = waiting
    result = await svc.rebuild_from_notion()
    assert not result.ok and result.change is None
    assert ctx.rebuild_report is waiting


async def test_retry_import_reports_success_only() -> None:
    svc = service_tests._svc()
    ctx = svc._ctx
    ctx.notion_client = object()
    ctx.sync_problem = "broken"

    async def fixed(c, **kwargs):
        c.sync_problem = None
        return False

    with (
        patch("bot.web.service.run_startup_rebuild_if_needed", AsyncMock(side_effect=fixed)),
        patch("bot.web.service.run_upgrade_import_if_needed", AsyncMock()),
        patch("bot.web.service.post_upgrade_result", AsyncMock()),
        patch("bot.web.service.run_startup_recovery", AsyncMock()),
        patch("bot.web.service.post_rebuild_result", AsyncMock()),
    ):
        done = await svc.retry_import()
    assert done.ok and done.change == Change("retried the import from Notion")
    assert (await svc.retry_import()).change is None  # nothing to retry


# --- schedule -----------------------------------------------------------------------------


class RuleStore:
    def __init__(self) -> None:
        self.defaults: dict[str, str] = {"genre": "House"}
        self.rules: dict[int, Rule] = {}

    async def get_default(self, db, guild_id, field):
        return self.defaults.get(field)

    async def get_rule(self, db, guild_id, rule_id):
        return self.rules.get(rule_id)


@pytest.fixture
def rule_store(monkeypatch) -> RuleStore:
    s = RuleStore()
    monkeypatch.setattr(schedule_page.db_rules, "get_default", s.get_default)
    monkeypatch.setattr(schedule_page.db_rules, "get_rule", s.get_rule)
    return s


DAY = datetime.date(2026, 12, 5)
LABEL = texts.schedule_date_label(texts.PROJECTED_EVENT_NAME, DAY)


async def test_schedule_defaults(rule_store) -> None:
    async def set_default(guild_id, field, value):
        if value:
            rule_store.defaults[field] = value
        else:
            rule_store.defaults.pop(field, None)

    page, _ = schedule_tests._page(set_default=AsyncMock(side_effect=set_default))
    changed = await page.set_defaults("", "Techno", "")
    same = await page.set_defaults("", "Techno", "")
    both = await page.set_defaults("", "House", "Club")
    assert changed.change == Change("changed the default genre", "House", "Techno")
    assert same.ok and same.change is None
    assert both.change == Change(
        "changed the default genre and the default location",
        "default genre: Techno; default location: none",
        "default genre: House; default location: Club",
    )


async def test_schedule_rules(rule_store) -> None:
    stored = Rule(3, "genre", "House", 2, DAY)
    edited = Rule(3, "genre", "Techno", 2, DAY)
    page, schedule = schedule_tests._page(
        add_rule=AsyncMock(return_value=stored),
        edit_rule=AsyncMock(return_value=edited),
        remove_rule=AsyncMock(return_value=True),
    )
    schedule.upcoming_dates.return_value = []
    added = await page.add_rule("genre", "House", "2", DAY.isoformat())
    rule_store.rules[3] = stored
    changed = await page.edit_rule(3, "genre", "Techno", "2", DAY.isoformat())
    rule_store.rules[3] = edited
    schedule.edit_rule.return_value = edited
    same = await page.edit_rule(3, "genre", "Techno", "2", DAY.isoformat())
    removed = await page.remove_rule(3)
    schedule.remove_rule.return_value = False
    rule_store.rules.pop(3)
    gone = await page.remove_rule(3)
    assert added.change == Change(f'added rule #3: Genre "House" every 2nd event from {LABEL}')
    assert changed.change == Change(
        f'changed value of rule #3: Genre "Techno" every 2nd event from {LABEL}',
        "House", "Techno",
    )
    assert same.ok and same.change is None
    assert removed.change == Change(
        f'removed rule #3: Genre "Techno" every 2nd event from {LABEL}'
    )
    assert gone.change is None


async def test_schedule_event_values() -> None:
    before = make_event(event_id="2026-12-05 Rave", page_id="u", genre="House")
    after = make_event(event_id="2026-12-05 Rave", page_id="u", genre="Techno")
    page, schedule = schedule_tests._page(set_event_values=AsyncMock(return_value=after))
    page.get_event = AsyncMock(return_value=before)  # type: ignore[method-assign]
    changed = await page.set_event("u", "Rave", "Techno", before.location or "", before.notes or "")
    schedule.set_event_values.return_value = before
    same = await page.set_event("u", "Rave", "House", before.location or "", before.notes or "")
    assert changed.change == Change("changed genre of 2026-12-05 Rave", "House", "Techno")
    assert same.ok and same.change is None


async def test_schedule_apply_counts_the_events() -> None:
    page, _ = schedule_tests._page(apply=AsyncMock(return_value=3))
    applied = await page.apply("all", [], ["u1:genre"])
    kept = await page.apply("keep", [], [])
    assert applied.change == Change("applied schedule changes to 3 events", count=3)
    assert kept.change is None


async def test_schedule_settings_change() -> None:
    page, _ = schedule_tests._page()
    old, new = schedule_tests.OLD, schedule_tests.NEW
    plan = schedule_tests._plan([(schedule_tests.RULE_A, schedule_tests.RULE_B)])
    p_plan, p_grid, p_apply = schedule_tests._stored(plan)
    with p_plan, p_grid, p_apply:
        result = await page.confirm_change(new, frozenset({9}), schedule_tests._digest(plan))
    assert result.ok
    assert result.change == Change(
        "changed the event interval and removed 1 rule", "7 days", "14 days", count=1
    )
    same = schedule_tests._plan(changed=False)
    p_plan, p_grid, p_apply = schedule_tests._stored(same, old=old)
    with p_plan, p_grid, p_apply:
        unchanged = await page.confirm_change(
            old, frozenset(), schedule_tests._digest(same, old, old)
        )
    assert unchanged.ok and unchanged.change is None
    stale = await _stale(page, plan, new)
    assert not stale.ok and stale.change is None


async def _stale(page, plan, new: GridSettings) -> ActionResult:
    p_plan, p_grid, p_apply = schedule_tests._stored(plan)
    with p_plan, p_grid, p_apply:
        return await page.confirm_change(new, frozenset({9}), "stale")


async def test_schedule_settings_several_values() -> None:
    page, _ = schedule_tests._page()
    old = GridSettings(True, 7, None, 6)
    new = GridSettings(False, 7, DAY, 8)
    plan = schedule_tests._plan(changed=True)
    p_plan, p_grid, p_apply = schedule_tests._stored(plan, old=old)
    with p_plan, p_grid, p_apply:
        result = await page.confirm_change(new, frozenset(), schedule_tests._digest(plan, old, new))
    assert result.change == Change(
        "changed the schedule switch, the first event date and the future events kept ready",
        "schedule switch: on; first event date: as soon as the interval allows; "
        "future events kept ready: 6",
        f"schedule switch: off; first event date: {DAY.isoformat()}; future events kept ready: 8",
    )


# --- events overview ----------------------------------------------------------------------


@pytest.fixture
def booking(monkeypatch):
    return events_tests.booking.__wrapped__(monkeypatch)  # type: ignore[attr-defined]


async def test_events_book_and_cancel(booking) -> None:
    svc = events_tests._svc(booking)
    booked = await svc.book("uid-1", 2, -3)
    cancelled = await svc.cancel("uid-1", 1, 7)
    booking.result = (False, "Full.")
    refused = await svc.book("uid-1", 3, 5)
    assert booked.change == Change("booked Guesty into slot 2 of 2026-12-05 Rave")
    assert cancelled.change == Change("cancelled Kix from slot 1 of 2026-12-05 Rave")
    assert refused.change is None


async def test_events_cancel_event_counts_the_bookings(booking) -> None:
    cancel = events_tests.FakeEventCancel()
    cancel.result = SimpleNamespace(
        ok=True, message="Cancelled.", event_id="2026-12-05 Rave", count=2
    )
    svc = events_tests._cancel_svc(booking, cancel)
    done = await svc.cancel_event("uid-1")
    cancel.result = SimpleNamespace(ok=True, message="Cancelled.", event_id="2026-12-05 Rave",
                                    count=0)
    empty = await svc.cancel_event("uid-1")
    cancel.result = SimpleNamespace(ok=False, message="No.")
    refused = await svc.cancel_event("uid-1")
    assert done.change == Change("cancelled event 2026-12-05 Rave", count=2)
    assert empty.change == Change("cancelled event 2026-12-05 Rave")
    assert refused.change is None



# --- plumbing and failure behaviour --------------------------------------------------------


async def test_the_service_records_through_the_bot_context() -> None:
    from bot.services.history import OWNER
    from bot.web.service import AdminPageService

    ctx = service_tests._ctx()
    ctx.history_service = SimpleNamespace(record=AsyncMock())
    svc = AdminPageService(ctx, service_tests._bot(), history=ctx.record_history)
    await svc.record_history(OWNER, "web:POST /booking-rules", "changed it", old="a", new="b")
    ctx.history_service.record.assert_awaited_once_with(
        OWNER, "web:POST /booking-rules", "changed it", old="a", new="b"
    )


async def test_the_service_recorder_never_raises_and_is_optional() -> None:
    from bot.services.history import OWNER
    from bot.web.service import AdminPageService

    ctx = service_tests._ctx()
    await AdminPageService(ctx, service_tests._bot()).record_history(OWNER, "x", "y")
    failing = AdminPageService(
        ctx, service_tests._bot(), history=AsyncMock(side_effect=RuntimeError("down"))
    )
    await failing.record_history(OWNER, "web:POST /booking-rules", "changed it")


async def test_an_unreadable_old_value_never_fails_the_save() -> None:
    svc = service_tests._svc()

    async def current(db, bot):
        raise RuntimeError("db down")

    form = {"slot_limit_max": "3", "cancel_cutoff_minutes": "60"}
    with (
        patch("bot.web.service.current_rules", current),
        patch("bot.web.service.save_rules", AsyncMock()),
    ):
        result = await svc.set_booking_rules(form)
    assert result.ok and result.change == Change("changed the booking rules")


async def test_an_unreadable_rule_still_records_the_edit(monkeypatch) -> None:
    async def broken(*args):
        raise RuntimeError("db down")

    monkeypatch.setattr(schedule_page.db_rules, "get_rule", broken)
    edited = Rule(3, "genre", "Techno", 2, DAY)
    page, schedule = schedule_tests._page(edit_rule=AsyncMock(return_value=edited))
    schedule.upcoming_dates.return_value = []
    result = await page.edit_rule(3, "genre", "Techno", "2", DAY.isoformat())
    assert result.ok
    assert result.change == Change(
        f'changed rule #3: Genre "Techno" every 2nd event from {LABEL}'
    )
