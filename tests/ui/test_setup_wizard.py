"""Tests for the setup wizard view (bot/ui/setup_wizard.py)."""
import asyncio
import dataclasses
import datetime
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.db.setup_drafts import SetupDraft
from bot.services import activation as _activation
from bot.services.schedule import ScheduleDate
from bot.services.schedule_rules import Rule
from bot.ui import setup_wizard as sw
from bot.ui import texts
from tests.fake_events import fake_events

REAL_IS_ACTIVE = _activation.is_active  # captured before the autouse conftest patch

GUILD = 10
ADMIN = 1
FULL = {"dj_channel": 100, "log_channel": 200, "dj_role_id": 300, "invites_role_id": 400}
SUMMARY = len(sw.STEPS) - 1
INVITES = sw.STEPS.index("invites")


class Store:
    """In-memory drafts and config standing in for the database."""

    def __init__(self) -> None:
        self.drafts: dict[int, SetupDraft] = {}
        self.config: dict[tuple[int, str], str] = {}
        self.writes: list[tuple[str, str | None]] = []
        self.legacy: set[int] = set()  # guilds whose draft was saved by the old wizard
        self.rules: list[Rule] = []  # stored schedule rules
        self.defaults: dict[str, str | None] = {}  # stored default genre/location
        self.saved_schedule: list[tuple[list[Rule], dict[str, str | None]]] = []
        self.save_schedule_error: Exception | None = None

    async def get_draft(self, db, guild_id):
        d = self.drafts.get(guild_id)
        if d is None:
            return None
        data = dict(d.data)
        if guild_id not in self.legacy:
            # every current draft carries both markers
            data.setdefault(sw.DRAFT_MARKER, True)
            data.setdefault(sw.STEPS_MARKER, True)
            data.setdefault(sw.STEPS_V4_MARKER, True)
            data.setdefault(sw.STEPS_V5_MARKER, True)
            data.setdefault(sw.STEPS_V6_MARKER, True)
            data.setdefault(sw.STEPS_V7_MARKER, True)
            data.setdefault(sw.STEPS_V8_MARKER, True)
            data.setdefault(sw.STEPS_V9_MARKER, True)
        return SetupDraft(d.guild_id, d.message_id, d.channel_id, d.step, data)

    async def save_draft(self, db, guild_id, message_id, channel_id, step, data):
        data = dict(data)
        if guild_id not in self.legacy:
            data.pop(sw.DRAFT_MARKER, None)  # keeps the tests' data comparisons readable
            data.pop(sw.STEPS_MARKER, None)
            data.pop(sw.STEPS_V4_MARKER, None)
            data.pop(sw.STEPS_V5_MARKER, None)
            data.pop(sw.STEPS_V6_MARKER, None)
            data.pop(sw.STEPS_V7_MARKER, None)
            data.pop(sw.STEPS_V8_MARKER, None)
            data.pop(sw.STEPS_V9_MARKER, None)
        self.drafts[guild_id] = SetupDraft(guild_id, message_id, channel_id, step, data)

    async def delete_draft(self, db, guild_id):
        self.drafts.pop(guild_id, None)

    async def get_value(self, db, guild_id, key):
        return self.config.get((guild_id, key))

    async def list_rules(self, db, guild_id):
        return list(self.rules)

    async def get_default(self, db, guild_id, field):
        return self.defaults.get(field)

    async def save_schedule(self, db, guild_id, rules, defaults):
        if self.save_schedule_error is not None:
            raise self.save_schedule_error
        self.saved_schedule.append((None if rules is None else list(rules), dict(defaults)))
        if rules is not None:
            self.rules = [
                r if r.id is not None else dataclasses.replace(r, id=100 + i)
                for i, r in enumerate(rules)
            ]
        self.defaults.update(defaults)
        return self.rules

    async def is_active(self, db, guild_id):
        flag = self.config.get((guild_id, "bot_active"))
        if flag is not None:
            return flag == "true"
        return (guild_id, "dj_channel") in self.config and (guild_id, "log_channel") in self.config

    async def set_value(self, db, guild_id, key, value):
        self.config[(guild_id, key)] = value
        self.writes.append((key, value))

    async def delete_value(self, db, guild_id, key):
        self.config.pop((guild_id, key), None)
        self.writes.append((key, None))


@pytest.fixture(autouse=True)
def _reset_zone():
    from bot import timezone

    before = timezone.get_timezone().key
    yield
    timezone.set_timezone(before)


@pytest.fixture
def store():
    s = Store()
    patches = [
        patch("bot.ui.setup_wizard.get_draft", s.get_draft),
        patch("bot.ui.setup_wizard.save_draft", s.save_draft),
        patch("bot.ui.setup_wizard.delete_draft", s.delete_draft),
        patch("bot.cogs.setup.save_draft", s.save_draft),
        patch("bot.ui.setup_wizard.db_config.get_value", s.get_value),
        patch("bot.ui.setup_wizard.db_config.set_value", s.set_value),
        patch("bot.ui.setup_wizard.db_config.delete_value", s.delete_value),
        patch("bot.services.activation.get_value", s.get_value),
        patch("bot.services.activation.set_value", s.set_value),
        patch("bot.services.activation.is_active", s.is_active),
        patch("bot.ui.setup_wizard.db_rules.list_rules", s.list_rules),
        patch("bot.ui.setup_wizard.db_rules.get_default", s.get_default),
        patch("bot.ui.setup_wizard.db_rules.save_schedule", s.save_schedule),
    ]
    for p in patches:
        p.start()
    sw._guild_locks.clear()
    yield s
    for p in patches:
        p.stop()


def make_ctx(events=None):
    ctx = MagicMock()
    ctx.config.admin_user_ids = frozenset({ADMIN})
    ctx.is_admin = lambda user_id: user_id == ADMIN
    ctx.can = lambda user_id, key: user_id == ADMIN
    ctx.db = MagicMock()
    ctx.db.fetchval = AsyncMock(return_value=1)
    ctx.maintenance = None
    ctx.mirror = None
    ctx.management_lineup_service = None
    fake_events.list_events = AsyncMock(return_value=events or [])
    ctx.lineup_service.refresh = AsyncMock(return_value=True)
    ctx.schedule_service.upcoming_dates = AsyncMock(side_effect=fake_dates)
    ctx.schedule_service.pending_changes = AsyncMock(return_value=[])
    return ctx


GRID_START = datetime.date(2030, 1, 7)


async def fake_dates(guild_id, count=10, *, interval_days=None, first_date=None):
    """The schedule grid: from the first date (default GRID_START) every interval days."""
    step = datetime.timedelta(days=interval_days or 7)
    start = first_date or GRID_START
    return [ScheduleDate(start + step * i, None) for i in range(count)]


def make_guild(
    perms=None,
    channel_ids=(100, 200),
    role_ids=(300, 400, 555),
    role_positions=None,
    manage_roles=True,
):
    role_positions = role_positions or {}
    perms = perms or {"send_messages": True, "embed_links": True}
    guild = MagicMock()
    guild.id = GUILD
    guild.me.guild_permissions = SimpleNamespace(
        manage_roles=manage_roles, manage_events=False, create_events=False
    )
    guild.me.top_role = SimpleNamespace(position=10)

    def get_role(rid):
        if rid not in role_ids:
            return None
        return SimpleNamespace(id=rid, name=f"role{rid}", position=role_positions.get(rid, 1))

    guild.get_role = get_role
    guild.create_role = AsyncMock(return_value=SimpleNamespace(id=555, name="Active Booking"))

    def get_channel(cid):
        if cid not in channel_ids:
            return None
        ch = MagicMock()
        ch.id = cid
        ch.name = f"chan{cid}"
        ch.permissions_for = MagicMock(return_value=SimpleNamespace(**perms))
        return ch

    guild.get_channel = get_channel
    return guild


def make_inter(guild, user=ADMIN, message_id=55, values=None):
    inter = MagicMock()
    inter.author.id = user
    inter.guild_id = GUILD
    inter.guild = guild
    inter.channel_id = 7
    inter.message.id = message_id
    inter.values = values or []
    state = {"done": False}

    async def _defer(*a, **k):
        state["done"] = True

    inter.response.defer = AsyncMock(side_effect=_defer)
    inter.response.send_message = AsyncMock()
    inter.response.is_done = MagicMock(side_effect=lambda: state["done"])
    inter.followup.send = AsyncMock()
    inter.edit_original_message = AsyncMock()
    return inter


STEP = {key: index for index, key in enumerate(sw.STEPS)}


def seed(store, step=0, data=None, message_id=55, legacy=False):
    if legacy:
        store.legacy.add(GUILD)
    store.drafts[GUILD] = SetupDraft(GUILD, message_id, 7, step, data or {})


def last_content(inter):
    return inter.edit_original_message.await_args.kwargs["content"]


def last_view(inter):
    return inter.edit_original_message.await_args.kwargs["view"]


def ids(view):
    return {c.custom_id for c in view.children}


def disabled_next(view):
    return next(c for c in view.children if c.custom_id == sw.ID_NEXT).disabled


# ---------- access ----------

CONTROLS = ["back", "next", "dj_channel", "log_channel", "activate", "save", "change"]


@pytest.mark.asyncio
async def test_every_control_refuses_non_admin(store):
    ctx = make_ctx()
    view = sw.SetupWizardView(ctx)
    registered = {c.custom_id for v in sw.registered_views(ctx) for c in v.children}
    assert registered == {
        sw.ID_BACK, sw.ID_NEXT, sw.ID_DJ_CHANNEL, sw.ID_LOG_CHANNEL, sw.ID_DJ_ROLE,
        sw.ID_INVITES_ROLE, sw.ID_CREATE_ROLE, sw.ID_VALUE, sw.ID_OTHER,
        sw.ID_SCHEDULE_TOGGLE, sw.ID_LEGACY_EVENTS, sw.ID_LEGACY_ZONE,
        sw.ID_INVITES_TOGGLE, sw.ID_INVITES_CHANGE, sw.ID_ACTIVATE, sw.ID_SAVE, sw.ID_CHANGE,
        sw.ID_RULE_ADD, sw.ID_RULE_REMOVE, sw.ID_RULE_START, sw.ID_RULE_CANCEL,
        sw.ID_MGMT_CHANNEL, sw.ID_MGMT_CLEAR, sw.ID_MGMT_ALL, sw.ID_MGMT_NEW,
        sw.ID_SLOT_LIMIT_TOGGLE, sw.ID_CUTOFF_TOGGLE, sw.ID_RULES_CHANGE,
        sw.ID_ANN_CHANNEL, sw.ID_ANN_CLEAR,
        sw.ID_POSTER_TOGGLE, sw.ID_POSTER_CHANNEL, sw.ID_POSTER_CLEAR,
        sw.ID_DEVENTS_TOGGLE,
        sw.ID_DJA_TOGGLE, sw.ID_DJA_CHANNEL, sw.ID_DJA_CLEAR, sw.ID_DJA_REVIEW_TOGGLE,
    }
    assert all(v.timeout is None for v in sw.registered_views(ctx))
    for _ in sorted(registered):
        inter = make_inter(make_guild(), user=999)
        assert await view.interaction_check(inter) is False
        inter.response.send_message.assert_awaited_once_with(
            "Only organizers can change the setup.", ephemeral=True
        )
    assert await view.interaction_check(make_inter(make_guild())) is True
    assert view.timeout is None
    from bot.ui.gates import GatedView

    assert not issubclass(sw.SetupWizardView, GatedView)


# ---------- steps ----------

@pytest.mark.asyncio
async def test_welcome_shows_checks_and_start(store):
    ctx = make_ctx()
    seed(store, 0)
    draft = store.drafts[GUILD]
    view = await sw.render_step(ctx, make_guild(), draft)
    assert "Discord connection" in view.content and "Database" in view.content
    assert "Events, slots and DJs found" in view.content
    assert view.next_label == "Start" and not view.next_disabled
    assert sw.ID_BACK not in view.visible


@pytest.mark.asyncio
async def test_welcome_failed_check_disables_start(store):
    ctx = make_ctx()
    fake_events.list_events = AsyncMock(side_effect=RuntimeError("x"))
    view = await sw.render_step(ctx, make_guild(), SetupDraft(GUILD, 55, 7, 0, {}))
    assert view.next_disabled
    assert "✗ Events" in view.content


@pytest.mark.asyncio
async def test_choose_channel_stores_only_in_draft(store):
    ctx = make_ctx()
    seed(store, 1)
    inter = make_inter(make_guild(), values=["100"])
    await sw.SetupWizardView(ctx)._choose_channel(inter, "dj_channel")
    assert store.drafts[GUILD].data["dj_channel"] == 100
    assert store.writes == []
    assert "I can send messages and embeds in #chan100" in last_content(inter)
    assert not disabled_next(last_view(inter))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("perms", "named"),
    [
        ({"send_messages": False, "embed_links": True}, "Send Messages"),
        ({"send_messages": True, "embed_links": False}, "Embed Links"),
    ],
)
async def test_permission_check_blocks_next_and_names_permission(store, perms, named):
    ctx = make_ctx()
    seed(store, 2, FULL)
    guild = make_guild(perms)
    inter = make_inter(guild, values=["200"])
    view = sw.SetupWizardView(ctx)
    await view._choose_channel(inter, "log_channel")
    assert named in last_content(inter)
    assert disabled_next(last_view(inter))
    # a forged Next press does not advance either
    nav = make_inter(guild)
    await view._navigate(nav, 1)
    assert store.drafts[GUILD].step == 2
    assert named in last_content(nav)


@pytest.mark.asyncio
async def test_navigation_back_next_and_summary(store):
    ctx = make_ctx()
    guild = make_guild()
    seed(store, 0)
    view = sw.SetupWizardView(ctx)
    inter = make_inter(guild)
    await view._navigate(inter, 1)
    assert store.drafts[GUILD].step == 1
    assert disabled_next(last_view(inter))  # no channel yet
    assert f"Step 2 of {sw.total_steps()}" in last_content(inter)
    store.drafts[GUILD].data.update(FULL)
    for expected in range(2, SUMMARY + 1):
        store.drafts[GUILD].step = expected - 1
        inter = make_inter(guild)
        await view._navigate(inter, 1)
        assert store.drafts[GUILD].step == expected
    assert ids(last_view(inter)) == {sw.ID_BACK, sw.ID_ACTIVATE}
    assert "<#100>" in last_content(inter) and "<#200>" in last_content(inter)
    inter = make_inter(guild)
    await view._navigate(inter, -1)
    assert store.drafts[GUILD].step == SUMMARY - 1
    assert store.writes == []


def test_total_steps_follows_step_list():
    assert sw.total_steps() == len(sw.STEPS) - 1 == 22
    assert sw.STEPS[-1] == "summary"
    assert sw.STEPS == [
        "welcome", "dj_channel", "log_channel", "roles", "slots", "start_time", "slot_length",
        "schedule", "interval", "first_date", "lookahead", "default_genre", "default_location",
        "rules", "timezone", "invites", "management_channel", "announcement_channel",
        "posters", "booking_rules", "discord_events", "dj_applications", "summary",
    ]


# ---------- activation ----------

def _event(date):
    return SimpleNamespace(date=date)


@pytest.mark.asyncio
async def test_activate_writes_keys_flag_and_runs_effects_once_on_double_press(store):
    ctx = make_ctx(events=[_event("e")])
    seed(store, SUMMARY, FULL)
    store.config[(GUILD, "slots_per_event")] = "4"
    i1, i2 = make_inter(make_guild()), make_inter(make_guild())
    async def slow(*a, **k):
        await asyncio.sleep(0)
        return 6

    ctx.lineup_service.refresh = AsyncMock(side_effect=slow)
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(side_effect=slow)) as rep:
        await i1.response.defer()
        await i2.response.defer()
        await asyncio.gather(sw.activate_from_draft(ctx, i1), sw.activate_from_draft(ctx, i2))
    assert rep.await_count == 1
    assert rep.await_args.args == (ctx, GUILD)
    assert ctx.lineup_service.refresh.await_count == 1
    c = {k: v for (g, k), v in store.config.items()}
    assert c["dj_channel"] == "100" and c["log_channel"] == "200"
    assert c["dj_role_id"] == "300" and c["invites_role_id"] == "400"
    assert c["bot_active"] == "true"
    assert c["slots_per_event"] == "6"  # the draft value wins over an older stored value
    assert c["timezone"] == "Europe/Berlin"
    assert c["outreach_enabled"] == "true" and c["outreach_days_before"] == "14"
    assert c["outreach_cooldown_hours"] == "12"
    assert c["default_start_time"] == "20:00" and c["slot_duration_minutes"] == "60"
    assert c["event_interval_days"] == "7" and c["event_lookahead_count"] == "6"
    assert GUILD not in store.drafts
    done = [i for i in (i1, i2) if i.edit_original_message.await_count]
    assert len(done) == 1
    assert "RaveBot is active" in last_content(done[0])
    refused = [i for i in (i1, i2) if not i.edit_original_message.await_count][0]
    refused.followup.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_activate_button_callback_defers_and_activates(store):
    ctx = make_ctx()
    seed(store, SUMMARY, FULL)
    inter = make_inter(make_guild())
    view = sw.SetupWizardView(ctx)
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(return_value=0)):
        await view.on_activate(inter)
    inter.response.defer.assert_awaited_once()
    assert store.config[(GUILD, "bot_active")] == "true"


@pytest.mark.asyncio
async def test_activate_with_missing_channel_writes_nothing(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {"dj_channel": 100})
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.activate_from_draft(ctx, inter)
    assert store.writes == []
    assert GUILD in store.drafts
    inter.followup.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_activate_failure_keeps_draft_for_retry(store):
    ctx = make_ctx()
    seed(store, SUMMARY, FULL)
    inter = make_inter(make_guild())
    await inter.response.defer()
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(side_effect=RuntimeError("x"))):
        await sw.activate_from_draft(ctx, inter)
    assert GUILD in store.drafts
    inter.followup.send.assert_awaited_once_with(texts.SETUP_ERROR, ephemeral=True)


@pytest.mark.asyncio
async def test_activate_on_foreign_message_is_refused(store):
    ctx = make_ctx()
    seed(store, SUMMARY, FULL, message_id=55)
    inter = make_inter(make_guild(), message_id=99)
    await sw.activate_from_draft(ctx, inter)
    assert store.writes == []


