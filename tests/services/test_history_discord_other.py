"""History entries for the Discord setup, schedule, poster, announcement, admin and review
actions (task 5).

A successful run records once through ``ctx.record_history`` with the right action key,
actor, summary and values; a refusal, a failure or a run that changes nothing records nothing.
"""
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import disnake
import pytest

from bot.db.announcements import AnnouncementRule
from bot.services import activation, poster_settings
from bot.services.admin_management import AdminChange
from bot.services.announcement_settings import AnnouncementSettings
from bot.services.announcement_template import DEFAULT_TEMPLATES, GENERAL, START
from bot.services.history import Actor, Reply
from bot.services.poster_settings import PosterSettings
from bot.services.schedule import PendingChange, ScheduleDate
from bot.services.schedule_rules import Rule
from bot.ui import texts
from bot.ui.schedule_views import ApplyChangesView
from tests.notion.factories import make_event

pytestmark = pytest.mark.asyncio

ADMIN = Actor("admin", 1, "Admin Display")
DAY = datetime.date(2026, 12, 5)
T = datetime.time
CREATED = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)


def _author(uid: int = 1) -> MagicMock:
    author = MagicMock()
    author.id = uid
    author.display_name = "Admin Display"
    return author


def _inter(uid: int = 1) -> MagicMock:
    inter = MagicMock()
    inter.author = _author(uid)
    inter.guild_id = 111
    inter.guild = MagicMock()
    inter.response = AsyncMock()
    inter.response.is_done = MagicMock(return_value=False)
    inter.followup = MagicMock()
    inter.followup.send = AsyncMock()
    return inter


def _named_channel(cid: int, name: str) -> MagicMock:
    channel = MagicMock()
    channel.id = cid
    channel.name = name
    channel.mention = f"<#{cid}>"
    return channel


# --- schedule ------------------------------------------------------------------------


def _schedule_ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.is_admin = lambda uid: uid == 1
    ctx.can = lambda uid, key: uid == 1
    ctx.maintenance = None
    ctx.db = MagicMock()
    ctx.record_history = AsyncMock()
    service = MagicMock()
    service.pending_changes = AsyncMock(return_value=[])
    service.upcoming_dates = AsyncMock(
        return_value=[ScheduleDate(DAY, make_event(event_id=f"{DAY} Rave Night", date=DAY))]
    )
    service.add_rule = AsyncMock(
        side_effect=lambda g, r: Rule(4, r.field, r.value, r.every, r.anchor)
    )
    service.edit_rule = AsyncMock(side_effect=lambda g, r: r)
    service.remove_rule = AsyncMock(return_value=True)
    service.set_default = AsyncMock()
    ctx.schedule_service = service
    return ctx


def _schedule_cog(ctx):
    from bot.cogs.schedule_cog import ScheduleCog

    return ScheduleCog(ctx)


async def test_schedule_default_records_old_and_new() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    with patch(
        "bot.cogs.schedule_cog.db_rules.get_default", AsyncMock(side_effect=["House", "Techno"])
    ):
        await cog.schedule_default.callback(cog, _inter(), "genre", "Techno")
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "schedule default", "changed the default genre", old="House", new="Techno"
    )


async def test_schedule_default_set_from_nothing_and_cleared() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    with patch(
        "bot.cogs.schedule_cog.db_rules.get_default", AsyncMock(side_effect=[None, "Rooftop"])
    ):
        await cog.schedule_default.callback(cog, _inter(), "location", "Rooftop")
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "schedule default", "changed the default location", new="Rooftop"
    )


async def test_schedule_default_unchanged_or_invalid_records_nothing() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    with patch("bot.cogs.schedule_cog.db_rules.get_default", AsyncMock(return_value="House")):
        await cog.schedule_default.callback(cog, _inter(), "genre", "House")
    ctx.schedule_service.set_default = AsyncMock(side_effect=ValueError("too long"))
    with patch("bot.cogs.schedule_cog.db_rules.get_default", AsyncMock(return_value="House")):
        await cog.schedule_default.callback(cog, _inter(), "genre", "x" * 500)
    ctx.record_history.assert_not_awaited()


async def test_schedule_rule_add_records_the_rule() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    await cog.rule_add.callback(cog, _inter(), "location", "Club B", 2, DAY.isoformat())
    ctx.record_history.assert_awaited_once_with(
        ADMIN,
        "schedule rule add",
        'added rule #4: Location "Club B" every 2nd event from Rave Night · 05.12.2026',
    )