@pytest.mark.asyncio
async def test_restart_rebuilds_view_from_stored_draft(store):
    guild = make_guild()
    seed(store, 1, {})
    ctx1 = make_ctx()
    inter = make_inter(guild, values=["100"])
    await sw.SetupWizardView(ctx1)._choose_channel(inter, "dj_channel")
    # restart: a new view and ctx know nothing but the stored draft
    ctx2 = make_ctx()
    view2 = sw.SetupWizardView(ctx2)
    await view2._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == 2
    await view2._choose_channel(make_inter(guild, values=["200"]), "log_channel")
    await view2._navigate(make_inter(guild), 1)
    await view2._choose_role(make_inter(guild, values=["300"]), "dj_role_id")
    await view2._choose_role(make_inter(guild, values=["400"]), "invites_role_id")
    await view2._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == 4
    # restart again in the middle of the events step
    view3 = sw.SetupWizardView(make_ctx())
    await view3._navigate(make_inter(guild), 1)
    await view3._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == 6
    inter = make_inter(guild)
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(return_value=0)):
        await sw.activate_from_draft(ctx2, inter)
    assert store.config[(GUILD, "dj_channel")] == "100"
    assert store.config[(GUILD, "log_channel")] == "200"
    assert store.config[(GUILD, "dj_role_id")] == "300"


# ---------- change settings and save ----------

@pytest.mark.asyncio
async def test_change_settings_prefills_all_stored_values(store):
    ctx = make_ctx()
    store.config.update({
        (GUILD, "dj_channel"): "100", (GUILD, "log_channel"): "200",
        (GUILD, "dj_role_id"): "300", (GUILD, "invites_role_id"): "400",
        (GUILD, "slots_per_event"): "4", (GUILD, "default_start_time"): "18:30",
        (GUILD, "slot_duration_minutes"): "90", (GUILD, "event_interval_days"): "14",
        (GUILD, "event_lookahead_count"): "3", (GUILD, "timezone"): "Europe/London",
        (GUILD, "outreach_enabled"): "false", (GUILD, "outreach_days_before"): "10",
        (GUILD, "outreach_cooldown_hours"): "24", (GUILD, "bot_active"): "true",
    })
    inter = make_inter(make_guild())
    await sw.SetupWizardView(ctx).on_change(inter)
    draft = store.drafts[GUILD]
    assert draft.data == {
        "rerun": True, **FULL, "slots_per_event": 4, "default_start_time": "18:30",
        "slot_duration_minutes": 90, "event_interval_days": 14, "event_lookahead_count": 3,
        "timezone": "Europe/London", "outreach_enabled": False,
        "outreach_days_before": 10, "outreach_cooldown_hours": 24,
        "orig_timezone": "Europe/London", "orig_invites_role_id": 400,
        "event_schedule_enabled": True, "first_event_date": "",
        "default_genre": "", "default_location": "", "rules": [],
        "orig_event_interval_days": 14, "orig_first_event_date": "",
        "orig_management_channel": None,
        "poster_enabled": False, "orig_poster_enabled": False, "orig_poster_channel": None,
        "discord_events_enabled": False,
        "dj_apply_enabled": False, "dj_apply_review": True,
        "slot_limit_enabled": True, "slot_limit_max": 2,
        "cancel_cutoff_enabled": True, "cancel_cutoff_minutes": 60,
    }
    assert draft.message_id == 55 and draft.step == 0
    assert store.writes == []


@pytest.mark.asyncio
async def test_save_writes_all_keys_applies_zone_and_runs_no_effects(store):
    from bot import timezone

    ctx = make_ctx()
    guild = make_guild()
    seed(store, SUMMARY, {"rerun": True, **FULL, "timezone": "Europe/London", "slots_per_event": 3,
                    "outreach_enabled": False})
    inter = make_inter(guild)
    await inter.response.defer()
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock()) as rep:
        await sw.save_from_draft(ctx, inter)
    rep.assert_not_awaited()
    ctx.lineup_service.refresh.assert_not_awaited()
    c = {k: v for (g, k), v in store.config.items()}
    assert set(c) == {
        "dj_channel", "log_channel", "dj_role_id", "invites_role_id", "slots_per_event",
        "default_start_time", "slot_duration_minutes", "event_interval_days",
        "event_lookahead_count", "timezone", "outreach_enabled", "outreach_days_before",
        "outreach_cooldown_hours", "event_schedule_enabled", "first_event_date",
        "poster_enabled", "discord_events_enabled", "dj_apply_enabled", "dj_apply_review",
        "slot_limit_enabled", "slot_limit_max", "cancel_cutoff_enabled",
        "cancel_cutoff_minutes",
    }
    assert c["slots_per_event"] == "3" and c["outreach_enabled"] == "false"
    assert timezone.get_timezone().key == "Europe/London"
    assert "bot_active" not in c
    assert GUILD not in store.drafts
    assert last_content(inter).startswith("Settings saved.")


@pytest.mark.asyncio
async def test_activate_applies_zone_and_writes_roles(store):
    from bot import timezone

    ctx = make_ctx()
    seed(store, SUMMARY, {**FULL, "timezone": "Europe/London"})
    inter = make_inter(make_guild())
    await inter.response.defer()
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(return_value=0)):
        await sw.activate_from_draft(ctx, inter)
    assert store.config[(GUILD, "timezone")] == "Europe/London"
    assert timezone.get_timezone().key == "Europe/London"
    assert store.config[(GUILD, "dj_role_id")] == "300"


@pytest.mark.asyncio
async def test_activate_requires_roles(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {"dj_channel": 100, "log_channel": 200})
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.activate_from_draft(ctx, inter)
    assert store.writes == []


# ---------- roles ----------

@pytest.mark.asyncio
async def test_role_selects_store_in_draft_only_and_check_blocks_next(store):
    ctx = make_ctx()
    seed(store, 3, {})
    view = sw.SetupWizardView(ctx)
    guild = make_guild()
    inter = make_inter(guild, values=["300"])
    await view._choose_role(inter, "dj_role_id")
    assert disabled_next(last_view(inter))  # the invites role is still missing
    inter = make_inter(guild, values=["400"])
    await view._choose_role(inter, "invites_role_id")
    assert not disabled_next(last_view(inter))
    assert "I can manage these roles" in last_content(inter)
    assert store.drafts[GUILD].data == {"dj_role_id": 300, "invites_role_id": 400}
    assert store.writes == []
    assert f"Step 4 of {sw.total_steps()}" in last_content(inter)


@pytest.mark.asyncio
async def test_role_above_bot_blocks_next_and_names_role(store):
    ctx = make_ctx()
    seed(store, 3, {"dj_role_id": 300, "invites_role_id": 400})
    guild = make_guild(role_positions={400: 10})
    view = await sw.render_step(ctx, guild, store.drafts[GUILD])
    assert view.next_disabled and "role400" in view.content


@pytest.mark.asyncio
async def test_roles_without_manage_roles_block_next(store):
    ctx = make_ctx()
    seed(store, 3, {"dj_role_id": 300, "invites_role_id": 400})
    view = await sw.render_step(ctx, make_guild(manage_roles=False), store.drafts[GUILD])
    assert view.next_disabled and "Manage Roles" in view.content


@pytest.mark.asyncio
async def test_create_role_creates_and_selects_it(store):
    ctx = make_ctx()
    seed(store, 3, {"dj_role_id": 300})
    guild = make_guild()
    inter = make_inter(guild)
    await sw.SetupWizardView(ctx).on_create_role(inter)
    guild.create_role.assert_awaited_once()
    assert guild.create_role.await_args.kwargs["name"] == "Active Booking"
    assert store.drafts[GUILD].data["invites_role_id"] == 555
    assert not disabled_next(last_view(inter))
    assert store.writes == []


@pytest.mark.asyncio
async def test_create_role_without_permission_reports_privately_and_stays(store):
    ctx = make_ctx()
    seed(store, 3, {"dj_role_id": 300})
    guild = make_guild(manage_roles=False)
    inter = make_inter(guild)
    await sw.SetupWizardView(ctx).on_create_role(inter)
    guild.create_role.assert_not_awaited()
    inter.followup.send.assert_awaited_once_with(
        texts.SETUP_CREATE_NEEDS_PERMISSION, ephemeral=True
    )
    assert "invites_role_id" not in store.drafts[GUILD].data
    assert store.drafts[GUILD].step == 3
    assert "Manage Roles" in texts.SETUP_CREATE_NEEDS_PERMISSION


@pytest.mark.asyncio
async def test_selects_show_stored_choice_as_default(store):
    ctx = make_ctx()
    seed(store, 3, {"dj_role_id": 300, "invites_role_id": 400})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    view = sw.SetupWizardView(ctx, step)
    selects = [c for c in view.children if getattr(c, "default_values", None)]
    assert sorted(d.id for c in selects for d in c.default_values) == [300, 400]


# ---------- events, zone, invites popups ----------

async def _open_modal(store, ctx, step, handler_name, data=None):
    seed(store, step, data or {})
    inter = make_inter(make_guild())
    inter.response.send_modal = AsyncMock()
    await getattr(sw.SetupWizardView(ctx), handler_name)(inter)
    return inter.response.send_modal.await_args.args[0]


def _modal_inter(fields):
    inter = make_inter(make_guild())
    inter.text_values = fields
    return inter


VALUE_STEPS = [
    ("slots", "slots_per_event", "7", 7),
    ("start_time", "default_start_time", "22:00", "22:00"),
    ("slot_length", "slot_duration_minutes", "90", 90),
    ("interval", "event_interval_days", "21", 21),
    ("first_date", "event_first_date_placeholder", "", ""),
    ("lookahead", "event_lookahead_count", "8", 8),
    ("timezone", "timezone", "Europe/London", "Europe/London"),
]
VALUE_STEPS[4] = ("first_date", "first_event_date", "2099-01-01", "2099-01-01")


def _select(view):
    return next(c for c in view.children if c.custom_id == sw.ID_VALUE)


@pytest.mark.asyncio
async def test_slots_step_renders_dropdown_with_current_selected(store):
    ctx = make_ctx()
    seed(store, STEP["slots"], {"slots_per_event": 4})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert step.visible == [sw.ID_VALUE, sw.ID_OTHER, sw.ID_BACK, sw.ID_NEXT]
    assert f"Step {STEP['slots'] + 1} of {sw.total_steps()}" in step.content
    assert "Slots per event" in step.content and "4" in step.content
    select = _select(sw.SetupWizardView(ctx, step))
    chosen = [o.value for o in select.options if o.default]
    assert chosen == ["4"] and len(select.options) <= 25


@pytest.mark.asyncio
@pytest.mark.parametrize(("step_key", "key", "raw", "expected"), VALUE_STEPS)
async def test_value_select_stores_in_draft_only_and_rerenders(
    store, step_key, key, raw, expected
):
    ctx = make_ctx()
    seed(store, STEP[step_key], {})
    inter = make_inter(make_guild(), values=[raw])
    await sw.SetupWizardView(ctx).on_value_select(inter)
    assert store.drafts[GUILD].data[key] == expected
    assert store.drafts[GUILD].step == STEP[step_key]
    assert store.writes == []
    assert ids(last_view(inter)) == {sw.ID_VALUE, sw.ID_OTHER, sw.ID_BACK, sw.ID_NEXT}


@pytest.mark.asyncio
async def test_value_select_with_no_values_is_a_no_op(store):
    ctx = make_ctx()
    seed(store, STEP["slots"], {})
    inter = make_inter(make_guild(), values=[])
    await sw.SetupWizardView(ctx).on_value_select(inter)
    inter.edit_original_message.assert_not_awaited()
    assert store.drafts[GUILD].data == {}


@pytest.mark.asyncio
async def test_stored_out_of_range_value_stays_selected_and_survives_next(store):
    ctx = make_ctx()
    seed(store, STEP["interval"], {"event_interval_days": 10})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    select = _select(sw.SetupWizardView(ctx, step))
    assert [o.value for o in select.options if o.default] == ["10"]
    await sw.SetupWizardView(ctx)._navigate(make_inter(make_guild()), 1)
    assert store.drafts[GUILD].data.get("event_interval_days", 10) == 10
    assert store.drafts[GUILD].step == STEP["interval"] + 1


@pytest.mark.asyncio
async def test_other_opens_one_field_popup_with_current_value(store):
    ctx = make_ctx()
    modal = await _open_modal(store, ctx, STEP["interval"], "on_other", {"event_interval_days": 10})
    assert len(modal.components) == 1
    field = modal.components[0].children[0] if hasattr(modal.components[0], "children") \
        else modal.components[0]
    assert field.value == "10"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step_key", "bad", "name"),
    [
        ("slots", "0", "Slots per event"),
        ("slots", "101", "Slots per event"),
        ("start_time", "24:00", "Start time"),
        ("start_time", "noon", "Start time"),
        ("slot_length", "1441", "Slot length"),
        ("interval", "366", "One event every"),
        ("first_date", "2020-01-01", "First event date"),
        ("first_date", "14.11.2026", "First event date"),
        ("lookahead", "53", "Future events kept ready"),
        ("timezone", "Mars/Base", "Time zone"),
    ],
)
async def test_other_popup_rejects_invalid_naming_field(store, step_key, bad, name):
    ctx = make_ctx()
    modal = await _open_modal(store, ctx, STEP[step_key], "on_other")
    inter = _modal_inter({"v": bad})
    await modal.callback(inter)
    text = inter.response.send_message.await_args.args[0]
    assert name in text
    assert inter.response.send_message.await_args.kwargs["ephemeral"] is True
    assert store.drafts[GUILD].data == {}


@pytest.mark.asyncio
async def test_other_popup_trims_and_normalizes(store):
    ctx = make_ctx()
    modal = await _open_modal(store, ctx, STEP["start_time"], "on_other")
    inter = _modal_inter({"v": " 9:30 "})
    await modal.callback(inter)
    assert store.drafts[GUILD].data["default_start_time"] == "09:30"
    assert store.writes == []
    assert "09:30" in last_content(inter)


@pytest.mark.asyncio
async def test_timezone_choice_is_applied_only_on_activate_or_save(store):
    from bot import timezone

    ctx = make_ctx()
    modal = await _open_modal(store, ctx, STEP["timezone"], "on_other")
    await modal.callback(_modal_inter({"v": "Europe/London"}))
    assert store.drafts[GUILD].data["timezone"] == "Europe/London"
    assert timezone.get_timezone().key != "Europe/London"


@pytest.mark.asyncio
async def test_value_controls_refuse_non_admin(store):
    ctx = make_ctx()
    view = sw.SetupWizardView(ctx)
    for _ in (sw.ID_VALUE, sw.ID_OTHER):
        inter = make_inter(make_guild(), user=999)
        assert await view.interaction_check(inter) is False


@pytest.mark.asyncio
async def test_old_step_index_beyond_range_is_clamped(store):
    ctx = make_ctx()
    seed(store, 99, {"rerun": True, **FULL})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert step.visible == [sw.ID_BACK, sw.ID_SAVE]

@pytest.mark.asyncio
async def test_invites_toggle_and_popup(store):
    ctx = make_ctx()
    seed(store, INVITES, {})
    inter = make_inter(make_guild())
    await sw.SetupWizardView(ctx).on_toggle(inter)
    assert store.drafts[GUILD].data["outreach_enabled"] is False
    assert "Automatic invites: off" in last_content(inter)
    assert f"Step {INVITES + 1} of {sw.total_steps()}" in last_content(inter)
    toggle = next(c for c in last_view(inter).children if c.custom_id == sw.ID_INVITES_TOGGLE)
    assert toggle.label == "Turn on"
    modal = await _open_modal(store, ctx, INVITES, "on_invites_change")
    for fields, name in (({"days": "0", "hours": "5"}, "Days before"),
                         ({"days": "5", "hours": "x"}, "Hours between")):
        bad = _modal_inter(fields)
        await modal.callback(bad)
        assert name in bad.response.send_message.await_args.args[0]
    good = _modal_inter({"days": "3", "hours": "8"})
    await modal.callback(good)
    d = store.drafts[GUILD].data
    assert (d["outreach_days_before"], d["outreach_cooldown_hours"]) == (3, 8)
    assert store.writes == []


@pytest.mark.asyncio
async def test_modal_refuses_non_admin(store):
    ctx = make_ctx()
    modal = await _open_modal(store, ctx, STEP["timezone"], "on_other")
    inter = _modal_inter({"v": "Europe/London"})
    inter.author.id = 999
    await modal.callback(inter)
    inter.response.send_message.assert_awaited_once_with(
        texts.SETUP_ONLY_ORGANIZERS, ephemeral=True
    )
    assert store.drafts[GUILD].data == {}


async def _added_admin_ctx(added: int):
    from bot.services.admin_registry import AdminRegistry
    from tests.conftest import allow_all

    ctx = make_ctx()
    ctx.is_admin = lambda user_id: ctx.admins.is_admin(user_id)
    ctx.can = lambda user_id, key: ctx.admins.can(user_id, key)
    ctx.admins = AdminRegistry(frozenset({ADMIN}), ctx.db)
    allow_all(ctx.admins)
    with patch("bot.services.admin_registry.add_web_admin", AsyncMock(return_value=True)):
        await ctx.admins.add(added)
    return ctx


@pytest.mark.asyncio
async def test_interaction_check_accepts_an_added_admin(store):
    ctx = await _added_admin_ctx(777)
    view = sw.SetupWizardView(ctx)
    assert await view.interaction_check(make_inter(make_guild(), user=777)) is True
    stranger = make_inter(make_guild(), user=999)
    assert await view.interaction_check(stranger) is False


@pytest.mark.asyncio
async def test_modal_accepts_an_added_admin(store):
    ctx = await _added_admin_ctx(777)
    modal = await _open_modal(store, ctx, STEP["timezone"], "on_other")
    inter = _modal_inter({"v": "Europe/London"})
    inter.author.id = 777
    await modal.callback(inter)
    assert store.drafts[GUILD].data != {}


# ---------- summary ----------

@pytest.mark.asyncio
async def test_summary_shows_values_and_warns_on_changed_zone_and_role(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {"rerun": True, **FULL, "timezone": "Europe/London",
                    "orig_timezone": "Europe/Berlin", "orig_invites_role_id": 999})
    view = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert "the real times of existing events change" in view.content
    assert "members are not moved to the new role" in view.content
    abbr = sw.zone_abbr("Europe/London")
    assert f"Events: 6 slots, 20:00 {abbr}, 60 min" in view.content
    assert "Scheduled events: every 7 days, 6 ahead" in view.content
    assert "DJ role: @role300" in view.content
    assert "Automatic invites: on, 14 days before, 12 h wait" in view.content
    assert f"Step {sw.total_steps()} of {sw.total_steps()}" in view.content
    assert ids(sw.SetupWizardView(ctx, view)) == {sw.ID_BACK, sw.ID_SAVE}


@pytest.mark.asyncio
async def test_summary_has_no_warnings_when_unchanged(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {"rerun": True, **FULL, "orig_timezone": "Europe/Berlin",
                    "orig_invites_role_id": 400})
    view = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert "Warning" not in view.content