async def test_schedule_rule_add_refused_records_nothing() -> None:
    from bot.services.schedule import RuleConflict

    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    ctx.schedule_service.add_rule = AsyncMock(side_effect=RuleConflict([]))
    await cog.rule_add.callback(cog, _inter(), "location", "B", 2, DAY.isoformat())
    ctx.schedule_service.add_rule = AsyncMock(side_effect=ValueError("bad"))
    await cog.rule_add.callback(cog, _inter(), "location", "B", 2, DAY.isoformat())
    await cog.rule_add.callback(cog, _inter(), "location", "B", 2, "nonsense")
    ctx.record_history.assert_not_awaited()


def _stored(ctx, rule: Rule):
    return patch("bot.cogs.schedule_cog.db_rules.get_rule", AsyncMock(return_value=rule))


async def test_schedule_rule_edit_one_field_records_old_and_new() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    with _stored(ctx, Rule(4, "genre", "House", 2, DAY)):
        await cog.rule_edit.callback(cog, _inter(), "4", "Techno", None, None)
    ctx.record_history.assert_awaited_once_with(
        ADMIN,
        "schedule rule edit",
        'changed value of rule #4: Genre "Techno" every 2nd event from Rave Night · 05.12.2026',
        old="House",
        new="Techno",
    )


async def test_schedule_rule_edit_two_fields_has_no_values() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    with _stored(ctx, Rule(4, "genre", "House", 2, DAY)):
        await cog.rule_edit.callback(cog, _inter(), "4", "Techno", 3, None)
    ctx.record_history.assert_awaited_once_with(
        ADMIN,
        "schedule rule edit",
        'changed value, every of rule #4: Genre "Techno" every 3rd event'
        " from Rave Night · 05.12.2026",
    )


async def test_schedule_rule_edit_unchanged_or_unknown_records_nothing() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    with _stored(ctx, Rule(4, "genre", "House", 2, DAY)):
        await cog.rule_edit.callback(cog, _inter(), "4", "House", None, None)
    with patch("bot.cogs.schedule_cog.db_rules.get_rule", AsyncMock(return_value=None)):
        await cog.rule_edit.callback(cog, _inter(), "4", "Techno", None, None)
    await cog.rule_edit.callback(cog, _inter(), "4", None, None, None)
    ctx.record_history.assert_not_awaited()


async def test_schedule_rule_remove_records_the_rule() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    with _stored(ctx, Rule(4, "location", "Club B", 3, DAY)):
        await cog.rule_remove.callback(cog, _inter(), "4")
    ctx.record_history.assert_awaited_once_with(
        ADMIN,
        "schedule rule remove",
        'removed rule #4: Location "Club B" every 3rd event from Rave Night · 05.12.2026',
    )


async def test_schedule_rule_remove_unknown_records_nothing() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    with _stored(ctx, Rule(4, "location", "B", 3, DAY)):
        ctx.schedule_service.remove_rule = AsyncMock(return_value=False)
        await cog.rule_remove.callback(cog, _inter(), "4")
    with patch("bot.cogs.schedule_cog.db_rules.get_rule", AsyncMock(return_value=None)):
        await cog.rule_remove.callback(cog, _inter(), "4")
    ctx.record_history.assert_not_awaited()


def _changes(n: int) -> list[PendingChange]:
    return [
        PendingChange(
            make_event(page_id=f"uid-{i}", event_id=f"{DAY} Rave Night", date=DAY),
            "genre", "House", "Techno",
        )
        for i in range(n)
    ]


def _apply_view(count: int):
    ctx = _schedule_ctx()
    ctx.schedule_service.apply = AsyncMock(return_value=count)
    return ctx, ApplyChangesView(ctx, 111, 1, _changes(2), opened_by="schedule apply")


def _click() -> MagicMock:
    inter = MagicMock(spec=disnake.MessageInteraction)
    inter.author = _author()
    inter.values = None
    inter.response.send_message = AsyncMock()
    inter.response.defer = AsyncMock()
    inter.response.edit_message = AsyncMock()
    inter.edit_original_message = AsyncMock()
    return inter


async def test_schedule_apply_records_one_entry_with_the_count() -> None:
    ctx, view = _apply_view(2)
    await view.apply_all.callback(_click())
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "schedule apply", "applied schedule changes to 2 events", count=2
    )


async def test_schedule_apply_picked_records_once_and_singular() -> None:
    ctx, view = _apply_view(1)
    click = _click()
    click.values = ["uid-0:genre"]
    await view._on_select(click)
    await view._on_confirm(click)
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "schedule apply", "applied schedule changes to 1 event", count=1
    )


async def test_schedule_apply_nothing_changed_failed_or_kept_records_nothing() -> None:
    ctx, view = _apply_view(0)
    await view.apply_all.callback(_click())
    ctx, view = _apply_view(2)
    ctx.schedule_service.apply = AsyncMock(side_effect=RuntimeError("db"))
    await view.apply_all.callback(_click())
    ctx2, keep = _apply_view(2)
    await keep.keep_all.callback(_click())
    for c in (ctx, ctx2):
        c.record_history.assert_not_awaited()
    ctx0, view0 = _apply_view(0)
    await view0.apply_all.callback(_click())
    ctx0.record_history.assert_not_awaited()


# --- posters -------------------------------------------------------------------------


class PosterEnv:
    def __init__(self, monkeypatch, enabled: bool = False, channel_id: int | None = 20) -> None:
        self.enabled = enabled
        self.channel_id = channel_id
        self.channels = {
            20: _named_channel(20, "old-posters"),
            30: _named_channel(30, "new-posters"),
        }
        self.guild = SimpleNamespace(id=111, me=object(), get_channel=self.channels.get)

        async def load(db, guild_id, intent):
            return PosterSettings(self.enabled, self.channel_id, True, True, intent)

        async def set_enabled(db, guild_id, on):
            self.enabled = on

        async def set_channel(db, guild_id, channel_id):
            self.channel_id = channel_id

        monkeypatch.setattr(poster_settings, "load", load)
        monkeypatch.setattr(poster_settings, "set_enabled", set_enabled)
        monkeypatch.setattr(poster_settings, "set_channel", set_channel)
        monkeypatch.setattr(
            poster_settings, "missing_requirements", AsyncMock(return_value=[])
        )
        monkeypatch.setattr(activation, "is_active", AsyncMock(return_value=True))
        from bot.context import BotContext

        self.ctx = BotContext(config=SimpleNamespace(admin_user_ids=frozenset({1})), db=MagicMock())
        self.ctx.poster_intent = True
        self.ctx.poster_service = SimpleNamespace(
            backgrounds=MagicMock(), reconcile=AsyncMock(), notify_changed=MagicMock()
        )
        self.ctx.record_history = AsyncMock()
        from bot.cogs.poster_cog import PosterCog

        self.cog = PosterCog(self.ctx)
        self.cog.bot = SimpleNamespace(guilds=[self.guild])
        self.cog._try_scan = AsyncMock()

    def inter(self):
        inter = _inter()
        inter.guild = self.guild
        return inter


async def test_poster_enable_records_old_and_new(monkeypatch) -> None:
    env = PosterEnv(monkeypatch, enabled=False)
    await env.cog.poster_enable.callback(env.cog, env.inter())
    env.ctx.record_history.assert_awaited_once_with(
        ADMIN, "poster enable", "enabled posters", old="off", new="on"
    )


async def test_poster_disable_records_old_and_new(monkeypatch) -> None:
    env = PosterEnv(monkeypatch, enabled=True)
    await env.cog.poster_disable.callback(env.cog, env.inter())
    env.ctx.record_history.assert_awaited_once_with(
        ADMIN, "poster disable", "disabled posters", old="on", new="off"
    )


async def test_poster_enable_and_disable_without_a_change_record_nothing(monkeypatch) -> None:
    env = PosterEnv(monkeypatch, enabled=True)
    await env.cog.poster_enable.callback(env.cog, env.inter())
    env.enabled = False
    await env.cog.poster_disable.callback(env.cog, env.inter())
    env.ctx.record_history.assert_not_awaited()


async def test_poster_channel_records_names(monkeypatch) -> None:
    env = PosterEnv(monkeypatch, channel_id=20)
    await env.cog.poster_channel.callback(env.cog, env.inter(), env.channels[30])
    env.ctx.record_history.assert_awaited_once_with(
        ADMIN, "poster channel", "changed the poster image channel",
        old="#old-posters", new="#new-posters",
    )


async def test_poster_channel_set_first_time_and_cleared(monkeypatch) -> None:
    env = PosterEnv(monkeypatch, channel_id=None)
    await env.cog.poster_channel.callback(env.cog, env.inter(), env.channels[30])
    await env.cog.poster_channel.callback(env.cog, env.inter(), None)
    assert env.ctx.record_history.await_args_list[0].kwargs == {
        "old": "none", "new": "#new-posters"
    }
    assert env.ctx.record_history.await_args_list[1].kwargs == {
        "old": "#new-posters", "new": "none"
    }