@pytest.mark.asyncio
async def test_activate_refuses_rerun_draft(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {"rerun": True, **FULL})
    await sw.activate_from_draft(ctx, make_inter(make_guild()))
    assert store.writes == []


# ---------- texts ----------

def test_wizard_texts_have_no_utc_or_em_dash():
    strings = [v for k, v in vars(texts).items() if k.startswith("SETUP_") and isinstance(v, str)]
    strings += [
        texts.setup_welcome(3, [(True, "a"), (False, "b")]),
        texts.setup_channel_step(2, 3, "DJ channel", texts.SETUP_DJ_CHANNEL_QUESTION, "<#1>", None),
        texts.setup_channel_ok("x"),
        texts.setup_channel_missing("x", ["Send Messages"]),
        texts.setup_summary(["a"], False),
        texts.setup_roles_step(4, 6, "@a", None, texts.SETUP_ROLES_OK),
        texts.setup_value_step(5, 13, "Slots per event", "How many?", "6", "note"),
        texts.setup_invites_step(6, 6, sw.values({})),
        texts.SETUP_ZONE_CHANGED_WARNING,
        texts.SETUP_INVITES_ROLE_WARNING,
        texts.setup_active_message(3, True, "<#1>"),
    ]
    for s in strings:
        assert "—" not in s
        assert not re.search(r"\bUTC\b", s)


# ---------- fix round 1 ----------

@pytest.mark.asyncio
async def test_empty_select_values_is_a_no_op(store):
    ctx = make_ctx()
    seed(store, 1)
    inter = make_inter(make_guild(), values=[])
    await sw.SetupWizardView(ctx)._choose_channel(inter, "dj_channel")
    assert store.drafts[GUILD].data == {}
    inter.edit_original_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_save_refuses_first_run_draft(store):
    ctx = make_ctx()
    seed(store, SUMMARY, FULL)
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    assert store.writes == [] and GUILD in store.drafts
    inter.followup.send.assert_awaited_once_with(texts.SETUP_NOT_A_RERUN, ephemeral=True)


def test_active_text_only_claims_what_happened():
    both = texts.setup_active_message(6, True, "<#1>")
    assert "I created your first 6 events" in both
    assert "posted the Lineup Update in <#1>" in both
    none = texts.setup_active_message(0, False, "<#1>")
    assert "created" not in none and "Lineup Update" not in none
    only_events = texts.setup_active_message(3, False, "<#1>")
    assert "Lineup Update" not in only_events and "first 3 events" in only_events


@pytest.mark.asyncio
async def test_activate_text_reflects_refresh_result(store):
    ctx = make_ctx()
    ctx.lineup_service.refresh = AsyncMock(return_value=False)
    seed(store, SUMMARY, FULL)
    inter = make_inter(make_guild())
    await inter.response.defer()
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(return_value=2)):
        await sw.activate_from_draft(ctx, inter)
    assert "Lineup Update" not in last_content(inter)
    assert "first 2 events" in last_content(inter)


@pytest.mark.asyncio
async def test_rerun_welcome_does_not_claim_idle(store):
    ctx = make_ctx()
    view = await sw.render_step(ctx, make_guild(), SetupDraft(GUILD, 55, 7, 0, {"rerun": True}))
    assert "stay idle" not in view.content and "Save" in view.content
    first = await sw.render_step(ctx, make_guild(), SetupDraft(GUILD, 55, 7, 0, {}))
    assert "stay idle" in first.content


@pytest.mark.asyncio
async def test_replaced_draft_says_outdated(store):
    ctx = make_ctx()
    seed(store, 1, {}, message_id=99)  # newer wizard message
    view = sw.SetupWizardView(ctx)
    inter = make_inter(make_guild(), message_id=55)
    await view._navigate(inter, 1)
    inter.followup.send.assert_awaited_once_with(texts.SETUP_OUTDATED, ephemeral=True)
    inter = make_inter(make_guild(), message_id=55)
    await inter.response.defer()
    await sw.activate_from_draft(ctx, inter)
    inter.followup.send.assert_awaited_once_with(texts.SETUP_OUTDATED, ephemeral=True)


# ---------- fix round 1 (5b review) ----------

@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "fields"),
    [
        ("on_other", {"v": "5"}),
        ("on_invites_change", {"days": "3", "hours": "8"}),
    ],
)
async def test_popup_submit_defers_without_message_and_edits_wizard(store, handler, fields):
    ctx = make_ctx()
    step = STEP["slots"] if handler == "on_other" else INVITES
    modal = await _open_modal(store, ctx, step, handler)
    inter = _modal_inter(fields)
    await modal.callback(inter)
    inter.response.defer.assert_awaited_once_with(with_message=False)
    inter.edit_original_message.assert_awaited_once()
    inter.response.send_message.assert_not_awaited()
    inter.followup.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_legacy_server_zone_change_warns_without_stored_zone(store):
    store.config[(GUILD, "bot_active")] = "true"
    store.config[(GUILD, "dj_channel")] = "100"
    store.config[(GUILD, "log_channel")] = "200"
    ctx = make_ctx()
    guild = make_guild()
    data = await sw.prefilled_data(ctx.db, GUILD, guild)
    assert data["orig_timezone"] == "Europe/Berlin"
    seed(store, SUMMARY, {**data, **FULL, "timezone": "Europe/London"})
    view = await sw.render_step(ctx, guild, store.drafts[GUILD])
    assert "the real times of existing events change" in view.content


@pytest.mark.asyncio
async def test_legacy_server_role_change_and_no_change(store):
    ctx = make_ctx()
    guild = make_guild()
    legacy = SimpleNamespace(id=400, name="Active Booking", position=1)
    guild.roles = [legacy]
    with patch("bot.services.roles.get_value", AsyncMock(return_value=None)):
        data = await sw.prefilled_data(ctx.db, GUILD, guild)
    assert data["orig_invites_role_id"] == 400 and data["invites_role_id"] == 400
    seed(store, SUMMARY, {**data, "dj_channel": 100, "log_channel": 200, "dj_role_id": 300})
    same = await sw.render_step(ctx, guild, store.drafts[GUILD])
    assert "Warning" not in same.content
    store.drafts[GUILD].data["invites_role_id"] = 555
    changed = await sw.render_step(ctx, guild, store.drafts[GUILD])
    assert "members are not moved to the new role" in changed.content


@pytest.mark.asyncio
async def test_save_failure_keeps_draft_and_reports(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {"rerun": True, **FULL})
    inter = make_inter(make_guild())
    await inter.response.defer()
    with patch("bot.ui.setup_wizard._write_all", AsyncMock(side_effect=RuntimeError("db"))):
        await sw.save_from_draft(ctx, inter)
    assert GUILD in store.drafts
    inter.followup.send.assert_awaited_once_with(texts.SETUP_ERROR, ephemeral=True)
    inter.edit_original_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_role_reuses_existing_role_without_creating(store):
    ctx = make_ctx()
    seed(store, 3, {"dj_role_id": 300})
    guild = make_guild()
    guild.roles = [SimpleNamespace(id=400, name="Active Booking", position=1)]
    inter = make_inter(guild)
    await sw.SetupWizardView(ctx).on_create_role(inter)
    guild.create_role.assert_not_awaited()
    assert store.drafts[GUILD].data["invites_role_id"] == 400


@pytest.mark.asyncio
async def test_roles_check_rejects_everyone_managed_and_same(store):
    ctx = make_ctx()
    guild = make_guild(role_ids=(300, 400, 555, GUILD))
    base = {"dj_role_id": 300, "invites_role_id": 400}
    for data, needle in (
        ({"dj_role_id": 300, "invites_role_id": 300}, "two different roles"),
        ({"dj_role_id": GUILD, "invites_role_id": 400}, "@everyone"),
    ):
        seed(store, 3, data)
        view = await sw.render_step(ctx, guild, store.drafts[GUILD])
        assert view.next_disabled and needle in view.content
    managed = make_guild()
    original = managed.get_role
    managed.get_role = lambda rid: (
        SimpleNamespace(**{**vars(original(rid)), "managed": rid == 400}) if original(rid) else None
    )
    seed(store, 3, base)
    view = await sw.render_step(ctx, managed, store.drafts[GUILD])
    assert view.next_disabled and "integration" in view.content


@pytest.mark.asyncio
async def test_first_run_prefills_stored_values_but_is_not_a_rerun(store):
    from bot.cogs.setup import SetupCog

    store.config[(GUILD, "slots_per_event")] = "4"
    store.config[(GUILD, "outreach_days_before")] = "9"
    ctx = make_ctx()
    cog = SetupCog(ctx)
    inter = make_inter(make_guild())
    inter.edit_original_message = AsyncMock(return_value=SimpleNamespace(id=777))
    await cog.setup.callback(cog, inter)
    d = store.drafts[GUILD].data
    assert d["rerun"] is False
    assert d["slots_per_event"] == 4 and d["outreach_days_before"] == 9


@pytest.mark.asyncio
async def test_prefill_caps_slots_and_uses_parse_hhmm(store):
    ctx = make_ctx()
    store.config[(GUILD, "slots_per_event")] = "500"
    store.config[(GUILD, "default_start_time")] = "7:05"
    data = await sw.prefilled_data(ctx.db, GUILD)
    assert data["slots_per_event"] == 6 and data["default_start_time"] == "07:05"
    store.config[(GUILD, "default_start_time")] = "99:99"
    assert (await sw.prefilled_data(ctx.db, GUILD))["default_start_time"] == "20:00"


def test_parse_hhmm():
    assert sw.parse_hhmm("9:30") == "09:30" and sw.parse_hhmm("23:59") == "23:59"
    assert sw.parse_hhmm("24:00") is None and sw.parse_hhmm("x") is None


# ---------- final fix wave ----------

@pytest.mark.asyncio
async def test_failed_activation_after_channels_leaves_guild_idle(store):
    ctx = make_ctx()
    seed(store, SUMMARY, FULL)
    inter = make_inter(make_guild())
    await inter.response.defer()
    real_set = store.set_value

    async def failing_set(db, guild_id, key, value):
        if key == "dj_role_id":
            raise RuntimeError("db down")
        await real_set(db, guild_id, key, value)

    with patch("bot.ui.setup_wizard.db_config.set_value", failing_set), patch(
        "bot.services.activation.get_value", store.get_value
    ):
        await sw.activate_from_draft(ctx, inter)
        assert store.config[(GUILD, "dj_channel")] == "100"  # channels were written
        assert store.config[(GUILD, "bot_active")] == "false"
        assert await REAL_IS_ACTIVE(ctx.db, GUILD) is False
    assert GUILD in store.drafts


@pytest.mark.asyncio
async def test_activation_writes_false_flag_before_any_other_key(store):
    ctx = make_ctx()
    seed(store, SUMMARY, FULL)
    inter = make_inter(make_guild())
    await inter.response.defer()
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(return_value=0)):
        await sw.activate_from_draft(ctx, inter)
    assert store.writes[0] == ("bot_active", "false")
    assert store.writes[-1] == ("bot_active", "true")


@pytest.mark.asyncio
async def test_activate_loads_events_inside_replenish_not_before(store):
    ctx = make_ctx()
    seed(store, SUMMARY, FULL)
    inter = make_inter(make_guild())
    await inter.response.defer()
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(return_value=2)) as rep:
        await sw.activate_from_draft(ctx, inter)
    assert rep.await_args.args == (ctx, GUILD)  # no stale list passed
    # the lineup refresh uses a list loaded after replenishing
    ctx.lineup_service.refresh.assert_awaited_once()


def test_invites_caps_name_field_and_range():
    _, errors = sw.parse_invites_fields({"days": "366", "hours": "721"})
    assert len(errors) == 2
    assert "Days before an event" in errors[0] and "1 to 365" in errors[0]
    assert "Hours between invites" in errors[1] and "1 to 720" in errors[1]
    ok, none = sw.parse_invites_fields({"days": "365", "hours": "720"})
    assert none == [] and ok == {"outreach_days_before": 365, "outreach_cooldown_hours": 720}


@pytest.mark.asyncio
async def test_concurrent_selects_do_not_lose_a_choice(store):
    ctx = make_ctx()
    seed(store, 1, {})
    real_get, real_save = store.get_draft, store.save_draft

    async def slow_get(*a):
        await asyncio.sleep(0)
        return await real_get(*a)

    async def slow_save(*a):
        await asyncio.sleep(0)
        await real_save(*a)

    guild = make_guild()
    view = sw.SetupWizardView(ctx)
    with patch("bot.ui.setup_wizard.get_draft", slow_get), patch(
        "bot.ui.setup_wizard.save_draft", slow_save
    ):
        await asyncio.gather(
            view._choose_channel(make_inter(guild, values=["100"]), "dj_channel"),
            view._choose_channel(make_inter(guild, values=["200"]), "log_channel"),
        )
    assert store.drafts[GUILD].data == {"dj_channel": 100, "log_channel": 200}


def test_zone_abbr_and_labels_follow_the_zone():
    assert sw.zone_abbr("Europe/Berlin") in ("CET", "CEST")
    assert sw.zone_abbr("Asia/Tokyo") == "JST"
    assert sw.zone_abbr("Nope/Zone") == "Nope/Zone"


@pytest.mark.asyncio
async def test_start_time_step_uses_zone_abbreviation(store):
    ctx = make_ctx()
    seed(store, STEP["start_time"], {"timezone": "Asia/Tokyo"})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert "JST" in step.content and "CET" not in step.content


# ---------- schedule switch ----------

OFF = {"event_schedule_enabled": False}
HIDDEN = (
    "interval", "first_date", "lookahead", "default_genre", "default_location", "rules",
)


@pytest.mark.asyncio
async def test_schedule_step_toggle_flips_draft_value(store):
    ctx = make_ctx()
    seed(store, STEP["schedule"], {})
    inter = make_inter(make_guild())
    await sw.SetupWizardView(ctx).on_schedule_toggle(inter)
    assert store.drafts[GUILD].data["event_schedule_enabled"] is False
    assert "Scheduled events: off" in last_content(inter)
    toggle = next(c for c in last_view(inter).children if c.custom_id == sw.ID_SCHEDULE_TOGGLE)
    assert toggle.label == "Turn on"
    inter = make_inter(make_guild())
    await sw.SetupWizardView(ctx).on_schedule_toggle(inter)
    assert store.drafts[GUILD].data["event_schedule_enabled"] is True
    assert store.writes == []


@pytest.mark.asyncio
async def test_schedule_toggle_refuses_non_admin(store):
    view = sw.SetupWizardView(make_ctx())
    assert await view.interaction_check(make_inter(make_guild(), user=999)) is False


@pytest.mark.asyncio
async def test_next_skips_scheduled_steps_when_off_and_back_in_reverse(store):
    ctx = make_ctx()
    guild = make_guild()
    seed(store, STEP["schedule"], {**FULL, **OFF})
    view = sw.SetupWizardView(ctx)
    await view._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == STEP["timezone"]
    await view._navigate(make_inter(guild), -1)
    assert store.drafts[GUILD].step == STEP["schedule"]
    await view._navigate(make_inter(guild), -1)
    assert store.drafts[GUILD].step == STEP["slot_length"]


@pytest.mark.asyncio
async def test_next_visits_scheduled_steps_when_on(store):
    ctx = make_ctx()
    guild = make_guild()
    seed(store, STEP["schedule"], {**FULL})
    view = sw.SetupWizardView(ctx)
    visited = []
    for _ in range(4):
        await view._navigate(make_inter(guild), 1)
        visited.append(sw.STEPS[store.drafts[GUILD].step])
    assert visited == ["interval", "first_date", "lookahead", "default_genre"]


def test_next_step_clamps_at_both_ends():
    assert sw.next_step({}, 0, -1) == 0
    assert sw.next_step({}, len(sw.STEPS) - 1, 1) == len(sw.STEPS) - 1
    assert sw.scheduled_step_keys() == HIDDEN


@pytest.mark.asyncio
@pytest.mark.parametrize(("data", "total"), [({}, 22), (OFF, 16)])
async def test_step_numbers_are_consecutive(store, data, total):
    ctx = make_ctx()
    guild = make_guild()
    numbers = []
    for key in sw.STEPS:
        if key in HIDDEN and data == OFF:
            continue
        seed(store, STEP[key], {**FULL, **data})
        step = await sw.render_step(ctx, guild, store.drafts[GUILD])
        found = re.search(r"Step (\d+) of (\d+)", step.content)
        assert found and int(found.group(2)) == total, key
        numbers.append(int(found.group(1)))
    # the summary page belongs to the last numbered step
    assert numbers == [*range(1, total + 1), total]


@pytest.mark.asyncio
async def test_summary_shows_scheduled_off(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {**FULL, **OFF})
    view = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert "Scheduled events: off" in view.content
    assert "every" not in view.content.split("Scheduled events")[1].splitlines()[0]


@pytest.mark.asyncio
async def test_summary_shows_first_date_when_set(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {**FULL, "event_interval_days": 14, "first_event_date": "2099-01-02"})
    view = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert "Scheduled events: every 14 days from 2099-01-02, 6 ahead" in view.content


@pytest.mark.asyncio
async def test_prefill_defaults_schedule_on_and_drops_past_first_date(store):
    ctx = make_ctx()
    data = await sw.prefilled_data(ctx.db, GUILD)
    assert data["event_schedule_enabled"] is True and data["first_event_date"] == ""
    store.config[(GUILD, "event_schedule_enabled")] = "false"
    store.config[(GUILD, "first_event_date")] = "2099-01-02"
    data = await sw.prefilled_data(ctx.db, GUILD)
    assert data["event_schedule_enabled"] is False and data["first_event_date"] == "2099-01-02"
    store.config[(GUILD, "first_event_date")] = "2001-01-02"
    assert (await sw.prefilled_data(ctx.db, GUILD))["first_event_date"] == ""
    store.config[(GUILD, "first_event_date")] = "garbage"
    assert (await sw.prefilled_data(ctx.db, GUILD))["first_event_date"] == ""


@pytest.mark.asyncio
async def test_activate_with_schedule_off_creates_no_events_and_posts_lineup(store):
    ctx = make_ctx()
    ctx.notion_client.create_event = AsyncMock()
    seed(store, SUMMARY, {**FULL, **OFF, "first_event_date": "2099-01-02"})
    inter = make_inter(make_guild())
    await inter.response.defer()
    with patch("bot.services.event_replenish.get_value", store.get_value), patch(
        "bot.services.event_replenish.get_manual_page_ids", AsyncMock(return_value=set())
    ):
        await sw.activate_from_draft(ctx, inter)
    assert store.config[(GUILD, "event_schedule_enabled")] == "false"
    assert store.config[(GUILD, "first_event_date")] == "2099-01-02"
    ctx.notion_client.create_event.assert_not_awaited()
    ctx.lineup_service.refresh.assert_awaited_once()
    assert store.config[(GUILD, "bot_active")] == "true"