async def test_poster_channel_same_channel_records_nothing(monkeypatch) -> None:
    env = PosterEnv(monkeypatch, channel_id=20)
    await env.cog.poster_channel.callback(env.cog, env.inter(), env.channels[20])
    env.ctx.record_history.assert_not_awaited()


async def test_poster_commands_in_maintenance_record_nothing(monkeypatch) -> None:
    env = PosterEnv(monkeypatch)
    env.ctx.maintenance = "restoring"
    await env.cog.poster_enable.callback(env.cog, env.inter())
    await env.cog.poster_channel.callback(env.cog, env.inter(), env.channels[30])
    env.ctx.record_history.assert_not_awaited()


# --- announcements -------------------------------------------------------------------

SET = "bot.cogs.announcements_cog.settings"
DB = "bot.cogs.announcements_cog.db_ann"


def _settings(**kw) -> AnnouncementSettings:
    base = {
        "channel_id": None,
        "general_enabled": False,
        "start_enabled": False,
        "general_template": DEFAULT_TEMPLATES[GENERAL],
        "start_template": DEFAULT_TEMPLATES[START],
        "general_since": None,
    }
    base.update(kw)
    return AnnouncementSettings(**base)


def _ann_cog():
    from bot.cogs.announcements_cog import AnnouncementsCog

    ctx = MagicMock()
    ctx.is_admin = lambda uid: uid == 1
    ctx.maintenance = None
    ctx.db = MagicMock()
    ctx.record_history = AsyncMock()
    return AnnouncementsCog(ctx), ctx


def _rule(rid=1, days=3, at=T(18, 0)) -> AnnouncementRule:
    return AnnouncementRule(rid, days, at, CREATED)


def _ann_inter(channels: dict[int, MagicMock] | None = None):
    inter = _inter()
    inter.guild.get_channel = (channels or {}).get
    return inter


async def test_announcements_channel_set_records_names() -> None:
    cog, ctx = _ann_cog()
    new = _named_channel(30, "news")
    old = _named_channel(20, "announce")
    with (
        patch(f"{SET}.load_settings", AsyncMock(return_value=_settings(channel_id=20))),
        patch(f"{SET}.set_channel", AsyncMock()),
        patch("bot.cogs.announcements_cog.missing_permissions", return_value=[]),
    ):
        await cog.ann_channel.callback(cog, _ann_inter({20: old, 30: new}), new)
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "announcements channel", "changed the announcement channel",
        old="#announce", new="#news",
    )


async def test_announcements_channel_cleared_records_none() -> None:
    cog, ctx = _ann_cog()
    old = _named_channel(20, "announce")
    with (
        patch(f"{SET}.load_settings", AsyncMock(return_value=_settings(channel_id=20))),
        patch(f"{SET}.set_channel", AsyncMock()),
    ):
        await cog.ann_channel.callback(cog, _ann_inter({20: old}), None)
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "announcements channel", "changed the announcement channel",
        old="#announce", new="none",
    )


async def test_announcements_channel_unusable_or_unchanged_records_nothing() -> None:
    cog, ctx = _ann_cog()
    new = _named_channel(30, "news")
    with (
        patch(f"{SET}.load_settings", AsyncMock(return_value=_settings(channel_id=None))),
        patch(f"{SET}.set_channel", AsyncMock()),
        patch("bot.cogs.announcements_cog.missing_permissions", return_value=["Send Messages"]),
    ):
        await cog.ann_channel.callback(cog, _ann_inter({30: new}), new)
    with (
        patch(f"{SET}.load_settings", AsyncMock(return_value=_settings(channel_id=30))),
        patch(f"{SET}.set_channel", AsyncMock()),
        patch("bot.cogs.announcements_cog.missing_permissions", return_value=[]),
    ):
        await cog.ann_channel.callback(cog, _ann_inter({30: new}), new)
    ctx.record_history.assert_not_awaited()


@pytest.mark.parametrize(("name", "kind", "state", "was", "key"), [
    ("ann_general", GENERAL, "on", False, "announcements general"),
    ("ann_general", GENERAL, "off", True, "announcements general"),
    ("ann_start", START, "on", False, "announcements start"),
    ("ann_start", START, "off", True, "announcements start"),
])
async def test_announcements_switch_records_old_and_new(name, kind, state, was, key) -> None:
    cog, ctx = _ann_cog()
    current = _settings(general_enabled=was, start_enabled=was, channel_id=7)
    with (
        patch(f"{SET}.load_settings", AsyncMock(return_value=current)),
        patch(f"{SET}.set_enabled", AsyncMock()),
        patch(f"{DB}.list_rules", AsyncMock(return_value=[_rule()])),
    ):
        await getattr(cog, name).callback(cog, _ann_inter(), state)
    old, new = ("on", "off") if was else ("off", "on")
    ctx.record_history.assert_awaited_once_with(
        ADMIN, key, f"switched the {kind} announcement {new}", old=old, new=new
    )