@pytest.mark.asyncio
async def test_activate_in_maintenance_is_refused(store):
    """An import replaces the data: activation writes nothing and creates no events."""
    ctx = make_ctx()
    ctx.maintenance = "restoring"
    seed(store, SUMMARY, FULL)
    inter = make_inter(make_guild())
    await inter.response.defer()
    insert = AsyncMock()
    with patch("bot.services.event_replenish.db_events.insert_event", insert):
        await sw.activate_from_draft(ctx, inter)
    insert.assert_not_awaited()
    assert (GUILD, "bot_active") not in store.config
    assert inter.followup.send.await_args.args[0] == texts.MAINTENANCE
    assert GUILD in store.drafts


# ---------- after the update: old messages and drafts ----------

def _select_values(view):
    return [o.value for o in _select(view).options]


@pytest.mark.asyncio
async def test_first_date_step_marks_asap_selected_with_non_empty_value(store):
    ctx = make_ctx()
    seed(store, STEP["first_date"], {})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    select = _select(sw.SetupWizardView(ctx, step))
    assert [o.value for o in select.options if o.default] == ["asap"]
    assert all(o.value for o in select.options)
    assert "no scheduled event is ahead" in step.content


@pytest.mark.asyncio
async def test_asap_choice_clears_the_first_date(store):
    ctx = make_ctx()
    seed(store, STEP["first_date"], {"first_event_date": "2099-01-01"})
    inter = make_inter(make_guild(), values=["asap"])
    await sw.SetupWizardView(ctx).on_value_select(inter)
    assert store.drafts[GUILD].data["first_event_date"] == ""


def test_legacy_draft_steps_are_remapped():
    old_invites = SetupDraft(1, 2, 3, 5, {"dj_channel": 1})
    old_summary = SetupDraft(1, 2, 3, 6, {"rerun": True})
    old_events = SetupDraft(1, 2, 3, 4, {})
    new_start = SetupDraft(1, 2, 3, 5, {sw.DRAFT_MARKER: True})
    for draft in (old_invites, old_summary, old_events, new_start):
        sw.migrate_legacy_draft(draft)
    assert old_invites.step == STEP["invites"] and old_summary.step == STEP["summary"]
    assert old_events.step == STEP["slots"]
    assert new_start.step == STEP["start_time"]
    assert old_invites.data["event_schedule_enabled"] is True
    assert old_invites.data["first_event_date"] == "" and old_invites.data["dj_channel"] == 1


@pytest.mark.asyncio
async def test_old_invites_draft_goes_next_to_summary_and_back_to_invites(store):
    ctx = make_ctx()
    guild = make_guild()
    seed(store, 5, dict(FULL), legacy=True)  # old wizard: step 5 was Invites
    view = sw.SetupWizardView(ctx)
    await view._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == STEP["management_channel"]  # optional, skippable
    await view._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == STEP["announcement_channel"]  # optional, skippable
    await view._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == STEP["posters"]  # optional, skippable
    await view._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == STEP["booking_rules"]
    await view._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == STEP["discord_events"]
    await view._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == STEP["dj_applications"]
    await view._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == SUMMARY
    for _ in range(7):
        await view._navigate(make_inter(guild), -1)
    assert store.drafts[GUILD].step == INVITES


@pytest.mark.asyncio
async def test_old_summary_draft_still_activates(store):
    ctx = make_ctx()
    seed(store, 6, dict(FULL), legacy=True)
    inter = make_inter(make_guild())
    await inter.response.defer()
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(return_value=0)):
        await sw.activate_from_draft(ctx, inter)
    assert store.config[(GUILD, "bot_active")] == "true"
    assert store.config[(GUILD, "event_schedule_enabled")] == "true"


@pytest.mark.asyncio
async def test_legacy_buttons_redraw_the_current_step_without_changes(store):
    ctx = make_ctx()
    seed(store, STEP["slots"], {"slots_per_event": 4})
    for legacy in (sw.ID_LEGACY_EVENTS, sw.ID_LEGACY_ZONE):
        inter = make_inter(make_guild())
        await sw.SetupWizardView(ctx).on_legacy(inter)
        assert "Slots per event" in last_content(inter)
        assert store.drafts[GUILD].data["slots_per_event"] == 4
        assert store.writes == [], legacy


# ---------- default genre, default location and rules steps ----------

D = datetime.date
RULES_STEP = STEP["rules"]
SAVE_DRAFT = {"rerun": True, **FULL}


def _rule_dict(field="genre", value="Techno", every=2, anchor=GRID_START, rule_id=None):
    return {
        "id": rule_id, "field": field, "value": value, "every": every,
        "anchor": anchor.isoformat(),
    }


def test_new_steps_follow_lookahead():
    keys = sw.STEPS
    start = keys.index("lookahead")
    assert keys[start + 1:start + 4] == ["default_genre", "default_location", "rules"]
    assert keys[start + 4] == "timezone"
    assert sw.VALUE_STEPS["default_genre"] == "default_genre"
    assert sw.VALUE_STEPS["default_location"] == "default_location"


def test_steps_hidden_when_schedule_off():
    visible = sw.visible_steps({"event_schedule_enabled": False})
    for key in ("default_genre", "default_location", "rules"):
        assert key not in visible
        assert key in sw.visible_steps({})


@pytest.mark.asyncio
async def test_default_step_offers_none_and_current(store):
    ctx = make_ctx()
    seed(store, STEP["default_genre"], {**FULL, "default_genre": "Techno"})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert step.options[0] == ("None", "__none__")
    assert ("Techno", "Techno") in step.options
    assert step.selected == "Techno"
    assert "Techno" in step.content
    seed(store, STEP["default_genre"], {**FULL})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert step.selected == "__none__"


@pytest.mark.asyncio
async def test_default_none_choice_clears_the_draft_value(store):
    ctx = make_ctx()
    seed(store, STEP["default_genre"], {**FULL, "default_genre": "Techno"})
    inter = make_inter(make_guild(), values=["__none__"])
    await sw.SetupWizardView(ctx).on_value_select(inter)
    assert store.drafts[GUILD].data["default_genre"] == ""


@pytest.mark.asyncio
async def test_default_location_other_popup_validates_length(store):
    ctx = make_ctx()
    modal = await _open_modal(store, ctx, STEP["default_location"], "on_other", dict(FULL))
    field = modal.components[0].children[0]
    assert field.max_length == 80 and field.required is False
    too_long = _modal_inter({"v": "x" * 81})
    await modal.callback(too_long)
    assert "at most 80" in too_long.response.send_message.await_args.args[0]
    assert "default_location" not in store.drafts[GUILD].data
    ok = _modal_inter({"v": "  Club Aurora  "})
    await modal.callback(ok)
    assert store.drafts[GUILD].data["default_location"] == "Club Aurora"
    empty = _modal_inter({"v": ""})
    await modal.callback(empty)
    assert store.drafts[GUILD].data["default_location"] == ""


@pytest.mark.asyncio
async def test_default_genre_other_popup_rejects_newline(store):
    ctx = make_ctx()
    modal = await _open_modal(store, ctx, STEP["default_genre"], "on_other", dict(FULL))
    bad = _modal_inter({"v": "a\nb"})
    await modal.callback(bad)
    assert texts.GENRE_ONE_LINE in bad.response.send_message.await_args.args[0]


async def _rule_modal(store, ctx, data=None):
    modal = await _open_modal(store, ctx, RULES_STEP, "on_rule_add", {**FULL, **(data or {})})
    return modal


def _rule_modal_inter(field="genre", value="House", every="1"):
    inter = make_inter(make_guild())
    inter.values = {"field": [field], "value": value, "every": every}
    return inter


@pytest.mark.asyncio
async def test_rules_step_lists_draft_rules_and_controls(store):
    ctx = make_ctx()
    seed(store, RULES_STEP, {**FULL, "rules": [_rule_dict(), _rule_dict("location", "Club", 1)]})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert 'Genre "Techno"' in step.content and 'Location "Club"' in step.content
    assert {sw.ID_RULE_ADD, sw.ID_RULE_REMOVE, sw.ID_BACK, sw.ID_NEXT} <= set(step.visible)
    assert len(step.options) == 2
    seed(store, RULES_STEP, {**FULL})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert sw.ID_RULE_REMOVE not in step.visible and sw.ID_RULE_ADD in step.visible


@pytest.mark.asyncio
async def test_rule_modal_validates_and_moves_to_start_choice(store):
    ctx = make_ctx()
    modal = await _rule_modal(store, ctx)
    for kwargs, text in (
        ({"every": "0"}, texts.RULE_EVERY_RANGE),
        ({"every": "x"}, texts.RULE_EVERY_RANGE),
        ({"value": "   "}, texts.RULE_VALUE_EMPTY),
        ({"value": "g" * 41}, texts.GENRE_TOO_LONG),
    ):
        inter = _rule_modal_inter(**kwargs)
        await modal.callback(inter)
        assert text in inter.response.send_message.await_args.args[0]
        assert "rule_pending" not in store.drafts[GUILD].data
    good = _rule_modal_inter(value=" House ", every="2")
    await modal.callback(good)
    assert store.drafts[GUILD].data["rule_pending"] == {
        "field": "genre", "value": "House", "every": 2,
    }
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert sw.ID_RULE_START in step.visible and sw.ID_RULE_CANCEL in step.visible


@pytest.mark.asyncio
async def test_rule_start_choices_follow_draft_interval(store):
    ctx = make_ctx()
    pending = {"field": "genre", "value": "House", "every": 1}
    seed(store, RULES_STEP, {
        **FULL, "event_interval_days": 14, "first_event_date": "2030-03-04",
        "rule_pending": pending,
    })
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    ctx.schedule_service.upcoming_dates.assert_any_await(
        GUILD, 10, interval_days=14, first_date=D(2030, 3, 4)
    )
    start = D(2030, 3, 4)
    assert [v for _, v in step.options] == [
        (start + datetime.timedelta(days=14 * i)).isoformat() for i in range(10)
    ]


@pytest.mark.asyncio
async def test_rule_start_adds_rule_to_draft(store):
    ctx = make_ctx()
    seed(store, RULES_STEP, {
        **FULL, "rule_pending": {"field": "genre", "value": "House", "every": 2},
    })
    inter = make_inter(make_guild(), values=[GRID_START.isoformat()])
    await sw.SetupWizardView(ctx).on_rule_start(inter)
    data = store.drafts[GUILD].data
    assert data["rules"] == [_rule_dict(value="House", every=2)]
    assert "rule_pending" not in data
    assert store.saved_schedule == []  # nothing stored before Save


@pytest.mark.asyncio
async def test_rule_start_outside_choices_is_refused(store):
    ctx = make_ctx()
    seed(store, RULES_STEP, {
        **FULL, "rule_pending": {"field": "genre", "value": "House", "every": 2},
    })
    inter = make_inter(make_guild(), values=["2031-01-01"])
    await sw.SetupWizardView(ctx).on_rule_start(inter)
    assert texts.RULE_ANCHOR_NOT_UPCOMING in inter.followup.send.await_args.args[0]
    assert "rules" not in store.drafts[GUILD].data


@pytest.mark.asyncio
async def test_rule_add_conflict_refused_in_draft(store):
    ctx = make_ctx()
    existing = _rule_dict(value="Techno", every=2)
    seed(store, RULES_STEP, {
        **FULL, "rules": [existing],
        "rule_pending": {"field": "genre", "value": "House", "every": 1},
    })
    inter = make_inter(make_guild(), values=[(GRID_START + datetime.timedelta(days=7)).isoformat()])
    await sw.SetupWizardView(ctx).on_rule_start(inter)
    reply = inter.followup.send.await_args.args[0]
    assert "collides with #1" in reply
    assert store.drafts[GUILD].data["rules"] == [existing]
    assert "rule_pending" in store.drafts[GUILD].data


@pytest.mark.asyncio
async def test_rule_cancel_drops_pending_rule(store):
    ctx = make_ctx()
    seed(store, RULES_STEP, {
        **FULL, "rule_pending": {"field": "genre", "value": "House", "every": 2},
    })
    await sw.SetupWizardView(ctx).on_rule_cancel(make_inter(make_guild()))
    assert "rule_pending" not in store.drafts[GUILD].data


@pytest.mark.asyncio
async def test_rule_remove_drops_the_picked_rule(store):
    ctx = make_ctx()
    rules = [_rule_dict(value="A"), _rule_dict("location", "B", 1)]
    seed(store, RULES_STEP, {**FULL, "rules": rules})
    await sw.SetupWizardView(ctx).on_rule_remove(make_inter(make_guild(), values=["0"]))
    assert store.drafts[GUILD].data["rules"] == [rules[1]]


@pytest.mark.asyncio
async def test_rules_controls_refuse_non_admin_and_are_registered(store):
    ctx = make_ctx()
    registered = {c.custom_id for v in sw.registered_views(ctx) for c in v.children}
    assert {
        sw.ID_RULE_ADD, sw.ID_RULE_REMOVE, sw.ID_RULE_START, sw.ID_RULE_CANCEL
    } <= registered
    view = sw.SetupWizardView(ctx)
    assert await view.interaction_check(make_inter(make_guild(), user=999)) is False


@pytest.mark.asyncio
async def test_save_writes_defaults_and_rules(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {
        **SAVE_DRAFT, "default_genre": "Techno", "default_location": "",
        "rules": [_rule_dict(rule_id=7), _rule_dict("location", "Club", 1)],
    })
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    (rules, defaults), = store.saved_schedule
    assert defaults == {"genre": "Techno", "location": None}
    assert rules == [
        Rule(7, "genre", "Techno", 2, GRID_START),
        Rule(None, "location", "Club", 1, GRID_START),
    ]
    assert last_content(inter).startswith("Settings saved.")
    assert ("default_genre", "Techno") not in store.writes  # stored by the schedule write


@pytest.mark.asyncio
async def test_save_with_schedule_off_leaves_rules_and_defaults(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {
        **SAVE_DRAFT, **OFF, "default_genre": "Techno", "rules": [_rule_dict()],
    })
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    assert store.saved_schedule == []
    ctx.schedule_service.pending_changes.assert_not_awaited()
    assert last_content(inter).startswith("Settings saved.")


@pytest.mark.asyncio
async def test_save_reanchors_rules_when_the_grid_changes(store):
    ctx = make_ctx()
    off_grid = GRID_START + datetime.timedelta(days=1)  # not on the 14 day grid
    seed(store, SUMMARY, {
        **SAVE_DRAFT, "event_interval_days": 14, "orig_event_interval_days": 7,
        "rules": [_rule_dict(anchor=off_grid, every=1)],
    })
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    ctx.schedule_service.upcoming_dates.assert_any_await(
        GUILD, sw._ORIGIN_WINDOW, interval_days=14, first_date=None
    )
    (rules, _), = store.saved_schedule
    assert rules[0].anchor == GRID_START + datetime.timedelta(days=14)


@pytest.mark.asyncio
async def test_save_refused_when_reanchor_conflicts(store):
    ctx = make_ctx()
    a = GRID_START + datetime.timedelta(days=1)
    b = GRID_START + datetime.timedelta(days=13)  # both land on the same 14 day grid date
    seed(store, SUMMARY, {
        **SAVE_DRAFT, "event_interval_days": 14, "orig_event_interval_days": 7,
        "rules": [
            _rule_dict(value="A", every=1, anchor=a),
            _rule_dict(value="B", every=1, anchor=b),
        ],
    })
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    assert store.saved_schedule == [] and store.writes == []
    text = inter.followup.send.await_args.args[0]
    assert '#1' in text and '#2' in text and '"A"' in text and '"B"' in text
    assert GUILD in store.drafts  # draft kept so the rules can be fixed
    inter.edit_original_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_save_without_grid_change_keeps_anchors(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {**SAVE_DRAFT, "rules": [_rule_dict()]})
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    ctx.schedule_service.upcoming_dates.assert_not_awaited()


def _old_grid_with_events(old_start, old_interval, new_interval, count=4):
    """upcoming_dates as the service returns it: `count` existing events on the old grid,
    then projected dates continuing from the latest event with the new interval."""
    old = [old_start + datetime.timedelta(days=old_interval * i) for i in range(count)]

    async def dates(guild_id, n=10, *, interval_days=None, first_date=None):
        step = datetime.timedelta(days=interval_days or new_interval)
        out = [ScheduleDate(d, MagicMock(date=d)) for d in old]
        out += [ScheduleDate(old[-1] + step * i, None) for i in range(1, n + 1)]
        return out[:n]

    return dates


@pytest.mark.asyncio
async def test_save_reanchors_to_first_projected_date_after_existing_events(store):
    ctx = make_ctx()
    dec5 = D(2030, 12, 5)
    ctx.schedule_service.upcoming_dates = AsyncMock(
        side_effect=_old_grid_with_events(dec5, 7, 14)
    )
    seed(store, SUMMARY, {
        **SAVE_DRAFT, "event_interval_days": 14, "orig_event_interval_days": 7,
        "rules": [_rule_dict(anchor=dec5, every=1)],
    })
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    (rules, _), = store.saved_schedule
    first_new = D(2031, 1, 9)  # Dec 26 + 14: the first event replenish creates
    assert (first_new - rules[0].anchor).days % 14 == 0
    assert rules[0].anchor >= dec5


@pytest.mark.asyncio
async def test_save_refuses_conflicting_rules_without_grid_change(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {
        **SAVE_DRAFT,
        "rules": [
            _rule_dict(value="A", every=1, anchor=GRID_START),
            _rule_dict(value="B", every=1, anchor=GRID_START + datetime.timedelta(days=7)),
        ],
    })
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    assert store.saved_schedule == [] and store.writes == []
    text = inter.followup.send.await_args.args[0]
    assert "#1" in text and "#2" in text
    assert GUILD in store.drafts


@pytest.mark.asyncio
async def test_save_with_schedule_off_still_reanchors_on_grid_change(store):
    ctx = make_ctx()
    off_grid = GRID_START + datetime.timedelta(days=1)
    seed(store, SUMMARY, {
        **SAVE_DRAFT, **OFF, "event_interval_days": 14, "orig_event_interval_days": 7,
        "rules": [_rule_dict(anchor=off_grid, every=1, rule_id=3)],
    })
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    (rules, _), = store.saved_schedule
    assert rules == [Rule(3, "genre", "Techno", 1, GRID_START + datetime.timedelta(days=14))]


@pytest.mark.asyncio
async def test_save_refused_without_schedule_service_when_grid_changes(store):
    ctx = make_ctx()
    ctx.schedule_service = None
    seed(store, SUMMARY, {
        **SAVE_DRAFT, "event_interval_days": 14, "orig_event_interval_days": 7,
        "rules": [_rule_dict()],
    })
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    assert store.saved_schedule == [] and store.writes == []
    assert inter.followup.send.await_args.args[0] == texts.SETUP_RULES_NO_GRID
    assert GUILD in store.drafts


@pytest.mark.asyncio
async def test_summary_shows_moved_rule_starts_when_grid_changes(store):
    ctx = make_ctx()
    off_grid = GRID_START + datetime.timedelta(days=1)
    seed(store, SUMMARY, {
        **SAVE_DRAFT, "event_interval_days": 14, "orig_event_interval_days": 7,
        "rules": [_rule_dict(anchor=off_grid, every=1)],
    })
    view = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    label = texts.schedule_date_label
    new = GRID_START + datetime.timedelta(days=14)
    assert texts.setup_rule_moved(
        1, label(texts.PROJECTED_EVENT_NAME, off_grid), label(texts.PROJECTED_EVENT_NAME, new)
    ) in view.content


@pytest.mark.asyncio
async def test_summary_shows_no_moves_without_grid_change(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {**SAVE_DRAFT, "rules": [_rule_dict()]})
    view = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert "moves" not in view.content


@pytest.mark.asyncio
async def test_save_without_rules_key_keeps_stored_rules_and_defaults(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {**SAVE_DRAFT, "default_genre": "Techno"})
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    (rules, defaults), = store.saved_schedule
    assert rules is None  # stored rules stay
    assert defaults == {"genre": "Techno"}  # location key missing: stored default stays


@pytest.mark.asyncio
async def test_old_draft_without_rules_key_reanchors_stored_rules_on_grid_change(store):
    ctx = make_ctx()
    off_grid = GRID_START + datetime.timedelta(days=1)
    store.rules = [Rule(5, "location", "Hall B", 1, off_grid)]
    seed(store, SUMMARY, {
        **SAVE_DRAFT, "event_interval_days": 14, "orig_event_interval_days": 7,
    })
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    (rules, _), = store.saved_schedule
    assert rules == [
        Rule(5, "location", "Hall B", 1, GRID_START + datetime.timedelta(days=14))
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [sw.save_from_draft, sw.activate_from_draft])
async def test_maintenance_starting_while_waiting_for_the_lock_refuses(store, action):
    ctx = make_ctx()
    data = {**SAVE_DRAFT, "rules": [_rule_dict()]}
    if action is sw.activate_from_draft:
        data.pop("rerun")
    seed(store, SUMMARY, data)
    inter = make_inter(make_guild())
    await inter.response.defer()
    lock = sw.guild_lock(GUILD)
    await lock.acquire()
    task = asyncio.create_task(action(ctx, inter))
    await asyncio.sleep(0)  # passes the first check, then waits for the lock
    ctx.maintenance = object()
    lock.release()
    await task
    assert store.saved_schedule == [] and store.writes == []
    assert inter.followup.send.await_args.args[0] == texts.MAINTENANCE


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [sw.save_from_draft, sw.activate_from_draft])
async def test_save_and_activate_refused_during_maintenance(store, action):
    ctx = make_ctx()
    ctx.maintenance = object()
    data = {**SAVE_DRAFT, "rules": [_rule_dict()]}
    if action is sw.activate_from_draft:
        data.pop("rerun")
    seed(store, SUMMARY, data)
    inter = make_inter(make_guild())
    await inter.response.defer()
    await action(ctx, inter)
    assert store.saved_schedule == [] and store.writes == []
    assert inter.followup.send.await_args.args[0] == texts.MAINTENANCE
    assert GUILD in store.drafts


@pytest.mark.asyncio
async def test_save_failure_in_schedule_write_keeps_draft(store):
    ctx = make_ctx()
    store.save_schedule_error = RuntimeError("boom")
    seed(store, SUMMARY, {**SAVE_DRAFT, "rules": [_rule_dict()]})
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    assert GUILD in store.drafts
    assert inter.followup.send.await_args.args[0] == texts.SETUP_ERROR


@pytest.mark.asyncio
async def test_save_offers_apply_view(store):
    from bot.services.schedule import PendingChange
    from bot.ui.schedule_views import ApplyChangesView
    from tests.notion.factories import make_event

    change = PendingChange(make_event(date=D(2030, 1, 7)), "genre", None, "Techno")
    ctx = make_ctx()
    ctx.schedule_service.pending_changes = AsyncMock(return_value=[change])
    seed(store, SUMMARY, {**SAVE_DRAFT, "default_genre": "Techno"})
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    assert last_content(inter).startswith("Settings saved.")
    kwargs = inter.followup.send.await_args.kwargs
    view = kwargs["view"]
    assert isinstance(view, ApplyChangesView) and view.origin is inter
    assert view.required_rights == ("setup",)  # setup includes applying
    assert kwargs["ephemeral"] is True
    assert inter.followup.send.await_args.args[0] == view.content(texts.SETUP_APPLY_INTRO)


@pytest.mark.asyncio
async def test_save_without_pending_changes_sends_no_view(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {**SAVE_DRAFT})
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    inter.followup.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_activate_stores_defaults_and_rules(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {
        **FULL, "default_location": "Club", "rules": [_rule_dict()],
    })
    inter = make_inter(make_guild())
    await inter.response.defer()
    await sw.activate_from_draft(ctx, inter)
    (rules, defaults), = store.saved_schedule
    assert defaults == {"location": "Club"} and len(rules) == 1


@pytest.mark.asyncio
async def test_rerun_loads_stored_rules(store):
    stored = Rule(5, "location", "Club", 2, D(2030, 2, 4))
    store.rules = [stored]
    store.defaults = {"genre": "Techno"}
    data = await sw.prefilled_data(make_ctx().db, GUILD, make_guild())
    assert data["rules"] == [_rule_dict("location", "Club", 2, D(2030, 2, 4), rule_id=5)]
    assert data["default_genre"] == "Techno" and data["default_location"] == ""
    assert data["orig_event_interval_days"] == 7 and data["orig_first_event_date"] == ""


@pytest.mark.asyncio
async def test_summary_shows_defaults_and_rule_count(store):
    ctx = make_ctx()
    lines = await sw.summary_lines(ctx, make_guild(), {
        **FULL, "default_genre": "Techno", "rules": [_rule_dict()],
    })
    joined = "\n".join(lines)
    assert "Default genre: Techno" in joined and "Default location: none" in joined
    assert "Rules: 1" in joined
    off = "\n".join(await sw.summary_lines(ctx, make_guild(), {**FULL, **OFF}))
    assert "Default genre" not in off and "Rules:" not in off


def test_step_numbers_of_an_open_draft_shift_past_the_new_steps():
    old_timezone = SetupDraft(1, 2, 3, 11, {sw.DRAFT_MARKER: True})
    old_invites = SetupDraft(1, 2, 3, 12, {sw.DRAFT_MARKER: True})
    old_lookahead = SetupDraft(1, 2, 3, 10, {sw.DRAFT_MARKER: True})
    for draft in (old_timezone, old_invites, old_lookahead):
        sw.migrate_legacy_draft(draft)
    assert old_timezone.step == STEP["timezone"] and old_invites.step == STEP["invites"]
    assert old_lookahead.step == STEP["lookahead"]
    again = SetupDraft(1, 2, 3, STEP["timezone"], dict(old_timezone.data))
    sw.migrate_legacy_draft(again)
    assert again.step == STEP["timezone"]


# ---------- DJ management channel step and backfill question ----------

MGMT = STEP["management_channel"]
MGMT_CH = 900
MGMT_KEY = "management_channel"


class FakeMgmt:
    """Stands in for ManagementLineupService; records what the config held at each call."""

    def __init__(self, store, eligible=0, error=None):
        self.store = store
        self.eligible = [SimpleNamespace(page_id=f"ev{i}") for i in range(eligible)]
        self.error = error
        self.calls: list[tuple[str, int | None, str | None, str | None]] = []

    async def eligible_backfill_events(self, events=None):
        return list(self.eligible)

    async def backfill(self, mode, channel_id=None):
        self.calls.append((
            mode,
            channel_id,
            self.store.config.get((GUILD, MGMT_KEY)),
            self.store.config.get((GUILD, "bot_active")),
        ))
        if self.error is not None:
            raise self.error
        return len(self.eligible)


def mgmt_ctx(store, eligible=0, error=None):
    ctx = make_ctx()
    ctx.management_lineup_service = FakeMgmt(store, eligible, error)
    return ctx


def mgmt_guild(**kwargs):
    return make_guild(channel_ids=(100, 200, MGMT_CH, 901), **kwargs)


def _button(view, cid):
    return next(c for c in view.children if c.custom_id == cid)


def test_management_step_sits_right_before_booking_rules_and_summary():
    assert sw.STEPS[-7:] == [
        "management_channel", "announcement_channel", "posters", "booking_rules",
        "discord_events", "dj_applications", "summary",
    ]
    assert sw.total_steps() == 22
    assert sw.total_steps({"event_schedule_enabled": False}) == 16


@pytest.mark.asyncio
async def test_management_layout_and_registered_views_carry_every_control():
    mgmt_ids = {sw.ID_MGMT_CHANNEL, sw.ID_MGMT_CLEAR, sw.ID_MGMT_ALL, sw.ID_MGMT_NEW}
    assert (sw.ID_MGMT_CHANNEL, sw.ID_MGMT_CLEAR, sw.ID_MGMT_ALL, sw.ID_MGMT_NEW) == (
        "setup:mgmt_channel", "setup:mgmt_clear", "setup:mgmt_all", "setup:mgmt_new",
    )
    layout = sw._layout(SetupDraft(0, 0, 0, MGMT, {}))
    assert mgmt_ids | {sw.ID_BACK, sw.ID_NEXT} == set(layout.visible)
    registered = set()
    for view in sw.registered_views(make_ctx()):
        registered |= ids(view)
    assert mgmt_ids <= registered


@pytest.mark.asyncio
async def test_management_step_without_channel_allows_next_and_explains(store):
    ctx = mgmt_ctx(store, eligible=2)
    seed(store, MGMT, dict(FULL))
    step = await sw.render_step(ctx, mgmt_guild(), store.drafts[GUILD])
    view = sw.SetupWizardView(ctx, step)
    assert ids(view) == {sw.ID_MGMT_CHANNEL, sw.ID_MGMT_CLEAR, sw.ID_BACK, sw.ID_NEXT}
    assert not disabled_next(view)
    assert f"Step {MGMT + 1} of {sw.total_steps()}" in step.content
    assert "DJ Management channel" in step.content
    assert "staff" in step.content.lower()
    assert "turns this feature off" in step.content


@pytest.mark.asyncio
async def test_management_step_asks_backfill_and_blocks_next_until_answered(store):
    ctx = mgmt_ctx(store, eligible=2)
    guild = mgmt_guild()
    seed(store, MGMT, {**FULL, "orig_management_channel": None})
    wizard = sw.SetupWizardView(ctx)
    inter = make_inter(guild, values=[str(MGMT_CH)])
    await wizard._choose_channel(inter, MGMT_KEY)
    assert store.drafts[GUILD].data[MGMT_KEY] == MGMT_CH
    view = last_view(inter)
    assert {sw.ID_MGMT_ALL, sw.ID_MGMT_NEW} <= ids(view)
    assert disabled_next(view)
    assert _button(view, sw.ID_MGMT_ALL).label == "Post all existing (2)"
    assert _button(view, sw.ID_MGMT_NEW).label == "Only new"
    assert "2 upcoming events are already fully booked" in last_content(inter)
    # Next does not move while unanswered
    await wizard._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == MGMT
    inter = make_inter(guild)
    await wizard.on_mgmt_new(inter)
    assert store.drafts[GUILD].data["management_backfill"] == "new"
    assert not disabled_next(last_view(inter))
    inter = make_inter(guild)
    await wizard.on_mgmt_all(inter)
    assert store.drafts[GUILD].data["management_backfill"] == "all"
    assert not disabled_next(last_view(inter))
    await wizard._navigate(make_inter(guild), 1)
    assert store.drafts[GUILD].step == STEP["announcement_channel"]
    assert store.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["no_events", "unchanged", "no_service"])
async def test_management_step_without_backfill_question(store, case):
    ctx = mgmt_ctx(store, eligible=0 if case == "no_events" else 3)
    if case == "no_service":
        ctx.management_lineup_service = None
    orig = MGMT_CH if case == "unchanged" else None
    seed(store, MGMT, {**FULL, MGMT_KEY: MGMT_CH, "orig_management_channel": orig})
    step = await sw.render_step(ctx, mgmt_guild(), store.drafts[GUILD])
    view = sw.SetupWizardView(ctx, step)
    assert sw.ID_MGMT_ALL not in ids(view) and sw.ID_MGMT_NEW not in ids(view)
    assert not disabled_next(view)


@pytest.mark.asyncio
async def test_management_step_channel_change_or_clear_resets_the_answer(store):
    ctx = mgmt_ctx(store, eligible=1)
    guild = mgmt_guild()
    seed(store, MGMT, {**FULL, MGMT_KEY: MGMT_CH, "management_backfill": "all"})
    wizard = sw.SetupWizardView(ctx)
    inter = make_inter(guild, values=["901"])
    await wizard._choose_channel(inter, MGMT_KEY)
    data = store.drafts[GUILD].data
    assert data[MGMT_KEY] == 901 and "management_backfill" not in data
    assert disabled_next(last_view(inter))
    await wizard.on_mgmt_all(make_inter(guild))
    assert store.drafts[GUILD].data["management_backfill"] == "all"
    inter = make_inter(guild)
    await wizard.on_mgmt_clear(inter)
    data = store.drafts[GUILD].data
    assert MGMT_KEY not in data and "management_backfill" not in data
    assert not disabled_next(last_view(inter))
    assert "No channel selected yet." in last_content(inter)


@pytest.mark.asyncio
async def test_management_step_bad_channel_blocks_next(store):
    ctx = mgmt_ctx(store)
    seed(store, MGMT, {**FULL, MGMT_KEY: MGMT_CH})
    guild = mgmt_guild(perms={"send_messages": True, "embed_links": False})
    step = await sw.render_step(ctx, guild, store.drafts[GUILD])
    assert step.next_disabled
    assert "Embed Links" in step.content


@pytest.mark.asyncio
async def test_management_controls_refuse_non_admin(store):
    ctx = mgmt_ctx(store, eligible=1)
    seed(store, MGMT, dict(FULL))
    inter = make_inter(mgmt_guild(), user=999)
    assert await sw.SetupWizardView(ctx).interaction_check(inter) is False


def test_draft_at_old_summary_moves_to_new_summary_once():
    old_summary = SetupDraft(1, 2, 3, 16, {sw.DRAFT_MARKER: True, sw.STEPS_MARKER: True})
    old_invites = SetupDraft(1, 2, 3, 15, {sw.DRAFT_MARKER: True, sw.STEPS_MARKER: True})
    v2_summary = SetupDraft(1, 2, 3, 13, {sw.DRAFT_MARKER: True})
    legacy_summary = SetupDraft(1, 2, 3, 6, {"rerun": True})
    for draft in (old_summary, old_invites, v2_summary, legacy_summary):
        sw.migrate_legacy_draft(draft)
        assert draft.data[sw.STEPS_V4_MARKER] is True
    assert old_summary.step == STEP["summary"]
    assert old_invites.step == STEP["invites"]
    assert v2_summary.step == STEP["summary"]
    assert legacy_summary.step == STEP["summary"]
    # Migrated once: a draft now on the management step stays there
    again = SetupDraft(1, 2, 3, MGMT, dict(old_summary.data))
    sw.migrate_legacy_draft(again)
    assert again.step == MGMT


@pytest.mark.asyncio
async def test_old_summary_draft_loads_at_the_new_summary(store):
    ctx = make_ctx()
    store.drafts[GUILD] = SetupDraft(
        GUILD, 55, 7, 16, {**FULL, sw.DRAFT_MARKER: True, sw.STEPS_MARKER: True}
    )
    store.legacy.add(GUILD)  # keep the stored markers as they are
    await sw.SetupWizardView(ctx)._navigate(make_inter(make_guild()), -1)
    assert store.drafts[GUILD].step == STEP["dj_applications"]


@pytest.mark.asyncio
async def test_prefill_reads_the_management_channel(store):
    store.config[(GUILD, MGMT_KEY)] = str(MGMT_CH)
    data = await sw.prefilled_data(MagicMock(), GUILD)
    assert data[MGMT_KEY] == MGMT_CH and data["orig_management_channel"] == MGMT_CH
    assert data[sw.STEPS_MARKER] is True and data[sw.STEPS_V4_MARKER] is True
    store.config[(GUILD, MGMT_KEY)] = "junk"
    data = await sw.prefilled_data(MagicMock(), GUILD)
    assert MGMT_KEY not in data and data["orig_management_channel"] is None


@pytest.mark.asyncio
async def test_write_all_stores_and_deletes_the_management_channel(store):
    await sw._write_all(MagicMock(), GUILD, {**FULL, MGMT_KEY: MGMT_CH})
    assert store.config[(GUILD, MGMT_KEY)] == str(MGMT_CH)
    await sw._write_all(MagicMock(), GUILD, dict(FULL))
    assert (GUILD, MGMT_KEY) not in store.config
    assert (MGMT_KEY, None) in store.writes


@pytest.mark.asyncio
async def test_write_all_never_stores_the_backfill_answer(store):
    await sw._write_all(MagicMock(), GUILD, {**FULL, MGMT_KEY: MGMT_CH,
                                            "management_backfill": "all"})
    assert not any("backfill" in key for _, key in store.config)


async def _activate(store, ctx, data):
    seed(store, SUMMARY, data)
    inter = make_inter(mgmt_guild())
    await inter.response.defer()
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(return_value=0)):
        await sw.activate_from_draft(ctx, inter)
    return inter


@pytest.mark.asyncio
async def test_activate_backfill_all_runs_after_channel_and_activation(store):
    ctx = mgmt_ctx(store, eligible=2)
    await _activate(store, ctx, {**FULL, MGMT_KEY: MGMT_CH, "management_backfill": "all"})
    assert ctx.management_lineup_service.calls == [("all", MGMT_CH, str(MGMT_CH), "true")]
    assert store.config[(GUILD, "bot_active")] == "true"