async def test_announcements_switch_already_in_that_state_records_nothing() -> None:
    cog, ctx = _ann_cog()
    with patch(f"{SET}.load_settings", AsyncMock(return_value=_settings(general_enabled=True))):
        await cog.ann_general.callback(cog, _ann_inter(), "on")
    ctx.record_history.assert_not_awaited()


async def test_announcements_publish_records_the_switch_when_changed() -> None:
    cog, ctx = _ann_cog()
    with (
        patch(f"{SET}.load_settings", AsyncMock(return_value=_settings(publish=False))),
        patch(f"{SET}.set_publish", AsyncMock()),
    ):
        await cog.ann_publish.callback(cog, _ann_inter(), "on")
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "announcements publish",
        "switched publishing announcements to following servers on", old="off", new="on",
    )


async def test_announcements_publish_unchanged_records_nothing() -> None:
    cog, ctx = _ann_cog()
    with (
        patch(f"{SET}.load_settings", AsyncMock(return_value=_settings(publish=True))),
        patch(f"{SET}.set_publish", AsyncMock()),
    ):
        await cog.ann_publish.callback(cog, _ann_inter(), "on")
    ctx.record_history.assert_not_awaited()


async def test_announcements_poster_records_the_attach_switch() -> None:
    cog, ctx = _ann_cog()
    with (
        patch("bot.cogs.announcements_cog.poster_settings.load",
              AsyncMock(return_value=PosterSettings(True, 1, True, False, True))),
        patch("bot.cogs.announcements_cog.poster_settings.set_kind", AsyncMock()),
    ):
        await cog.ann_poster.callback(cog, _ann_inter(), START, "on")
        await cog.ann_poster.callback(cog, _ann_inter(), GENERAL, "on")
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "announcements poster", f"switched attaching the poster to the {START} "
        "announcement on", old="off", new="on",
    )


async def test_announcements_rule_add_records_the_rule() -> None:
    cog, ctx = _ann_cog()
    with patch(f"{DB}.add_rule", AsyncMock(return_value=_rule(5, 3, T(18, 0)))):
        await cog.rule_add.callback(cog, _ann_inter(), 3, "18:00")
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "announcements rule add", "added announcement rule #5: 3 days before at 18:00"
    )


async def test_announcements_rule_add_invalid_records_nothing() -> None:
    cog, ctx = _ann_cog()
    await cog.rule_add.callback(cog, _ann_inter(), 3, "99:99")
    ctx.record_history.assert_not_awaited()


async def test_announcements_rule_edit_one_field_records_old_and_new() -> None:
    cog, ctx = _ann_cog()
    with (
        patch(f"{DB}.list_rules", AsyncMock(return_value=[_rule(1, 3, T(18, 0))])),
        patch(f"{DB}.update_rule", AsyncMock(return_value=_rule(1, 2, T(18, 0)))),
    ):
        await cog.rule_edit.callback(cog, _ann_inter(), 1, 2, None)
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "announcements rule edit",
        "changed days before of announcement rule #1: 2 days before at 18:00",
        old="3", new="2",
    )


async def test_announcements_rule_edit_both_fields_has_no_values() -> None:
    cog, ctx = _ann_cog()
    with (
        patch(f"{DB}.list_rules", AsyncMock(return_value=[_rule(1, 3, T(18, 0))])),
        patch(f"{DB}.update_rule", AsyncMock(return_value=_rule(1, 2, T(19, 30)))),
    ):
        await cog.rule_edit.callback(cog, _ann_inter(), 1, 2, "19:30")
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "announcements rule edit",
        "changed days before, time of announcement rule #1: 2 days before at 19:30",
    )


async def test_announcements_rule_edit_unchanged_or_unknown_records_nothing() -> None:
    cog, ctx = _ann_cog()
    with (
        patch(f"{DB}.list_rules", AsyncMock(return_value=[_rule(1, 3, T(18, 0))])),
        patch(f"{DB}.update_rule", AsyncMock(return_value=_rule(1, 3, T(18, 0)))),
    ):
        await cog.rule_edit.callback(cog, _ann_inter(), 1, 3, None)
    with patch(f"{DB}.list_rules", AsyncMock(return_value=[])):
        await cog.rule_edit.callback(cog, _ann_inter(), 1, 2, None)
    ctx.record_history.assert_not_awaited()