@pytest.mark.asyncio
async def test_activate_backfill_new_runs_before_the_channel_is_stored(store):
    ctx = mgmt_ctx(store, eligible=2)
    await _activate(store, ctx, {**FULL, MGMT_KEY: MGMT_CH, "management_backfill": "new"})
    assert ctx.management_lineup_service.calls == [("new", MGMT_CH, None, "false")]
    assert store.config[(GUILD, MGMT_KEY)] == str(MGMT_CH)
    assert store.config[(GUILD, "bot_active")] == "true"


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [
    {MGMT_KEY: MGMT_CH},
    {"management_backfill": "all"},
    {"management_backfill": "new"},
])
async def test_activate_without_answer_or_channel_runs_no_backfill(store, data):
    ctx = mgmt_ctx(store, eligible=2)
    await _activate(store, ctx, {**FULL, **data})
    assert ctx.management_lineup_service.calls == []
    assert store.config[(GUILD, "bot_active")] == "true"


@pytest.mark.asyncio
async def test_activate_without_service_ignores_the_answer(store):
    ctx = make_ctx()
    inter = await _activate(
        store, ctx, {**FULL, MGMT_KEY: MGMT_CH, "management_backfill": "all"}
    )
    assert store.config[(GUILD, "bot_active")] == "true"
    assert "RaveBot is active" in last_content(inter)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["all", "new"])
async def test_failing_backfill_does_not_fail_activation(store, mode):
    ctx = mgmt_ctx(store, eligible=2, error=RuntimeError("boom"))
    inter = await _activate(
        store, ctx, {**FULL, MGMT_KEY: MGMT_CH, "management_backfill": mode}
    )
    assert len(ctx.management_lineup_service.calls) == 1
    assert store.config[(GUILD, "bot_active")] == "true"
    assert store.config[(GUILD, MGMT_KEY)] == str(MGMT_CH)
    assert GUILD not in store.drafts
    assert "RaveBot is active" in last_content(inter)
    inter.followup.send.assert_not_awaited()


async def _save(store, ctx, data):
    seed(store, SUMMARY, {"rerun": True, **FULL, **data})
    inter = make_inter(mgmt_guild())
    await inter.response.defer()
    await sw.save_from_draft(ctx, inter)
    return inter


@pytest.mark.asyncio
async def test_save_runs_backfill_in_the_right_order(store):
    ctx = mgmt_ctx(store, eligible=1)
    store.config[(GUILD, "bot_active")] = "true"
    await _save(store, ctx, {MGMT_KEY: MGMT_CH, "management_backfill": "new"})
    await _save(store, ctx, {MGMT_KEY: 901, "management_backfill": "all"})
    assert ctx.management_lineup_service.calls == [
        ("new", MGMT_CH, None, "true"),
        ("all", 901, "901", "true"),
    ]


@pytest.mark.asyncio
async def test_failing_backfill_does_not_fail_save(store):
    ctx = mgmt_ctx(store, eligible=1, error=RuntimeError("boom"))
    inter = await _save(store, ctx, {MGMT_KEY: MGMT_CH, "management_backfill": "all"})
    assert store.config[(GUILD, MGMT_KEY)] == str(MGMT_CH)
    assert GUILD not in store.drafts
    assert last_content(inter).startswith("Settings saved.")


@pytest.mark.asyncio
async def test_save_with_cleared_channel_deletes_the_key(store):
    ctx = mgmt_ctx(store, eligible=1)
    store.config[(GUILD, MGMT_KEY)] = str(MGMT_CH)
    await _save(store, ctx, {"orig_management_channel": MGMT_CH})
    assert (GUILD, MGMT_KEY) not in store.config
    assert ctx.management_lineup_service.calls == []


@pytest.mark.asyncio
async def test_summary_lists_the_management_channel(store):
    ctx = make_ctx()
    lines = await sw.summary_lines(ctx, make_guild(), {**FULL, MGMT_KEY: MGMT_CH})
    assert f"DJ Management channel: <#{MGMT_CH}>" in lines
    assert lines.index(f"DJ Management channel: <#{MGMT_CH}>") == 2
    lines = await sw.summary_lines(ctx, make_guild(), dict(FULL))
    assert "DJ Management channel: not set" in lines
    joined = "\n".join(await sw.summary_lines(
        ctx, make_guild(), {**FULL, MGMT_KEY: MGMT_CH, "management_backfill": "new"}
    ))
    assert "Existing fully booked events: no message (only new ones)" in joined
    joined = "\n".join(await sw.summary_lines(
        ctx, make_guild(), {**FULL, MGMT_KEY: MGMT_CH, "management_backfill": "all"}
    ))
    assert "Existing fully booked events: post a message for each" in joined


def test_management_texts_have_no_em_dash():
    strings = [
        texts.SETUP_MGMT_CHANNEL_QUESTION,
        texts.setup_mgmt_backfill(3, None),
        texts.setup_mgmt_backfill(1, "all"),
        texts.setup_mgmt_backfill(1, "new"),
        texts.setup_mgmt_all_label(4),
    ]
    for s in strings:
        assert "—" not in s


# ---------- booking rules step ----------

BOOKING = STEP.get("booking_rules", -1)
RULE_KEYS = ("slot_limit_enabled", "slot_limit_max", "cancel_cutoff_enabled",
             "cancel_cutoff_minutes")
DEFAULT_RULE_DATA = {"slot_limit_enabled": True, "slot_limit_max": 2,
                     "cancel_cutoff_enabled": True, "cancel_cutoff_minutes": 60}
STORED_RULES = {(GUILD, "slot_limit_enabled"): "false", (GUILD, "slot_limit_max"): "5",
                (GUILD, "cancel_cutoff_enabled"): "true",
                (GUILD, "cancel_cutoff_minutes"): "0"}
STORED_RULE_DATA = {"slot_limit_enabled": False, "slot_limit_max": 5,
                    "cancel_cutoff_enabled": True, "cancel_cutoff_minutes": 0}


def _rule_config(store):
    return {key: store.config.get((GUILD, key)) for key in RULE_KEYS}


def test_booking_rules_step_sits_right_before_summary():
    assert sw.STEPS.index("booking_rules") == len(sw.STEPS) - 4
    assert sw.STEPS[sw.STEPS.index("booking_rules") - 1] == "posters"
    assert sw.STEPS[sw.STEPS.index("booking_rules") + 1] == "discord_events"
    assert sw.step_number("booking_rules") == sw.total_steps() - 2 == 20
    assert (sw.ID_SLOT_LIMIT_TOGGLE, sw.ID_CUTOFF_TOGGLE, sw.ID_RULES_CHANGE) == (
        "setup:slot_limit_toggle", "setup:cutoff_toggle", "setup:rules_change",
    )


@pytest.mark.asyncio
async def test_booking_rules_layout_and_registered_views_carry_every_control():
    rule_ids = {sw.ID_SLOT_LIMIT_TOGGLE, sw.ID_CUTOFF_TOGGLE, sw.ID_RULES_CHANGE}
    layout = sw._layout(SetupDraft(0, 0, 0, BOOKING, {}))
    assert set(layout.visible) == rule_ids | {sw.ID_BACK, sw.ID_NEXT}
    registered = set()
    for view in sw.registered_views(make_ctx()):
        registered |= ids(view)
    assert rule_ids <= registered


@pytest.mark.asyncio
async def test_first_run_draft_starts_with_default_rules(store):
    data = await sw.prefilled_data(MagicMock(), GUILD, rerun=False)
    assert {k: data[k] for k in RULE_KEYS} == DEFAULT_RULE_DATA
    assert data[sw.STEPS_V5_MARKER] is True
    ctx = make_ctx()
    seed(store, BOOKING, {**FULL, **data})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    view = sw.SetupWizardView(ctx, step)
    assert ids(view) == {sw.ID_SLOT_LIMIT_TOGGLE, sw.ID_CUTOFF_TOGGLE, sw.ID_RULES_CHANGE,
                         sw.ID_BACK, sw.ID_NEXT}
    assert not disabled_next(view)
    assert f"Step {BOOKING + 1} of {sw.total_steps()}: Booking rules" in step.content
    assert "Slot limit: on, 2 per event" in step.content
    assert "Cancellation cutoff: on, 60 minutes before the start" in step.content
    assert "one DJ can book in one event" in step.content
    assert "0 means" in step.content and "admin" in step.content.lower()
    assert _button(view, sw.ID_SLOT_LIMIT_TOGGLE).label == "Slot limit: on"
    assert _button(view, sw.ID_CUTOFF_TOGGLE).label == "Cancellation cutoff: on"
    assert _button(view, sw.ID_RULES_CHANGE).label == "Change"


@pytest.mark.asyncio
async def test_rerun_draft_starts_with_stored_rules(store):
    store.config.update(STORED_RULES)
    data = await sw.prefilled_data(MagicMock(), GUILD)
    assert {k: data[k] for k in RULE_KEYS} == STORED_RULE_DATA
    ctx = make_ctx()
    seed(store, BOOKING, {**FULL, **data})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert "Slot limit: off" in step.content
    assert "Cancellation cutoff: on, 0 minutes before the start" in step.content
    view = sw.SetupWizardView(ctx, step)
    assert _button(view, sw.ID_SLOT_LIMIT_TOGGLE).label == "Slot limit: off"


@pytest.mark.asyncio
async def test_old_draft_without_rule_keys_uses_the_stored_rules(store):
    store.config.update(STORED_RULES)
    ctx = make_ctx()
    seed(store, BOOKING, {"rerun": True, **FULL})
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])
    assert "Slot limit: off" in step.content
    store.writes.clear()
    await sw._write_all(MagicMock(), GUILD, {"rerun": True, **FULL})
    assert _rule_config(store) == {"slot_limit_enabled": "false", "slot_limit_max": "5",
                                   "cancel_cutoff_enabled": "true",
                                   "cancel_cutoff_minutes": "0"}
    lines = await sw.summary_lines(ctx, make_guild(), {**FULL}, GUILD)
    assert "Slot limit: off" in lines


@pytest.mark.asyncio
@pytest.mark.parametrize(("handler", "flipped"), [
    ("on_slot_limit_toggle", "slot_limit_enabled"),
    ("on_cutoff_toggle", "cancel_cutoff_enabled"),
])
async def test_booking_rule_toggle_flips_only_its_rule(store, handler, flipped):
    ctx = make_ctx()
    seed(store, BOOKING, {**FULL, **DEFAULT_RULE_DATA})
    inter = make_inter(make_guild())
    await getattr(sw.SetupWizardView(ctx), handler)(inter)
    data = store.drafts[GUILD].data
    assert {k: data[k] for k in RULE_KEYS} == {**DEFAULT_RULE_DATA, flipped: False}
    inter = make_inter(make_guild())
    await getattr(sw.SetupWizardView(ctx), handler)(inter)
    data = store.drafts[GUILD].data
    assert {k: data[k] for k in RULE_KEYS} == DEFAULT_RULE_DATA
    assert store.writes == []


@pytest.mark.asyncio
async def test_booking_rule_toggle_on_old_draft_keeps_other_stored_rules(store):
    store.config.update(STORED_RULES)
    ctx = make_ctx()
    seed(store, BOOKING, {"rerun": True, **FULL})
    await sw.SetupWizardView(ctx).on_cutoff_toggle(make_inter(make_guild()))
    data = store.drafts[GUILD].data
    assert {k: data[k] for k in RULE_KEYS} == {**STORED_RULE_DATA,
                                               "cancel_cutoff_enabled": False}


def test_rules_popup_parser_accepts_valid_numbers():
    parsed, errors = sw.parse_rules_fields({"limit": " 3 ", "cutoff": "90"})
    assert errors == []
    assert parsed == {"slot_limit_max": 3, "cancel_cutoff_minutes": 90}
    parsed, errors = sw.parse_rules_fields({"limit": "100", "cutoff": "0"})
    assert parsed == {"slot_limit_max": 100, "cancel_cutoff_minutes": 0} and errors == []
    parsed, errors = sw.parse_rules_fields({"limit": "1", "cutoff": "10080"})
    assert parsed == {"slot_limit_max": 1, "cancel_cutoff_minutes": 10080} and errors == []


@pytest.mark.parametrize(("fields", "bad"), [
    ({"limit": "0", "cutoff": "60"}, "limit"),
    ({"limit": "101", "cutoff": "60"}, "limit"),
    ({"limit": "", "cutoff": "60"}, "limit"),
    ({"limit": "abc", "cutoff": "60"}, "limit"),
    ({"limit": "2", "cutoff": "10081"}, "cutoff"),
    ({"limit": "2", "cutoff": ""}, "cutoff"),
    ({"limit": "2", "cutoff": "abc"}, "cutoff"),
    ({"limit": "2", "cutoff": "-1"}, "cutoff"),
])
def test_rules_popup_parser_rejects_out_of_range(fields, bad):
    parsed, errors = sw.parse_rules_fields(fields)
    assert len(errors) == 1
    if bad == "limit":
        assert errors[0] == (
            "Slots per DJ and event: enter a whole number from 1 to 100."
        )
        assert "slot_limit_max" not in parsed
    else:
        assert errors[0] == (
            "Minutes before the event start: enter a whole number from 0 to 10080."
        )
        assert "cancel_cutoff_minutes" not in parsed


@pytest.mark.asyncio
async def test_rules_popup_shows_current_values_and_updates_the_draft(store):
    ctx = make_ctx()
    modal = await _open_modal(
        store, ctx, BOOKING, "on_rules_change", {**FULL, **STORED_RULE_DATA}
    )
    fields = {c.custom_id: c for row in modal.components for c in row.children}
    assert fields["limit"].label == "Slots per DJ and event" and fields["limit"].value == "5"
    assert fields["cutoff"].label == "Minutes before the event start"
    assert fields["cutoff"].value == "0"
    bad = _modal_inter({"limit": "0", "cutoff": "60"})
    await modal.callback(bad)
    assert "from 1 to 100" in bad.response.send_message.await_args.args[0]
    assert store.drafts[GUILD].data["slot_limit_max"] == 5
    good = _modal_inter({"limit": "4", "cutoff": "120"})
    await modal.callback(good)
    good.response.defer.assert_awaited_once_with(with_message=False)
    data = store.drafts[GUILD].data
    assert {k: data[k] for k in RULE_KEYS} == {**STORED_RULE_DATA, "slot_limit_max": 4,
                                               "cancel_cutoff_minutes": 120}
    assert "Slot limit: off" in last_content(good)
    assert store.writes == []


@pytest.mark.asyncio
async def test_write_all_stores_the_four_rule_keys(store):
    await sw._write_all(MagicMock(), GUILD, {**FULL, **STORED_RULE_DATA})
    assert _rule_config(store) == {"slot_limit_enabled": "false", "slot_limit_max": "5",
                                   "cancel_cutoff_enabled": "true",
                                   "cancel_cutoff_minutes": "0"}
    await sw._write_all(MagicMock(), GUILD, {**FULL, **DEFAULT_RULE_DATA})
    assert _rule_config(store) == {"slot_limit_enabled": "true", "slot_limit_max": "2",
                                   "cancel_cutoff_enabled": "true",
                                   "cancel_cutoff_minutes": "60"}


@pytest.mark.asyncio
async def test_summary_lists_the_booking_rules(store):
    ctx = make_ctx()
    lines = await sw.summary_lines(ctx, make_guild(), {**FULL, **DEFAULT_RULE_DATA})
    assert "Slot limit: on, 2 per event" in lines
    assert "Cancellation cutoff: on, 60 minutes before the start" in lines
    lines = await sw.summary_lines(ctx, make_guild(), {
        **FULL, **DEFAULT_RULE_DATA, "slot_limit_enabled": False,
        "cancel_cutoff_enabled": False,
    })
    assert "Slot limit: off" in lines and "Cancellation cutoff: off" in lines


def test_draft_at_v4_summary_moves_to_new_summary_once():
    v4 = {sw.DRAFT_MARKER: True, sw.STEPS_MARKER: True, sw.STEPS_V4_MARKER: True}
    v4_summary = SetupDraft(1, 2, 3, 17, dict(v4))
    v4_mgmt = SetupDraft(1, 2, 3, 16, dict(v4))
    v3_summary = SetupDraft(1, 2, 3, 16, {sw.DRAFT_MARKER: True, sw.STEPS_MARKER: True})
    legacy_summary = SetupDraft(1, 2, 3, 6, {"rerun": True})
    for draft in (v4_summary, v4_mgmt, v3_summary, legacy_summary):
        sw.migrate_legacy_draft(draft)
        assert draft.data[sw.STEPS_V5_MARKER] is True
    assert v4_summary.step == STEP["summary"]
    assert v4_mgmt.step == STEP["management_channel"]
    assert v3_summary.step == STEP["summary"]
    assert legacy_summary.step == STEP["summary"]
    # Migrated once: a draft now on the booking rules step stays there
    again = SetupDraft(1, 2, 3, BOOKING, dict(v4_summary.data))
    sw.migrate_legacy_draft(again)
    assert again.step == BOOKING


@pytest.mark.asyncio
async def test_v4_summary_draft_loads_at_the_new_summary(store):
    ctx = make_ctx()
    store.drafts[GUILD] = SetupDraft(GUILD, 55, 7, 17, {
        "rerun": True, **FULL, sw.DRAFT_MARKER: True, sw.STEPS_MARKER: True,
        sw.STEPS_V4_MARKER: True,
    })
    store.legacy.add(GUILD)  # keep the stored markers as they are
    await sw.SetupWizardView(ctx)._navigate(make_inter(make_guild()), -1)
    assert store.drafts[GUILD].step == STEP["dj_applications"]
    assert store.drafts[GUILD].data[sw.STEPS_V5_MARKER] is True


@pytest.mark.asyncio
async def test_activation_persists_the_booking_rules(store):
    ctx = make_ctx()
    await _activate(store, ctx, {**FULL, **STORED_RULE_DATA, "slot_limit_max": 7})
    assert store.config[(GUILD, "bot_active")] == "true"
    assert _rule_config(store) == {"slot_limit_enabled": "false", "slot_limit_max": "7",
                                   "cancel_cutoff_enabled": "true",
                                   "cancel_cutoff_minutes": "0"}


@pytest.mark.asyncio
async def test_save_persists_the_booking_rules(store):
    ctx = make_ctx()
    store.config.update(STORED_RULES)
    inter = await _save(store, ctx, {**DEFAULT_RULE_DATA, "cancel_cutoff_minutes": 30})
    assert last_content(inter).startswith("Settings saved.")
    assert _rule_config(store) == {"slot_limit_enabled": "true", "slot_limit_max": "2",
                                   "cancel_cutoff_enabled": "true",
                                   "cancel_cutoff_minutes": "30"}


def test_booking_rules_texts_have_no_em_dash():
    from bot.policy import DEFAULT_RULES, BookingRules

    for rules in (DEFAULT_RULES, BookingRules(False, 3, False, 0)):
        assert "—" not in texts.setup_booking_rules_step(19, 19, rules)


# ---------- announcement channel step ----------