async def test_announcements_rule_remove_records_the_rule() -> None:
    cog, ctx = _ann_cog()
    with (
        patch(f"{DB}.list_rules", AsyncMock(return_value=[_rule(1, 3, T(18, 0))])),
        patch(f"{DB}.delete_rule", AsyncMock(return_value=True)),
    ):
        await cog.rule_remove.callback(cog, _ann_inter(), 1)
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "announcements rule remove",
        "removed announcement rule #1: 3 days before at 18:00",
    )


async def test_announcements_rule_remove_unknown_records_nothing() -> None:
    cog, ctx = _ann_cog()
    with (
        patch(f"{DB}.list_rules", AsyncMock(return_value=[])),
        patch(f"{DB}.delete_rule", AsyncMock(return_value=False)),
    ):
        await cog.rule_remove.callback(cog, _ann_inter(), 1)
    ctx.record_history.assert_not_awaited()


# --- admins --------------------------------------------------------------------------


def _admins_cog(change_add: AdminChange, change_remove: AdminChange):
    from bot.cogs.admins_cog import AdminsCog

    ctx = MagicMock()
    ctx.record_history = AsyncMock()
    service = MagicMock()
    service.add = AsyncMock(return_value=change_add)
    service.remove = AsyncMock(return_value=change_remove)
    return AdminsCog(ctx, service), ctx


async def test_admins_add_and_remove_record_the_name() -> None:
    cog, ctx = _admins_cog(
        AdminChange(True, "Added.", name="Mara"), AdminChange(True, "Removed.", name="Mara")
    )
    user = MagicMock()
    user.id = 9
    await cog.admins_add.callback(cog, _inter(), user)
    await cog.admins_remove.callback(cog, _inter(), user)
    assert [c.args for c in ctx.record_history.await_args_list] == [
        (ADMIN, "admins add", "added admin Mara"),
        (ADMIN, "admins remove", "removed admin Mara"),
    ]


async def test_admins_refused_records_nothing() -> None:
    cog, ctx = _admins_cog(AdminChange(False, "Already an admin."), AdminChange(False, "No."))
    user = MagicMock()
    user.id = 9
    await cog.admins_add.callback(cog, _inter(), user)
    await cog.admins_remove.callback(cog, _inter(), user)
    ctx.record_history.assert_not_awaited()


# --- poster review buttons -----------------------------------------------------------


def _review_ctx(reply):
    from tests.conftest import make_real_ctx

    ctx = make_real_ctx(db=MagicMock())
    ctx.config.admin_user_ids = frozenset({1})
    ctx.poster_service = MagicMock()
    ctx.poster_service.vote = AsyncMock(return_value=reply)
    ctx.poster_service.new_background = AsyncMock(return_value=reply)
    ctx.record_history = AsyncMock()
    return ctx


def _button_inter():
    inter = MagicMock()
    inter.author = _author()
    inter.message.id = 500
    inter.response.is_done = MagicMock(return_value=False)
    inter.response.send_message = AsyncMock()
    inter.response.defer = AsyncMock()
    inter.followup.send = AsyncMock()
    return inter


def _by_id(view, custom_id):
    return next(item for item in view.children if item.custom_id == custom_id)


@pytest.mark.parametrize(("custom_id", "summary"), [
    ("poster:accept", "accepted the poster of Rave Night"),
    ("poster:block", "blocked the poster of Rave Night"),
    ("poster:new", "requested a new background for the poster of Rave Night"),
])
async def test_poster_review_buttons_record_on_success(custom_id, summary) -> None:
    from bot.ui.poster_review import PosterReviewView

    ctx = _review_ctx(Reply("done", "Rave Night"))
    await _by_id(PosterReviewView(ctx), custom_id).callback(_button_inter())
    ctx.record_history.assert_awaited_once_with(ADMIN, "button:poster-review", summary)


@pytest.mark.parametrize("custom_id", ["poster:accept", "poster:block", "poster:new"])
async def test_poster_review_refusals_record_nothing(custom_id) -> None:
    from bot.ui.poster_review import PosterReviewView

    ctx = _review_ctx(texts.POSTER_REVIEW_CLOSED)  # a plain text: nothing was done
    await _by_id(PosterReviewView(ctx), custom_id).callback(_button_inter())
    ctx.poster_service.vote.side_effect = RuntimeError("boom")
    ctx.poster_service.new_background.side_effect = RuntimeError("boom")
    await _by_id(PosterReviewView(ctx), custom_id).callback(_button_inter())
    ctx.record_history.assert_not_awaited()