ANN = STEP.get("announcement_channel", -1)
ANN_CH = 902
ANN_KEY = "announcement_channel"


def ann_guild(**kwargs):
    return make_guild(channel_ids=(100, 200, ANN_CH, 903), **kwargs)


def test_announcement_step_sits_between_management_and_booking_rules():
    index = sw.STEPS.index("announcement_channel")
    assert sw.STEPS[index - 1] == "management_channel"
    assert sw.STEPS[index + 1] == "posters"
    assert (sw.ID_ANN_CHANNEL, sw.ID_ANN_CLEAR) == ("setup:ann_channel", "setup:ann_clear")
    assert sw.step_number("announcement_channel") == 18


@pytest.mark.asyncio
async def test_announcement_layout_and_registered_views_carry_every_control():
    layout = sw._layout(SetupDraft(0, 0, 0, ANN, {}))
    assert set(layout.visible) == {sw.ID_ANN_CHANNEL, sw.ID_ANN_CLEAR, sw.ID_BACK, sw.ID_NEXT}
    registered = set()
    for view in sw.registered_views(make_ctx()):
        registered |= ids(view)
    assert {sw.ID_ANN_CHANNEL, sw.ID_ANN_CLEAR} <= registered


@pytest.mark.asyncio
async def test_announcement_step_without_channel_allows_next(store):
    ctx = make_ctx()
    seed(store, ANN, dict(FULL))
    step = await sw.render_step(ctx, ann_guild(), store.drafts[GUILD])
    view = sw.SetupWizardView(ctx, step)
    assert ids(view) == {sw.ID_ANN_CHANNEL, sw.ID_ANN_CLEAR, sw.ID_BACK, sw.ID_NEXT}
    assert not disabled_next(view)
    assert f"Step {ANN + 1} of {sw.total_steps()}" in step.content
    assert "Announcement channel" in step.content
    assert "turns" in step.content


@pytest.mark.asyncio
async def test_announcement_choose_and_clear_update_the_draft(store):
    ctx = make_ctx()
    guild = ann_guild()
    seed(store, ANN, dict(FULL))
    wizard = sw.SetupWizardView(ctx)
    inter = make_inter(guild, values=[str(ANN_CH)])
    await wizard._choose_channel(inter, ANN_KEY)
    assert store.drafts[GUILD].data[ANN_KEY] == ANN_CH
    assert not disabled_next(last_view(inter))
    await wizard.on_ann_clear(make_inter(guild))
    assert ANN_KEY not in store.drafts[GUILD].data


@pytest.mark.asyncio
async def test_announcement_channel_without_permissions_shows_the_channel_check(store):
    ctx = make_ctx()
    guild = ann_guild()
    seed(store, ANN, {**FULL, ANN_KEY: 999})  # not in the guild
    ann_step = await sw.render_step(ctx, guild, store.drafts[GUILD])
    seed(store, STEP["dj_channel"], {**FULL, "dj_channel": 999})
    dj_step = await sw.render_step(ctx, guild, store.drafts[GUILD])
    assert sw.SetupWizardView(ctx, ann_step) and ann_step.next_disabled
    check = sw._channel_check(guild, 999)[2]
    assert check in ann_step.content and check in dj_step.content


@pytest.mark.asyncio
async def test_prefill_reads_the_announcement_channel(store):
    store.config[(GUILD, ANN_KEY)] = str(ANN_CH)
    data = await sw.prefilled_data(MagicMock(), GUILD)
    assert data[ANN_KEY] == ANN_CH
    assert data[sw.STEPS_V6_MARKER] is True
    store.config[(GUILD, ANN_KEY)] = "junk"
    data = await sw.prefilled_data(MagicMock(), GUILD)
    assert ANN_KEY not in data


@pytest.mark.asyncio
async def test_write_all_stores_and_deletes_the_announcement_channel(store):
    await sw._write_all(MagicMock(), GUILD, {**FULL, ANN_KEY: ANN_CH})
    assert store.config[(GUILD, ANN_KEY)] == str(ANN_CH)
    await sw._write_all(MagicMock(), GUILD, dict(FULL))
    assert (GUILD, ANN_KEY) not in store.config
    assert (ANN_KEY, None) in store.writes


@pytest.mark.asyncio
async def test_summary_lists_announcement_channel_and_switches(store, monkeypatch):
    from bot.services.announcement_settings import AnnouncementSettings

    def settings(general, start):
        return AnnouncementSettings(None, general, start, "", "", None)

    async def load(general, start):
        async def fake(db, guild_id):
            return settings(general, start)

        monkeypatch.setattr(sw.announcement_settings, "load_settings", fake)
        return await sw.summary_lines(make_ctx(), make_guild(), {**FULL, ANN_KEY: ANN_CH}, GUILD)

    lines = await load(True, False)
    assert f"Announcement channel: <#{ANN_CH}>" in lines
    assert "General announcements: on" in lines
    assert "Event start announcements: off" in lines
    lines = await load(False, True)
    assert "General announcements: off" in lines
    assert "Event start announcements: on" in lines
    lines = await sw.summary_lines(make_ctx(), make_guild(), dict(FULL), GUILD)
    assert "Announcement channel: not set" in lines


@pytest.mark.asyncio
async def test_summary_survives_a_failing_settings_read(store, monkeypatch):
    async def boom(db, guild_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(sw.announcement_settings, "load_settings", boom)
    lines = await sw.summary_lines(make_ctx(), make_guild(), dict(FULL), GUILD)
    assert "General announcements: off" in lines
    assert "Event start announcements: off" in lines


def test_drafts_before_the_announcement_step_shift_past_it():
    base = {sw.DRAFT_MARKER: True, sw.STEPS_MARKER: True, sw.STEPS_V4_MARKER: True,
            sw.STEPS_V5_MARKER: True}
    booking = SetupDraft(1, 2, 3, 17, dict(base))
    summary = SetupDraft(1, 2, 3, 18, dict(base))
    mgmt = SetupDraft(1, 2, 3, 16, dict(base))
    for draft in (booking, summary, mgmt):
        sw.migrate_legacy_draft(draft)
        assert draft.data[sw.STEPS_V6_MARKER] is True
    assert booking.step == STEP["booking_rules"]
    assert summary.step == STEP["summary"]
    assert mgmt.step == STEP["management_channel"]
    again = SetupDraft(1, 2, 3, STEP["booking_rules"], dict(booking.data))
    sw.migrate_legacy_draft(again)
    assert again.step == STEP["booking_rules"]


@pytest.mark.asyncio
async def test_announcement_picker_offers_discord_announcement_channels(store):
    import disnake

    ctx = make_ctx()
    seed(store, ANN, dict(FULL))
    step = await sw.render_step(ctx, ann_guild(), store.drafts[GUILD])
    view = sw.SetupWizardView(ctx, step)
    picker = next(c for c in view.children if c.custom_id == sw.ID_ANN_CHANNEL)
    assert set(picker.channel_types) == {disnake.ChannelType.text, disnake.ChannelType.news}
    registered = [
        c for v in sw.registered_views(ctx) for c in v.children
        if c.custom_id == sw.ID_ANN_CHANNEL
    ]
    assert registered
    assert all(disnake.ChannelType.news in c.channel_types for c in registered)


# ---------- poster step ----------

POSTERS = STEP.get("posters", -1)
POSTER_CH = 904
MGMT_CHANNEL = 901


def poster_guild(**kwargs):
    return make_guild(channel_ids=(100, 200, POSTER_CH, MGMT_CHANNEL), **kwargs)


def test_poster_step_sits_between_announcement_and_booking_rules():
    index = sw.STEPS.index("posters")
    assert sw.STEPS[index - 1] == "announcement_channel"
    assert sw.STEPS[index + 1] == "booking_rules"
    assert sw.STEPS[-1] == "summary"
    assert (sw.ID_POSTER_TOGGLE, sw.ID_POSTER_CHANNEL, sw.ID_POSTER_CLEAR) == (
        "setup:poster_toggle", "setup:poster_channel", "setup:poster_clear",
    )
    assert sw.step_number("posters") == 19


@pytest.mark.asyncio
async def test_poster_layout_and_registered_views_carry_every_control():
    wanted = {
        sw.ID_POSTER_TOGGLE, sw.ID_POSTER_CHANNEL, sw.ID_POSTER_CLEAR, sw.ID_BACK, sw.ID_NEXT,
    }
    assert set(sw._layout(SetupDraft(0, 0, 0, POSTERS, {})).visible) == wanted
    registered = set()
    for view in sw.registered_views(make_ctx()):
        registered |= ids(view)
    assert {sw.ID_POSTER_TOGGLE, sw.ID_POSTER_CHANNEL, sw.ID_POSTER_CLEAR} <= registered


def test_drafts_before_the_poster_step_shift_past_it():
    base = {sw.DRAFT_MARKER: True, sw.STEPS_MARKER: True, sw.STEPS_V4_MARKER: True,
            sw.STEPS_V5_MARKER: True, sw.STEPS_V6_MARKER: True}
    ann = SetupDraft(1, 2, 3, STEP["announcement_channel"], dict(base))
    booking = SetupDraft(1, 2, 3, 18, dict(base))
    summary = SetupDraft(1, 2, 3, 19, dict(base))
    for draft in (ann, booking, summary):
        sw.migrate_legacy_draft(draft)
        assert draft.data[sw.STEPS_V7_MARKER] is True
    assert ann.step == STEP["announcement_channel"]
    assert booking.step == STEP["booking_rules"]
    assert summary.step == STEP["summary"]
    again = SetupDraft(1, 2, 3, STEP["booking_rules"], dict(booking.data))
    sw.migrate_legacy_draft(again)
    assert again.step == STEP["booking_rules"]


@pytest.mark.asyncio
async def test_poster_step_lists_what_is_missing_and_next_stays_enabled(store):
    ctx = make_ctx()
    ctx.poster_intent = False
    seed(store, POSTERS, {**FULL, "poster_enabled": True})
    step = await sw.render_step(ctx, poster_guild(), store.drafts[GUILD])
    view = sw.SetupWizardView(ctx, step)
    assert ids(view) == {
        sw.ID_POSTER_TOGGLE, sw.ID_POSTER_CHANNEL, sw.ID_POSTER_CLEAR, sw.ID_BACK, sw.ID_NEXT,
    }
    assert not disabled_next(view)
    assert f"Step {POSTERS + 1} of {sw.total_steps()}" in step.content
    assert texts.POSTER_MISSING_MANAGEMENT_CHANNEL in step.content
    assert texts.POSTER_MISSING_CHANNEL in step.content
    assert texts.POSTER_MISSING_INTENT in step.content
    assert step.toggle_label == "Posters: on"
    assert "—" not in step.content


@pytest.mark.asyncio
async def test_poster_step_with_everything_in_place_reports_it(store):
    ctx = make_ctx()
    ctx.poster_intent = True
    perms = {
        "view_channel": True, "read_message_history": True, "send_messages": True,
        "embed_links": True, "attach_files": True,
    }
    seed(store, POSTERS, {
        **FULL, "poster_enabled": False, "poster_channel": POSTER_CH,
        sw.MGMT_KEY: MGMT_CHANNEL,
    })
    step = await sw.render_step(ctx, poster_guild(perms=perms), store.drafts[GUILD])
    assert step.toggle_label == "Posters: off"
    assert step.defaults == {sw.ID_POSTER_CHANNEL: POSTER_CH}
    assert texts.POSTER_ALL_MET in step.content


@pytest.mark.asyncio
async def test_poster_picker_offers_text_and_news_channels(store):
    import disnake

    ctx = make_ctx()
    seed(store, POSTERS, dict(FULL))
    step = await sw.render_step(ctx, poster_guild(), store.drafts[GUILD])
    picker = next(c for c in sw.SetupWizardView(ctx, step).children
                  if c.custom_id == sw.ID_POSTER_CHANNEL)
    assert set(picker.channel_types) == {disnake.ChannelType.text, disnake.ChannelType.news}


@pytest.mark.asyncio
async def test_poster_toggle_choose_and_clear_update_the_draft(store):
    ctx = make_ctx()
    guild = poster_guild()
    seed(store, POSTERS, dict(FULL))
    wizard = sw.SetupWizardView(ctx)
    await wizard.on_poster_toggle(make_inter(guild))
    assert store.drafts[GUILD].data["poster_enabled"] is True
    await wizard.on_poster_toggle(make_inter(guild))
    assert store.drafts[GUILD].data["poster_enabled"] is False
    inter = make_inter(guild, values=[str(POSTER_CH)])
    await wizard._choose_channel(inter, "poster_channel")
    assert store.drafts[GUILD].data["poster_channel"] == POSTER_CH
    assert not disabled_next(last_view(inter))
    await wizard.on_poster_clear(make_inter(guild))
    assert "poster_channel" not in store.drafts[GUILD].data


@pytest.mark.asyncio
async def test_prefill_reads_the_poster_settings(store):
    store.config[(GUILD, "poster_enabled")] = "true"
    store.config[(GUILD, "poster_channel")] = str(POSTER_CH)
    data = await sw.prefilled_data(MagicMock(), GUILD)
    assert data["poster_enabled"] is True
    assert data["poster_channel"] == POSTER_CH
    assert data[sw.STEPS_V7_MARKER] is True
    store.config[(GUILD, "poster_channel")] = "junk"
    del store.config[(GUILD, "poster_enabled")]
    data = await sw.prefilled_data(MagicMock(), GUILD)
    assert data["poster_enabled"] is False
    assert "poster_channel" not in data


@pytest.mark.asyncio
async def test_an_older_draft_gets_the_stored_poster_settings(store):
    store.config[(GUILD, "poster_enabled")] = "true"
    store.config[(GUILD, "poster_channel")] = str(POSTER_CH)
    seed(store, STEP["booking_rules"], dict(FULL), legacy=True)
    draft = await sw._load_draft(MagicMock(), GUILD)
    assert draft.data["poster_enabled"] is True
    assert draft.data["poster_channel"] == POSTER_CH


@pytest.mark.asyncio
async def test_write_all_stores_the_poster_settings(store):
    await sw._write_all(
        MagicMock(), GUILD, {**FULL, "poster_enabled": True, "poster_channel": POSTER_CH}
    )
    assert store.config[(GUILD, "poster_enabled")] == "true"
    assert store.config[(GUILD, "poster_channel")] == str(POSTER_CH)
    await sw._write_all(MagicMock(), GUILD, {**FULL, "poster_enabled": False})
    assert store.config[(GUILD, "poster_enabled")] == "false"
    assert (GUILD, "poster_channel") not in store.config


@pytest.mark.asyncio
async def test_activation_stores_the_poster_settings_and_starts_the_scan(store):
    ctx = make_ctx()
    ctx.poster_service = MagicMock()
    seed(store, SUMMARY, {**FULL, "poster_enabled": True, "poster_channel": POSTER_CH})
    inter = make_inter(make_guild())
    cog = MagicMock()
    cog._try_scan = AsyncMock()
    inter.bot.get_cog = MagicMock(return_value=cog)
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(return_value=0)):
        await sw.activate_from_draft(ctx, inter)
    assert store.config[(GUILD, "poster_enabled")] == "true"
    assert store.config[(GUILD, "poster_channel")] == str(POSTER_CH)
    inter.bot.get_cog.assert_called_with("PosterCog")
    cog._try_scan.assert_awaited_once_with(force=True)
    ctx.poster_service.notify_changed.assert_called_once()


@pytest.mark.asyncio
async def test_save_scans_only_when_the_poster_settings_changed(store):
    ctx = make_ctx()
    ctx.poster_service = MagicMock()
    data = {**FULL, "rerun": True, "poster_enabled": True, "poster_channel": POSTER_CH,
            "orig_poster_enabled": True, "orig_poster_channel": POSTER_CH}
    seed(store, SUMMARY, data)
    inter = make_inter(make_guild())
    cog = MagicMock()
    cog._try_scan = AsyncMock()
    inter.bot.get_cog = MagicMock(return_value=cog)
    await sw.save_from_draft(ctx, inter)
    cog._try_scan.assert_not_awaited()
    ctx.poster_service.notify_changed.assert_not_called()
    seed(store, SUMMARY, {**data, "poster_channel": 905})
    inter = make_inter(make_guild())
    inter.bot.get_cog = MagicMock(return_value=cog)
    await sw.save_from_draft(ctx, inter)
    cog._try_scan.assert_awaited_once_with(force=True)
    ctx.poster_service.notify_changed.assert_called_once()


@pytest.mark.asyncio
async def test_a_failing_scan_start_does_not_break_the_activation(store):
    ctx = make_ctx()
    seed(store, SUMMARY, {**FULL, "poster_enabled": True, "poster_channel": POSTER_CH})
    inter = make_inter(make_guild())
    inter.bot.get_cog = MagicMock(side_effect=RuntimeError("boom"))
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(return_value=0)):
        await sw.activate_from_draft(ctx, inter)
    assert "RaveBot is active" in last_content(inter)


@pytest.mark.asyncio
async def test_summary_lists_the_poster_settings(store):
    ctx = make_ctx()
    lines = await sw.summary_lines(
        ctx, make_guild(), {**FULL, "poster_enabled": True, "poster_channel": POSTER_CH}, GUILD
    )
    assert "Event posters: on" in lines
    assert f"Poster image channel: <#{POSTER_CH}>" in lines
    lines = await sw.summary_lines(ctx, make_guild(), dict(FULL), GUILD)
    assert "Event posters: off" in lines
    assert "Poster image channel: not set" in lines


@pytest.mark.asyncio
async def test_an_older_draft_remembers_the_stored_poster_state_as_original(store):
    store.config[(GUILD, "poster_enabled")] = "true"
    store.config[(GUILD, "poster_channel")] = str(POSTER_CH)
    seed(store, STEP["booking_rules"], dict(FULL), legacy=True)
    draft = await sw._load_draft(MagicMock(), GUILD)
    assert draft.data["orig_poster_enabled"] is True
    assert draft.data["orig_poster_channel"] == POSTER_CH


# ---------- Discord events step ----------

DEVENTS = STEP.get("discord_events", -1)


def devents_guild(*, manage=False, create=False):
    guild = make_guild()
    guild.me.guild_permissions = SimpleNamespace(
        manage_roles=True, manage_events=manage, create_events=create
    )
    return guild


def test_discord_events_step_sits_right_before_summary():
    assert sw.STEPS[-3:] == ["discord_events", "dj_applications", "summary"]
    assert sw.ID_DEVENTS_TOGGLE == "setup:devents_toggle"
    assert sw.DISCORD_EVENTS_KEY == "discord_events_enabled"
    assert sw.step_number("discord_events") == sw.total_steps() - 1 == 21


@pytest.mark.asyncio
async def test_discord_events_layout_and_registered_views_carry_every_control():
    wanted = {sw.ID_DEVENTS_TOGGLE, sw.ID_BACK, sw.ID_NEXT}
    assert set(sw._layout(SetupDraft(0, 0, 0, DEVENTS, {})).visible) == wanted
    registered = set()
    for view in sw.registered_views(make_ctx()):
        registered |= ids(view)
    assert sw.ID_DEVENTS_TOGGLE in registered


def test_drafts_before_the_discord_events_step_move_past_it():
    base = {sw.DRAFT_MARKER: True, sw.STEPS_MARKER: True, sw.STEPS_V4_MARKER: True,
            sw.STEPS_V5_MARKER: True, sw.STEPS_V6_MARKER: True, sw.STEPS_V7_MARKER: True}
    booking = SetupDraft(1, 2, 3, STEP["booking_rules"], dict(base))
    old_summary = SetupDraft(1, 2, 3, 20, dict(base))
    legacy = SetupDraft(1, 2, 3, 6, {"rerun": True})
    for draft in (booking, old_summary, legacy):
        sw.migrate_legacy_draft(draft)
        assert draft.data[sw.STEPS_V8_MARKER] is True
    assert booking.step == STEP["booking_rules"]
    assert old_summary.step == STEP["summary"]
    assert legacy.step == STEP["summary"]
    again = SetupDraft(1, 2, 3, DEVENTS, dict(old_summary.data))
    sw.migrate_legacy_draft(again)
    assert again.step == DEVENTS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("manage", "create", "ok"),
    [(False, False, False), (True, False, True), (False, True, True)],
)
async def test_discord_events_step_shows_permission_and_hint(store, manage, create, ok):
    seed(store, DEVENTS, {**FULL, "discord_events_enabled": True})
    guild = devents_guild(manage=manage, create=create)
    step = await sw.render_step(make_ctx(), guild, store.drafts[GUILD])
    assert f"Step {DEVENTS + 1} of {sw.total_steps()}: Discord events" in step.content
    assert "Discord events: on" in step.content
    assert ("Permission: missing" in step.content) is (not ok)
    assert ('"Create Events" or "Manage Events"' in step.content) is (not ok)
    assert step.toggle_label == "Discord events: on"
    assert step.visible == [sw.ID_DEVENTS_TOGGLE, sw.ID_BACK, sw.ID_NEXT]
    assert not step.next_disabled


@pytest.mark.asyncio
async def test_discord_events_toggle_flips_the_draft(store):
    seed(store, DEVENTS, dict(FULL))
    wizard = sw.SetupWizardView(make_ctx())
    await wizard.on_devents_toggle(make_inter(devents_guild()))
    assert store.drafts[GUILD].data["discord_events_enabled"] is True
    await wizard.on_devents_toggle(make_inter(devents_guild()))
    assert store.drafts[GUILD].data["discord_events_enabled"] is False


@pytest.mark.asyncio
async def test_summary_lists_the_discord_events_switch(store):
    lines = await sw.summary_lines(
        make_ctx(), make_guild(), {**FULL, "discord_events_enabled": True}, GUILD
    )
    assert "Discord events: on" in lines
    lines = await sw.summary_lines(make_ctx(), make_guild(), dict(FULL), GUILD)
    assert "Discord events: off" in lines


@pytest.mark.asyncio
async def test_prefill_reads_the_discord_events_switch(store):
    store.config[(GUILD, "discord_events_enabled")] = "true"
    data = await sw.prefilled_data(MagicMock(), GUILD)
    assert data["discord_events_enabled"] is True
    assert data[sw.STEPS_V8_MARKER] is True
    del store.config[(GUILD, "discord_events_enabled")]
    data = await sw.prefilled_data(MagicMock(), GUILD)
    assert data["discord_events_enabled"] is False


@pytest.mark.asyncio
async def test_an_older_draft_gets_the_stored_discord_events_switch(store):
    store.config[(GUILD, "discord_events_enabled")] = "true"
    seed(store, STEP["booking_rules"], dict(FULL), legacy=True)
    draft = await sw._load_draft(MagicMock(), GUILD)
    assert draft.data["discord_events_enabled"] is True
    seed(store, STEP["booking_rules"], {**FULL, sw.STEPS_V8_MARKER: True}, legacy=True)
    draft = await sw._load_draft(MagicMock(), GUILD)
    assert "discord_events_enabled" not in draft.data


@pytest.mark.asyncio
async def test_write_all_stores_the_discord_events_switch(store):
    await sw._write_all(MagicMock(), GUILD, {**FULL, "discord_events_enabled": True})
    assert store.config[(GUILD, "discord_events_enabled")] == "true"
    await sw._write_all(MagicMock(), GUILD, dict(FULL))
    assert store.config[(GUILD, "discord_events_enabled")] == "false"


# ---------- DJ applications step ----------

DJA = STEP["dj_applications"]
DJA_CH = 777


def test_dj_applications_step_sits_between_discord_events_and_summary():
    assert sw.STEPS[-3:] == ["discord_events", "dj_applications", "summary"]
    assert sw.STEPS_V9_MARKER == "steps_v9"
    assert sw.ID_DJA_TOGGLE == "setup:dja_toggle"
    assert sw.ID_DJA_CHANNEL == "setup:dja_channel"
    assert sw.ID_DJA_CLEAR == "setup:dja_clear"
    assert sw.ID_DJA_REVIEW_TOGGLE == "setup:dja_review_toggle"
    assert (sw.DJA_ENABLED_KEY, sw.DJA_CHANNEL_KEY, sw.DJA_REVIEW_KEY) == (
        "dj_apply_enabled", "dj_apply_channel", "dj_apply_review"
    )
    assert sw.step_number("dj_applications") == sw.total_steps() == 22


@pytest.mark.asyncio
async def test_dj_applications_layout_and_registered_views_carry_every_control():
    wanted = [
        sw.ID_DJA_TOGGLE, sw.ID_DJA_CHANNEL, sw.ID_DJA_CLEAR, sw.ID_DJA_REVIEW_TOGGLE,
        sw.ID_BACK, sw.ID_NEXT,
    ]
    assert sw._layout(SetupDraft(0, 0, 0, DJA, {})).visible == wanted
    registered = set()
    for view in sw.registered_views(make_ctx()):
        registered |= ids(view)
    assert set(wanted) <= registered


def test_drafts_before_the_dj_applications_step_move_past_it():
    base = {sw.DRAFT_MARKER: True, sw.STEPS_MARKER: True, sw.STEPS_V4_MARKER: True,
            sw.STEPS_V5_MARKER: True, sw.STEPS_V6_MARKER: True, sw.STEPS_V7_MARKER: True,
            sw.STEPS_V8_MARKER: True}
    devents = SetupDraft(1, 2, 3, STEP["discord_events"], dict(base))
    old_summary = SetupDraft(1, 2, 3, STEP["dj_applications"], dict(base))  # old index 21
    legacy = SetupDraft(1, 2, 3, 6, {"rerun": True})
    for draft in (devents, old_summary, legacy):
        sw.migrate_legacy_draft(draft)
        assert draft.data[sw.STEPS_V9_MARKER] is True
    assert devents.step == STEP["discord_events"]
    assert old_summary.step == STEP["summary"]
    assert legacy.step == STEP["summary"]
    again = SetupDraft(1, 2, 3, DJA, dict(old_summary.data))
    sw.migrate_legacy_draft(again)
    assert again.step == DJA


@pytest.mark.asyncio
async def test_dj_applications_step_shows_state_and_warns_about_missing_settings(store):
    seed(store, DJA, {**FULL, "dj_apply_enabled": True})
    step = await sw.render_step(make_ctx(), make_guild(), store.drafts[GUILD])
    assert f"Step {DJA + 1} of {sw.total_steps()}: DJ applications" in step.content
    assert "DJ applications: on" in step.content
    assert "Require admin review: on" in step.content
    assert "Application channel: not set" in step.content
    assert "Still missing" in step.content
    assert "the application channel" in step.content
    assert "the DJ management channel" in step.content
    assert "refuse" in step.content
    assert step.toggle_label == "DJ applications: on"
    assert step.second_toggle_label == "Require admin review: on"
    assert step.visible == [
        sw.ID_DJA_TOGGLE, sw.ID_DJA_CHANNEL, sw.ID_DJA_CLEAR, sw.ID_DJA_REVIEW_TOGGLE,
        sw.ID_BACK, sw.ID_NEXT,
    ]
    assert not step.next_disabled


@pytest.mark.asyncio
async def test_dj_applications_step_has_no_warning_when_complete_or_off(store):
    full = {**FULL, "dj_apply_enabled": True, "dj_apply_channel": DJA_CH,
            "dj_apply_review": False}
    seed(store, DJA, full)
    step = await sw.render_step(make_ctx(), make_guild(), store.drafts[GUILD])
    assert "Still missing" not in step.content
    assert f"<#{DJA_CH}>" in step.content
    assert step.defaults == {sw.ID_DJA_CHANNEL: DJA_CH}
    seed(store, DJA, dict(FULL))
    step = await sw.render_step(make_ctx(), make_guild(), store.drafts[GUILD])
    assert "DJ applications: off" in step.content
    assert "Still missing" not in step.content


@pytest.mark.asyncio
async def test_dj_applications_toggles_and_clear_change_the_draft(store):
    seed(store, DJA, {**FULL, "dj_apply_channel": DJA_CH})
    wizard = sw.SetupWizardView(make_ctx())
    await wizard.on_dja_toggle(make_inter(make_guild()))
    assert store.drafts[GUILD].data["dj_apply_enabled"] is True
    await wizard.on_dja_toggle(make_inter(make_guild()))
    assert store.drafts[GUILD].data["dj_apply_enabled"] is False
    await wizard.on_dja_review_toggle(make_inter(make_guild()))
    assert store.drafts[GUILD].data["dj_apply_review"] is False
    await wizard.on_dja_review_toggle(make_inter(make_guild()))
    assert store.drafts[GUILD].data["dj_apply_review"] is True
    await wizard.on_dja_clear(make_inter(make_guild()))
    assert "dj_apply_channel" not in store.drafts[GUILD].data


@pytest.mark.asyncio
async def test_summary_lists_the_dj_applications_line(store):
    lines = await sw.summary_lines(make_ctx(), make_guild(), dict(FULL), GUILD)
    assert "DJ applications: off" in lines
    full = {**FULL, "dj_apply_enabled": True, "dj_apply_channel": DJA_CH, "dj_apply_review": False}
    lines = await sw.summary_lines(make_ctx(), make_guild(), full, GUILD)
    assert f"DJ applications: on, channel <#{DJA_CH}>, no admin review" in lines
    lines = await sw.summary_lines(
        make_ctx(), make_guild(), {**FULL, "dj_apply_enabled": True}, GUILD
    )
    assert any(
        line.startswith("DJ applications: stays off") and "the application channel" in line
        for line in lines
    )


@pytest.mark.asyncio
async def test_prefill_reads_the_dj_application_settings(store):
    data = await sw.prefilled_data(MagicMock(), GUILD)
    assert data["dj_apply_enabled"] is False
    assert data["dj_apply_review"] is True
    assert "dj_apply_channel" not in data
    assert data[sw.STEPS_V9_MARKER] is True
    store.config[(GUILD, "dj_apply_enabled")] = "true"
    store.config[(GUILD, "dj_apply_channel")] = str(DJA_CH)
    store.config[(GUILD, "dj_apply_review")] = "false"
    data = await sw.prefilled_data(MagicMock(), GUILD)
    assert data["dj_apply_enabled"] is True
    assert data["dj_apply_channel"] == DJA_CH
    assert data["dj_apply_review"] is False


@pytest.mark.asyncio
async def test_an_older_draft_gets_the_stored_dj_application_settings(store):
    store.config[(GUILD, "dj_apply_review")] = "false"
    seed(store, STEP["booking_rules"], {**FULL, sw.STEPS_V8_MARKER: True}, legacy=True)
    draft = await sw._load_draft(MagicMock(), GUILD)
    assert draft.data["dj_apply_review"] is False
    seed(
        store, STEP["booking_rules"],
        {**FULL, sw.STEPS_V8_MARKER: True, sw.STEPS_V9_MARKER: True}, legacy=True,
    )
    draft = await sw._load_draft(MagicMock(), GUILD)
    assert "dj_apply_review" not in draft.data


COMPLETE_DJA = {**FULL, "dj_apply_enabled": True, "dj_apply_channel": DJA_CH,
                "dj_apply_review": False}


@pytest.mark.asyncio
async def test_write_all_stores_the_dj_application_settings(store):
    await sw._write_all(MagicMock(), GUILD, dict(COMPLETE_DJA))
    assert store.config[(GUILD, "dj_apply_enabled")] == "true"
    assert store.config[(GUILD, "dj_apply_channel")] == str(DJA_CH)
    assert store.config[(GUILD, "dj_apply_review")] == "false"
    await sw._write_all(MagicMock(), GUILD, dict(FULL))
    assert store.config[(GUILD, "dj_apply_enabled")] == "false"
    assert (GUILD, "dj_apply_channel") not in store.config
    assert store.config[(GUILD, "dj_apply_review")] == "true"


@pytest.mark.asyncio
async def test_write_all_stores_the_feature_off_when_a_required_setting_is_missing(store):
    # review on and no management channel: the feature cannot be on
    await sw._write_all(
        MagicMock(), GUILD, {**COMPLETE_DJA, "dj_apply_review": True}
    )
    assert store.config[(GUILD, "dj_apply_enabled")] == "false"
    await sw._write_all(
        MagicMock(), GUILD, {**COMPLETE_DJA, "dj_apply_review": True, sw.MGMT_KEY: MGMT_CH}
    )
    assert store.config[(GUILD, "dj_apply_enabled")] == "true"
    data = {k: v for k, v in COMPLETE_DJA.items() if k != "dj_role_id"}
    await sw._write_all(MagicMock(), GUILD, {**data, "dj_role_id": None})
    assert store.config[(GUILD, "dj_apply_enabled")] == "false"


@pytest.mark.asyncio
async def test_activate_syncs_the_apply_message_and_says_when_the_feature_stays_off(store):
    ctx = make_ctx()
    ctx.dj_application_service = MagicMock()
    ctx.dj_application_service.sync_apply_message = AsyncMock()
    ctx.dj_application_service.reconcile = AsyncMock()
    seed(store, SUMMARY, {**FULL, "dj_apply_enabled": True})
    inter = make_inter(make_guild())
    with patch("bot.ui.setup_wizard.replenish_events", AsyncMock(return_value=0)):
        await sw.activate_from_draft(ctx, inter)
    ctx.dj_application_service.sync_apply_message.assert_awaited_once()
    ctx.dj_application_service.reconcile.assert_awaited_once()
    assert store.config[(GUILD, "dj_apply_enabled")] == "false"
    assert "DJ applications stay off" in last_content(inter)


@pytest.mark.asyncio
async def test_save_syncs_and_a_failing_sync_does_not_fail_the_save(store):
    ctx = make_ctx()
    ctx.dj_application_service = MagicMock()
    ctx.dj_application_service.sync_apply_message = AsyncMock(side_effect=RuntimeError("x"))
    ctx.dj_application_service.reconcile = AsyncMock()
    seed(store, SUMMARY, {**COMPLETE_DJA, "rerun": True})
    inter = make_inter(make_guild())
    await sw.save_from_draft(ctx, inter)
    assert store.config[(GUILD, "dj_apply_enabled")] == "true"
    ctx.dj_application_service.sync_apply_message.assert_awaited_once()
    ctx.dj_application_service.reconcile.assert_awaited_once()
    assert last_content(inter) == texts.SETUP_SAVED


# --- admin history (task 5) ---------------------------------------------------------


def _recorded(ctx):
    ctx.record_history = AsyncMock()
    return ctx.record_history


async def _saved_once(store):
    """A stored state equal to the draft FULL, so the next save starts from it."""
    ctx = make_ctx()
    store.config[(GUILD, "bot_active")] = "true"
    await _save(store, ctx, {})
    return ctx


@pytest.mark.asyncio
async def test_save_records_one_entry_with_the_changed_settings(store):
    await _saved_once(store)
    ctx = make_ctx()
    rec = _recorded(ctx)
    await _save(store, ctx, {"slots_per_event": 4, MGMT_KEY: 901, "timezone": "America/New_York"})
    rec.assert_awaited_once()
    actor, action, summary = rec.await_args.args
    assert (actor.kind, actor.user_id, action) == ("admin", ADMIN, "setup")
    assert summary == (
        "changed 3 setting(s) in the setup wizard: slots per event, time zone, management channel"
    )
    assert rec.await_args.kwargs == {"count": 3}


@pytest.mark.asyncio
async def test_save_without_changes_records_nothing(store):
    await _saved_once(store)
    ctx = make_ctx()
    rec = _recorded(ctx)
    await _save(store, ctx, {})
    rec.assert_not_awaited()


@pytest.mark.asyncio
async def test_save_that_fails_or_is_refused_records_nothing(store):
    await _saved_once(store)
    ctx = make_ctx()
    rec = _recorded(ctx)
    with patch("bot.ui.setup_wizard._write_all", AsyncMock(side_effect=RuntimeError("db"))):
        await _save(store, ctx, {"slots_per_event": 5})
    ctx.maintenance = "restoring"
    await _save(store, ctx, {"slots_per_event": 5})
    rec.assert_not_awaited()


@pytest.mark.asyncio
async def test_activation_records_one_entry_naming_what_was_set(store):
    ctx = make_ctx()
    rec = _recorded(ctx)
    await _activate(store, ctx, {**FULL, MGMT_KEY: MGMT_CH})
    rec.assert_awaited_once()
    actor, action, summary = rec.await_args.args
    assert (actor.user_id, action) == (ADMIN, "setup")
    count = rec.await_args.kwargs["count"]
    assert count >= 5
    assert summary.startswith(f"changed {count} setting(s) in the setup wizard: ")
    assert "DJ channel" in summary and "management channel" in summary


@pytest.mark.asyncio
async def test_activation_refused_records_nothing(store):
    ctx = make_ctx()
    rec = _recorded(ctx)
    await _activate(store, ctx, {"dj_channel": 100})  # a required value is missing
    rec.assert_not_awaited()




@pytest.mark.parametrize("key, label", [("start_time", "Custom time"), ("slot_length", "Other")])
async def test_only_the_start_time_step_names_its_button_custom_time(store, key, label):
    ctx = make_ctx()
    seed(store, STEP[key], dict(FULL))
    step = await sw.render_step(ctx, make_guild(), store.drafts[GUILD])

    view = sw.SetupWizardView(ctx, step)
    assert _button(view, sw.ID_OTHER).label == label
    assert f"press {label}" in step.content