async def test_poster_review_blocked_right_or_maintenance_records_nothing() -> None:
    from bot.ui.poster_review import PosterReviewView

    ctx = _review_ctx(Reply("done", "Rave Night"))
    stranger = _button_inter()
    stranger.author.id = 7
    await _by_id(PosterReviewView(ctx), "poster:block").callback(stranger)
    ctx.maintenance = "restoring"
    await _by_id(PosterReviewView(ctx), "poster:block").callback(_button_inter())
    ctx.record_history.assert_not_awaited()


# --- DJ application buttons ----------------------------------------------------------


def _dja_ctx(reply):
    from tests.conftest import make_real_ctx

    ctx = make_real_ctx(db=MagicMock())
    ctx.config.admin_user_ids = frozenset({1})
    ctx.maintenance = None
    ctx.dj_application_service = MagicMock()
    ctx.dj_application_service.decide = AsyncMock(return_value=reply)
    ctx.dj_application_service.clear = AsyncMock(return_value=reply)
    ctx.record_history = AsyncMock()
    return ctx


async def test_dj_application_accept_and_decline_record_the_name() -> None:
    from bot.ui.dj_apply import ApplicationReviewView

    ctx = _dja_ctx(Reply("done", "Mara"))
    view = ApplicationReviewView(ctx)
    await _by_id(view, "djapply:accept").callback(_button_inter())
    await _by_id(view, "djapply:decline").callback(_button_inter())
    assert [c.args for c in ctx.record_history.await_args_list] == [
        (ADMIN, "button:dj-application-review", "accepted the DJ application of Mara"),
        (ADMIN, "button:dj-application-review", "declined the DJ application of Mara"),
    ]


async def test_dj_application_clear_records_the_name() -> None:
    from bot.ui.dj_apply import ClearDeclineView

    ctx = _dja_ctx(Reply("done", "Mara"))
    await _by_id(ClearDeclineView(ctx), "djapply:clear").callback(_button_inter())
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "button:dj-application-clear", "cleared the decline of Mara"
    )


async def test_dj_application_refusals_record_nothing() -> None:
    from bot.ui.dj_apply import ApplicationReviewView, ClearDeclineView

    ctx = _dja_ctx(texts.DJ_REVIEW_ALREADY_DECIDED)
    await _by_id(ApplicationReviewView(ctx), "djapply:accept").callback(_button_inter())
    await _by_id(ApplicationReviewView(ctx), "djapply:decline").callback(_button_inter())
    await _by_id(ClearDeclineView(ctx), "djapply:clear").callback(_button_inter())
    ctx.dj_application_service.decide.side_effect = RuntimeError("x")
    await _by_id(ApplicationReviewView(ctx), "djapply:accept").callback(_button_inter())
    ctx.record_history.assert_not_awaited()


async def test_dj_application_apply_press_records_nothing() -> None:
    from bot.ui.dj_apply import ApplyView

    ctx = _dja_ctx(Reply("applied", "Mara"))
    ctx.dj_application_service.apply = AsyncMock(return_value=Reply("applied", "Mara"))
    ctx.dj_application_service.wants_text = AsyncMock(return_value=False)
    inter = _button_inter()
    inter.author = MagicMock(spec=disnake.Member)
    inter.author.id = 5
    await _by_id(ApplyView(ctx), "djapply:apply").callback(inter)
    ctx.record_history.assert_not_awaited()


# --- a failed history-only read never changes the command result ----------------------


async def _failing_load(*args, **kwargs):
    raise RuntimeError("db down")


@pytest.mark.parametrize(("command", "args", "key", "summary", "new"), [
    ("poster_enable", (), "poster enable", "enabled posters", "on"),
    ("poster_disable", (), "poster disable", "disabled posters", "off"),
    ("poster_channel", (30,), "poster channel", "changed the poster image channel",
     "#new-posters"),
])
async def test_poster_commands_run_when_the_old_settings_cannot_be_read(
    monkeypatch, command, args, key, summary, new
) -> None:
    """The old value is unknown: the entry has the new value only."""
    env = PosterEnv(monkeypatch, enabled=False, channel_id=20)
    loads = iter([_failing_load])

    async def load(db, guild_id, intent):  # only the first (history) read fails
        failing = next(loads, None)
        if failing is not None:
            return await failing()
        return PosterSettings(env.enabled, env.channel_id, True, True, intent)

    monkeypatch.setattr(poster_settings, "load", load)
    inter = env.inter()
    await getattr(env.cog, command).callback(
        env.cog, inter, *[env.channels[a] for a in args]
    )
    if command == "poster_enable":
        assert env.enabled
    elif command == "poster_disable":
        assert not env.enabled
    else:
        assert env.channel_id == 30
    inter.followup.send.assert_awaited_once()
    env.ctx.record_history.assert_awaited_once_with(ADMIN, key, summary, new=new)


async def test_schedule_default_runs_when_the_old_value_cannot_be_read() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    inter = _inter()
    with patch(
        "bot.cogs.schedule_cog.db_rules.get_default",
        AsyncMock(side_effect=[RuntimeError("db down"), "Techno"]),
    ):
        await cog.schedule_default.callback(cog, inter, "genre", "Techno")
    ctx.schedule_service.set_default.assert_awaited_once()
    inter.followup.send.assert_awaited()
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "schedule default", "changed the default genre", new="Techno"
    )


async def test_schedule_rule_remove_runs_when_the_labels_cannot_be_read() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    ctx.schedule_service.upcoming_dates = AsyncMock(side_effect=RuntimeError("db down"))
    inter = _inter()
    with _stored(ctx, Rule(4, "location", "Club B", 3, DAY)):
        await cog.rule_remove.callback(cog, inter, "4")
    ctx.schedule_service.remove_rule.assert_awaited_once()
    ctx.record_history.assert_awaited_once_with(
        ADMIN,
        "schedule rule remove",
        'removed rule #4: Location "Club B" every 3rd event from '
        + texts.schedule_date_label(texts.PROJECTED_EVENT_NAME, DAY),
    )


async def test_announcements_rule_remove_runs_when_the_rules_cannot_be_read() -> None:
    cog, ctx = _ann_cog()
    inter = _ann_inter()
    delete = AsyncMock(return_value=True)
    with (
        patch(f"{DB}.list_rules", AsyncMock(side_effect=RuntimeError("db down"))),
        patch(f"{DB}.delete_rule", delete),
    ):
        await cog.rule_remove.callback(cog, inter, 1)
    delete.assert_awaited_once()
    inter.followup.send.assert_awaited_once_with(texts.announce_rule_removed(1), ephemeral=True)
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "announcements rule remove", "removed announcement rule #1"
    )


PROJECTED = texts.schedule_date_label(texts.PROJECTED_EVENT_NAME, DAY)


async def test_schedule_rule_add_runs_when_the_labels_cannot_be_read() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    ctx.schedule_service.upcoming_dates = AsyncMock(side_effect=RuntimeError("db down"))
    inter = _inter()
    await cog.rule_add.callback(cog, inter, "location", "Club B", 2, DAY.isoformat())
    ctx.schedule_service.add_rule.assert_awaited_once()
    inter.followup.send.assert_awaited_once()
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "schedule rule add",
        f'added rule #4: Location "Club B" every 2nd event from {PROJECTED}',
    )


async def test_schedule_rule_edit_runs_when_the_labels_cannot_be_read() -> None:
    ctx = _schedule_ctx()
    cog = _schedule_cog(ctx)
    ctx.schedule_service.upcoming_dates = AsyncMock(side_effect=RuntimeError("db down"))
    inter = _inter()
    with _stored(ctx, Rule(4, "genre", "House", 2, DAY)):
        await cog.rule_edit.callback(cog, inter, "4", "Techno", None, None)
    ctx.schedule_service.edit_rule.assert_awaited_once()
    inter.followup.send.assert_awaited_once()
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "schedule rule edit",
        f'changed value of rule #4: Genre "Techno" every 2nd event from {PROJECTED}',
        old="House", new="Techno",
    )


async def test_announcements_publish_runs_when_the_settings_cannot_be_read() -> None:
    cog, ctx = _ann_cog()
    inter = _ann_inter()
    set_publish = AsyncMock()
    with (
        patch(f"{SET}.load_settings", AsyncMock(side_effect=RuntimeError("db down"))),
        patch(f"{SET}.set_publish", set_publish),
    ):
        await cog.ann_publish.callback(cog, inter, "on")
    set_publish.assert_awaited_once()
    inter.followup.send.assert_awaited_once_with(
        texts.announce_publish_changed(True, False), ephemeral=True
    )
    ctx.record_history.assert_awaited_once_with(
        ADMIN, "announcements publish",
        "switched publishing announcements to following servers on", new="on",
    )
