"""Tests for bot/web/pages.py."""
import datetime
import html
from html.parser import HTMLParser
from pathlib import Path

from bot.db.issues import IssueRow
from bot.db.outbox import OutboxStats
from bot.web.pages import (
    _admin_row,
    _page,
    _sync_card,
    render_backup_import,
    render_confirm_issue,
    render_confirm_rebuild,
    render_confirm_recreate,
    render_confirm_remove,
    render_login,
    render_notice,
    toggle,
)
from bot.web.service import AdminRow, ServerInfo, SyncStatus, UserInfo

SHARED_TAG = '<script src="/static/admin-forms.js" defer></script>'

XSS_SCRIPT = "<script>alert(1)</script>"
XSS_IMG = '"><img src=x onerror=alert(1)>'
CDN = "https://cdn.discordapp.com/avatars/1/abc.png?size=64"
SERVER = ServerInfo(111111111111111111, "Rave Galaxy", None)


def _row(
    uid=123456789012345678, name: str | None = "Luna", avatar=None, on_server=True, owner=False
):
    return AdminRow(UserInfo(uid, name, avatar, on_server), owner)


def _admins(rows) -> str:
    """The admin rows as the admins page shows them (Task 3 moves them there)."""
    return _page("".join(_admin_row(row, i) for i, row in enumerate(rows)))


def _assert_escaped(page: str, value: str) -> None:
    assert value not in page
    assert html.escape(value, quote=True) in page


def test_dashboard_escapes_names() -> None:
    rows = [_row(1, XSS_SCRIPT), _row(2, XSS_IMG)]
    page = _admins(rows)
    _assert_escaped(page, XSS_SCRIPT)
    _assert_escaped(page, XSS_IMG)
    assert "onerror=alert(1)>" not in page.replace("&gt;", "")  # no live attribute


def test_login_escapes_error() -> None:
    _assert_escaped(render_login(XSS_IMG), XSS_IMG)
    _assert_escaped(render_notice(XSS_SCRIPT), XSS_SCRIPT)


def test_confirm_escapes_name_and_csrf() -> None:
    page = render_confirm_remove(_row(5, XSS_IMG), XSS_SCRIPT)
    _assert_escaped(page, XSS_IMG)
    _assert_escaped(page, XSS_SCRIPT)
    page = render_confirm_remove(_row(5, XSS_SCRIPT), "tok")
    _assert_escaped(page, XSS_SCRIPT)


def test_avatar_only_from_discord_cdn() -> None:
    bad = "https://evil.example/cdn.discordapp.com/a.png"
    page = _admins([_row(1, avatar=bad), _row(2, avatar=CDN)])
    assert "evil.example" not in page
    assert html.escape(CDN, quote=True) in page
    assert page.count("<img") == 1
    for url in ("http://cdn.discordapp.com/a.png", "javascript:alert(1)", "//cdn.discordapp.com/x"):
        assert "<img" not in _admins([_row(1, avatar=url)])


def test_remove_link_only_for_added_admins() -> None:
    rows = [_row(111111111111111111, "Boss", owner=True), _row(222222222222222222, "Luna")]
    page = _admins(rows)
    assert 'href="/admins/remove?id=222222222222222222"' in page
    assert "/admins/remove?id=111111111111111111" not in page
    assert page.count(">Remove<") == 1
    assert "Owner (environment key)" in page
    assert "Added here" in page


def test_unknown_user_and_not_on_server() -> None:
    page = _admins([_row(7, None, on_server=False)])
    assert "Unknown user" in page
    assert "not on the server" in page
    assert "not on the server" not in _admins([_row(7)])


def test_title_uses_nbsp_and_no_script() -> None:
    for page in (
        render_login(),
        render_confirm_remove(_row(1), "tok"),
        render_notice("x"),
    ):
        assert "Rave<span>Bot</span>&nbsp;Admin&nbsp;Page" in page
        assert "<title>RaveBot Admin Page</title>" in page
        shell = page.replace(SHARED_TAG, "")
        shell = shell.replace('<script src="/static/login.js" defer></script>', "")
        assert "<script" not in shell.lower()
        assert " on" + "click" not in page
        assert chr(0x2014) not in page
        assert "line-height:1.6" in page


def test_login_form_has_password_field_and_no_csrf() -> None:
    login = render_login()
    assert 'action="/login"' in login and 'name="password"' in login
    assert 'type="password"' in login and "csrf" not in login


def test_confirm_page() -> None:
    page = render_confirm_remove(_row(222222222222222222, "Luna"), "tok")
    assert "Remove Luna?" in page
    assert 'action="/admins/remove"' in page
    assert 'name="id" value="222222222222222222"' in page
    assert 'name="csrf" value="tok"' in page
    assert 'href="/admins"' in page and "Cancel" in page
    unknown = render_confirm_remove(_row(7, None, on_server=False), "tok")
    assert "Remove Unknown user (7)?" in unknown
    assert "<b>Unknown user</b>" in unknown and "not on the server" in unknown


NOW = datetime.datetime(2026, 11, 20, 12, 30, tzinfo=datetime.UTC)


def _issue(issue_id=7, kind="conflict", summary="Moon changed", payload=None):
    return IssueRow(
        id=issue_id, kind=kind, entity="dj", entity_key="42", summary=summary,
        pg_payload={"dj_name": "Moon"}, notion_payload=payload or {"dj_name": "Moon2"},
        created_at=NOW, resolved_at=None, resolution=None,
    )


def _status(enabled=True, issues=(), **kw):
    values = {
        "enabled": enabled, "last_run": NOW, "last_error": None,
        "outbox": OutboxStats(0, None, None), "issues": list(issues),
        "problem": None, "maintenance": None,
    }
    values.update(kw)
    return SyncStatus(**values)


def test_notion_card_hidden_when_disabled() -> None:
    for sync in (None, _status(enabled=False, issues=[_issue()])):
        page = _sync_card(sync)
        assert "Notion sync" not in page and "/sync/" not in page
    page = _sync_card(_status())
    assert "Notion sync" in page and 'href="/sync/rebuild"' in page
    assert 'href="/sync/resync"' in page


def test_retry_card_shown_while_notion_not_connected() -> None:
    sync = _status(enabled=False, problem="Databases <missing>", can_retry=True)
    page = _sync_card(sync)
    assert 'href="/sync/retry-import"' in page
    assert "Databases &lt;missing&gt;" in page and "<missing>" not in page
    assert 'href="/sync/rebuild"' not in page and 'href="/sync/resync"' not in page
    page = _sync_card(_status(enabled=False, problem="x"))
    assert "/sync/" not in page


def test_notion_card_status_and_issue_buttons() -> None:
    sync = _status(
        issues=[_issue(), _issue(8, "warning", "Deleted in Notion")],
        outbox=OutboxStats(4, NOW, "rate limited"), last_error="read failed",
    )
    page = _sync_card(sync)
    assert "2026-11-20 12:30 UTC" in page
    assert "rate limited" in page and "read failed" in page
    assert 'href="/sync/issues/7?choice=postgres"' in page
    assert 'href="/sync/issues/7?choice=notion"' in page
    assert 'href="/sync/issues/8?choice=resynced"' in page
    assert "/sync/issues/8?choice=notion" not in page
    assert "Keep Postgres" in page and "Keep Notion" in page
    assert "Resync Postgres to Notion" in page
    assert "/sync/retry-import" not in page
    assert "never" in _sync_card(_status(last_run=None))


def test_notion_card_escapes_notion_text() -> None:
    sync = _status(
        issues=[_issue(summary=XSS_SCRIPT)], problem=XSS_IMG, last_error=XSS_SCRIPT,
        outbox=OutboxStats(1, NOW, XSS_IMG), maintenance=XSS_IMG,
    )
    page = _sync_card(sync)
    _assert_escaped(page, XSS_SCRIPT)
    _assert_escaped(page, XSS_IMG)
    assert 'href="/sync/retry-import"' in page


def test_confirm_issue_escapes_payloads() -> None:
    issue = _issue(summary=XSS_SCRIPT, payload={"dj_name": XSS_IMG, XSS_SCRIPT: 1})
    page = render_confirm_issue(issue, "notion", "tok")
    _assert_escaped(page, XSS_SCRIPT)
    _assert_escaped(page, XSS_IMG)
    assert 'action="/sync/issues/7"' in page and 'name="choice" value="notion"' in page
    assert 'name="csrf" value="tok"' in page


def test_confirm_rebuild_and_import_forms() -> None:
    page = render_confirm_rebuild("tok")
    assert 'action="/sync/rebuild"' in page and "safety backup" in page
    page = render_backup_import("tok")
    assert 'action="/backup/import"' in page and 'enctype="multipart/form-data"' in page
    assert 'type="file" id="f-backup" name="backup"' in page and 'name="csrf" value="tok"' in page


def test_recreate_confirm_warns_about_upgrade_import() -> None:
    page = render_confirm_recreate("gone", "tok")
    assert "marks the one-time import from Notion as done for good" in page
    assert "zero events" not in page


def test_recreate_confirm_strong_warning_while_import_pending() -> None:
    page = render_confirm_recreate("gone", "tok", import_pending=True)
    assert "has not run yet" in page and "zero events" in page
    assert "retry the import instead" in page and "DJ outreach" in page


def test_new_pages_have_no_em_dash_or_script() -> None:
    sync = _status(issues=[_issue(), _issue(8, "warning")], problem="p", maintenance="m")
    for page in (
        _sync_card(sync),
        render_confirm_issue(_issue(), "postgres", "tok"),
        render_confirm_issue(_issue(8, "warning"), "resynced", "tok"),
        render_confirm_rebuild("tok"),
        render_backup_import("tok"),
    ):
        assert chr(0x2014) not in page
        assert "<script" not in page.lower().replace(SHARED_TAG, "")


def _schedule_overview(rules=()):
    from bot.web.schedule_page import ScheduleOverview

    return ScheduleOverview(
        enabled=True, interval_days=7, first_date=None, lookahead=4,
        defaults={}, rules=list(rules), dates=[], anchors=[], pending=0,
    )


def test_rule_form_fields_have_labels_and_hints() -> None:
    from bot.web.pages import render_schedule

    page = render_schedule(_schedule_overview(), [("Rave Night · 05.12.2026", "2026-12-05")], "t")
    for label in ("Sets", "Value", "Every how many events", "Starting with"):
        assert f">{label}</label>" in page
    assert "1 = every event, 2 = every second event" in page
    assert "The first scheduled event the rule applies to." in page


def test_add_rule_form_is_a_separate_block_after_the_rule_list() -> None:
    from bot.services.schedule_rules import Rule
    from bot.web.pages import render_schedule
    from bot.web.schedule_page import RuleView

    view = RuleView(Rule(1, "location", "Hall B", 2, datetime.date(2026, 12, 5)), "Rave Night")
    page = render_schedule(_schedule_overview([view]), [], "t")
    listing = page.index("Location \u2192 Hall B")
    block = page.index('<div class="addbox"><div class="ah"><h4>Add a rule</h4>')
    assert listing < block < page.index('action="/schedule/rules/add"')


def test_edit_rule_form_uses_the_same_labels() -> None:
    from bot.services.schedule_rules import Rule
    from bot.web.pages import render_edit_rule
    from bot.web.schedule_page import RuleView

    view = RuleView(Rule(1, "genre", "Techno", 2, datetime.date(2026, 12, 5)), "Rave Night")
    page = render_edit_rule(view, [("Rave Night · 05.12.2026", "2026-12-05")], "t")
    for label in ("Value", "Every how many events", "Starting with"):
        assert f">{label}</label>" in page
    assert 'value="Techno"' in page and 'value="2"' in page
    assert '<option value="2026-12-05" selected>' in page


# --- labelled fields and the shared page script (Task 6) ------------------------------

_NOT_FIELDS = {"hidden", "submit", "button", "reset", "image"}


class _Fields(HTMLParser):
    """Collects form controls, labels (with their text) and script tags of a page."""

    def __init__(self) -> None:
        super().__init__()
        self.controls: list[dict[str, str | None]] = []
        self.wrapped: list[bool] = []  # per control: inside a <label> that has text
        self.label_for: dict[str, str] = {}
        self._labels: list[dict] = []  # open <label> elements
        self.scripts: list[dict[str, str | None]] = []
        self.handlers: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.handlers += [k for k in a if k.startswith("on")]
        if tag == "script":
            self.scripts.append(a)
        if tag == "label":
            self._labels.append({"for": a.get("for"), "text": "", "controls": []})
        if tag in ("input", "select", "textarea") and (a.get("type") or "") not in _NOT_FIELDS:
            self.controls.append(a)
            for label in self._labels:
                label["controls"].append(len(self.controls) - 1)
            self.wrapped.append(False)

    def handle_data(self, data):
        for label in self._labels:
            label["text"] += data

    def handle_endtag(self, tag):
        if tag == "label" and self._labels:
            label = self._labels.pop()
            text = label["text"].strip()
            if text:
                if label["for"]:
                    self.label_for[label["for"]] = text
                for index in label["controls"]:
                    self.wrapped[index] = True


def _fields(page: str) -> _Fields:
    parser = _Fields()
    parser.feed(page)
    return parser


def _unlabelled(page: str) -> list[dict]:
    parsed = _fields(page)
    return [
        c for i, c in enumerate(parsed.controls)
        if not parsed.wrapped[i] and not parsed.label_for.get(c.get("id") or "")
    ]


def _ann_data():
    from bot.services.announcement_settings import AnnouncementSettings
    from bot.services.announcement_template import DEFAULT_TEMPLATES, GENERAL, START
    from bot.web.service import AnnouncementPageData

    settings = AnnouncementSettings(
        None, True, False, DEFAULT_TEMPLATES[GENERAL], DEFAULT_TEMPLATES[START], None
    )
    return AnnouncementPageData(settings, [], None)


def _poster_data():
    from bot.db.posters import AssetInfo
    from bot.poster.template import default_template, to_json
    from bot.services.poster_settings import PosterSettings
    from bot.web.poster_service import PosterPageData

    return PosterPageData(
        PosterSettings(True, None, True, False, True), None, [],
        to_json(default_template()), ["michroma"], [AssetInfo(1, 5, "font", "a.ttf")], [],
        [], {"ref": "", "name": "", "removed": False},
    )


def _event():
    from bot.notion.models import EventInfo

    return EventInfo(
        "uid-1", "2026-12-05 Rave Night", datetime.date(2026, 12, 5), "Planned", "Techno",
        "Bring water", 3, datetime.time(21, 0), 60, (), "Hall B",
    )


def _all_pages() -> dict[str, str]:
    """Every admin page the server renders, with sample data."""
    from bot.db.announcements import AnnouncementRule
    from bot.policy import BookingRules
    from bot.services.schedule_rules import Rule
    from bot.web.overview import render_admins, render_data, render_overview, render_sync
    from bot.web.pages import (
        render_announcements,
        render_announcements_general,
        render_announcements_start,
        render_booking_rules,
        render_dj_form,
        render_djs,
        render_edit_announcement_rule,
        render_edit_event,
        render_edit_rule,
        render_schedule,
    )
    from bot.web.poster_page import render_poster
    from bot.web.schedule_page import RuleView

    dj = {
        "discord_user_id": 123456789012345678, "dj_name": "Luna", "stream_url_primary": "x",
        "stream_url_backup": "", "vrchat_name": "", "has_logo": False,
    }
    view = RuleView(Rule(1, "genre", "Techno", 2, datetime.date(2026, 12, 5)), "Rave Night")
    options = [("Rave Night · 05.12.2026", "2026-12-05")]
    rule = AnnouncementRule(3, 2, datetime.time(18, 0), NOW)
    return {
        "login": render_login(),
        "overview": render_overview(SERVER, [], [], [], "t"),
        "admins": render_admins([_row()], "t"),
        "data": render_data(None, "t"),
        "sync": render_sync(None, "t"),
        "backup": render_backup_import("t"),
        "djs": render_djs([dj], "t"),
        "dj_add": render_dj_form("t"),
        "dj_edit": render_dj_form("t", row=dj),
        "booking": render_booking_rules(BookingRules(), "t"),
        "schedule": render_schedule(_schedule_overview([view]), options, "t"),
        "rule_edit": render_edit_rule(view, options, "t"),
        "event_edit": render_edit_event(_event(), "t"),
        "announcements": render_announcements(_ann_data(), "t"),
        "ann_general": render_announcements_general(_ann_data(), "t"),
        "ann_start": render_announcements_start(_ann_data(), "t"),
        "ann_rule_edit": render_edit_announcement_rule(rule, "t"),
        "poster": render_poster(_poster_data(), "t"),
    }


def test_every_field_on_every_page_has_a_visible_label() -> None:
    for name, page in _all_pages().items():
        missing = _unlabelled(page)
        assert not missing, f"{name}: fields without a label: {missing}"


def test_no_inline_script_or_event_attributes_on_any_page() -> None:
    for name, page in _all_pages().items():
        parsed = _fields(page)
        assert not parsed.handlers, f"{name}: on* attributes {parsed.handlers}"
        code = [s for s in parsed.scripts if s.get("type") != "application/json"]
        assert all(s.get("src") for s in code), f"{name}: inline script"


def test_every_admin_page_loads_the_shared_script() -> None:
    for name, page in _all_pages().items():
        if name == "login":
            continue
        assert page.count(SHARED_TAG) == 1, name
    assert '<script src="/static/login.js" defer></script>' in render_login()
    assert "admin-forms.js" not in render_login()  # behind the login, so not loadable there


def test_no_helper_says_up_to() -> None:
    for name, page in _all_pages().items():
        assert "up to" not in page.lower(), name


def test_text_fields_carry_their_checks() -> None:
    pages = _all_pages()
    assert 'data-check="digits:17-20"' in pages["admins"]
    assert 'data-check="required"' in pages["dj_add"] and 'data-check="link"' in pages["dj_add"]
    assert 'data-check="int:1-100"' in pages["booking"]
    assert 'data-check="int:0-10080"' in pages["booking"]
    assert 'data-check="int:0-365"' in pages["ann_general"]
    assert 'data-check="hhmm"' in pages["ann_general"]
    assert 'data-check="digits"' in pages["announcements"]  # channel ID
    assert 'data-check="digits"' in pages["poster"]
    assert 'data-check="int:1-52"' in pages["schedule"]
    assert "data-count" in pages["event_edit"] and 'maxlength="300"' in pages["event_edit"]
    assert pages["ann_general"].count("data-count") == 1
    assert pages["ann_start"].count("data-count") == 1
    assert "data-placeholders=" in pages["ann_general"]
    assert "data-placeholders=" in pages["ann_start"]
    assert 'data-file="image"' in pages["dj_add"] and 'data-file="font"' in pages["poster"]
    assert 'data-file="gz"' in pages["backup"]
    assert 'type="password"' in pages["login"] and "data-reveal" in pages["login"]
    assert "max. 40 characters" in pages["schedule"]


def test_labeled_input_is_valid_markup_with_the_helper_outside_the_label() -> None:
    from bot.web.pages import labeled_input

    html_ = labeled_input("name", "DJ name", "<x>", helper="Required", check="required")
    assert "<div" not in html_.split("<label")[1].split("</label>")[0]  # nothing inside
    assert '<label for="f-name">DJ name</label>' in html_
    assert 'id="f-name"' in html_ and 'aria-describedby="f-name-h"' in html_
    assert '<small data-helper id="f-name-h">Required</small>' in html_
    assert 'value="&lt;x&gt;"' in html_


def test_shared_script_builds_no_html_from_strings() -> None:
    static = Path(__file__).resolve().parents[2] / "bot" / "web" / "static"
    for name in ("admin-forms.js", "login.js"):
        text = (static / name).read_text(encoding="utf-8")
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            assert bad not in text, (name, bad)
    forms = (static / "admin-forms.js").read_text(encoding="utf-8")
    from bot.services.dj_validation import HOST_WARNING, SHAPE_WARNING

    assert HOST_WARNING in forms and SHAPE_WARNING in forms


def test_hidden_rows_stay_hidden_without_javascript() -> None:
    # .row sets display:flex, which would beat the browser's [hidden] rule.
    from bot.web.pages import CSS

    assert "[hidden]{display:none!important}" in CSS


def test_sub_pages_share_one_top_bar() -> None:
    from bot.web.pages import _sub_head

    head = _sub_head("tok")
    assert 'action="/logout"' in head and 'name="csrf" value="tok"' in head
    assert '<a class="btn g back" href="/">\u2190 Back to the overview</a>' in head
    dj_head = _sub_head("tok", "/djs", "Back to the DJ list")
    assert 'href="/djs">\u2190 Back to the DJ list' in dj_head


def test_digits_rule_refuses_ids_from_2_pow_63() -> None:
    from pathlib import Path

    js = Path("bot/web/static/admin-forms.js").read_text()
    assert '"9223372036854775807"' in js


# --- rule lists redesign (B11) ----------------------------------------------------------


def _rules_data(rules, event=None):
    from bot.web.service import AnnouncementPageData

    base = _ann_data()
    return AnnouncementPageData(base.settings, list(rules), event)


def test_schedule_rules_card_heading_count_and_rows() -> None:
    from bot.services.schedule_rules import Rule
    from bot.web.pages import render_schedule
    from bot.web.schedule_page import RuleView

    views = [
        RuleView(
            Rule(1, "genre", "Techno", 2, datetime.date(2026, 12, 5)),
            "Rave Night \u00b7 05.12.2026",
        ),
        RuleView(
            Rule(2, "location", "Warehouse 9", 4, datetime.date(2026, 12, 12)),
            "Rave Night \u00b7 12.12.2026",
        ),
    ]
    page = render_schedule(_schedule_overview(views), [], "t")
    assert 'Rules <span class="rcount">2 rules</span>' in page
    assert '<ol class="rlist">' in page and page.count('<span class="num">') == 2
    assert "<b>Genre \u2192 Techno</b>" in page
    assert "every 2nd event \u00b7 starting with Rave Night \u00b7 05.12.2026" in page
    assert "every 4th event" in page
    assert 'class="btn g sm" href="/schedule/rules/1/edit"' in page
    assert 'class="btn red sm" href="/schedule/rules/2/remove"' in page
    assert '<div class="af"><button class="btn" type="submit">Add rule</button></div>' in page


def test_schedule_rules_singular_every_and_empty_state() -> None:
    from bot.services.schedule_rules import Rule
    from bot.web.pages import render_schedule
    from bot.web.schedule_page import RuleView

    one = RuleView(Rule(1, "genre", "House", 1, datetime.date(2026, 12, 5)), "X")
    page = render_schedule(_schedule_overview([one]), [], "t")
    assert "1 rule</span>" in page and "every event \u00b7 starting with X" in page
    empty = render_schedule(_schedule_overview(), [], "t")
    assert "0 rules</span>" in empty and '<div class="empty">' in empty
    assert "keep the defaults" in empty and "<ol" not in empty


def test_ordinals() -> None:
    from bot.web.pages import _every_text

    got = [_every_text(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 52)]
    assert got == [
        "every event", "every 2nd event", "every 3rd event", "every 4th event",
        "every 11th event", "every 12th event", "every 13th event", "every 21st event",
        "every 22nd event", "every 52nd event",
    ]


def test_announcement_rules_card_rows_with_upcoming_event() -> None:
    from bot.db.announcements import AnnouncementRule
    from bot.web.pages import _ann_rules_card

    ev = _event()
    rules = [
        AnnouncementRule(1, 3, datetime.time(18, 0), datetime.datetime(2026, 1, 1)),
        AnnouncementRule(2, 1, datetime.time(20, 0), datetime.datetime(2026, 1, 1)),
        AnnouncementRule(3, 0, datetime.time(9, 5), datetime.datetime(2026, 1, 1)),
    ]
    card = _ann_rules_card(_rules_data(rules, ev), "t", None)
    assert 'Posting rules <span class="rcount">3 rules</span>' in card
    assert "<b>3 days before \u00b7 18:00</b>" in card
    assert "<b>1 day before \u00b7 20:00</b>" in card
    assert "<b>On the day \u00b7 09:05</b>" in card
    day = ev.date
    first = day - datetime.timedelta(days=3)
    posted = first.strftime("%a %d.%m.")
    assert f"{ev.event_id} {day.strftime('%d.%m.')} \u2192 posted {posted} 18:00" in card
    assert 'href="/announcements/rules/1/edit"' in card and "btn g sm" in card
    assert '<div class="af"><button class="btn" type="submit">Add rule</button></div>' in card
    assert "0 days means on the day of the event" in card or "number of days" in card


def test_announcement_rules_without_event_and_empty() -> None:
    from bot.db.announcements import AnnouncementRule
    from bot.web.pages import _ann_rules_card

    rule = AnnouncementRule(1, 3, datetime.time(18, 0), datetime.datetime(2026, 1, 1))
    assert "No upcoming event" in _ann_rules_card(_rules_data([rule]), "t", None)
    empty = _ann_rules_card(_rules_data([]), "t", None)
    assert "0 rules</span>" in empty and "Nothing is posted before events" in empty
    one = _ann_rules_card(_rules_data([rule]), "t", None)
    assert "1 rule</span>" in one


def test_action_rows_are_right_aligned_with_cancel_on_the_left() -> None:
    from bot.web.pages import _page

    page = _page("")
    assert ".actions{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end;" in page
    assert ".actions .cancel{order:-1;margin-right:auto}" in page


def test_back_button_follows_the_top_back_link_and_only_on_sub_pages() -> None:
    from bot.web.pages import _page, _sub_head

    page = _page(_sub_head("tok", "/djs", "Back to the DJ list") + "<p>x</p>")
    assert page.endswith(
        '<p>x</p><div class="backbar"><a class="btn g" href="/djs">\u2190 Back</a></div>'
        "</main></body></html>"
    )
    assert page.count('href="/djs"') == 2
    assert "backbar" not in _page("<p>overview without a back link</p>").split("</style>")[1]


def test_top_back_link_is_a_button_like_the_bottom_one() -> None:
    from bot.web.overview import render_admins

    page = render_admins([_row()], "tok")
    top = page.split('class="btn g back"')[0]
    assert top.endswith("<a ")
    assert 'class="btn g back" href="/">← Back to the overview</a>' in page
    assert 'class="back"' not in page
    assert '<a class="btn g" href="/">← Back</a>' in page  # bottom button unchanged


def test_toggle_renders_a_switch_checkbox() -> None:
    on = toggle("x", "A <b> label", True)
    off = toggle("x", "A <b> label", False)
    assert 'role="switch"' in on and 'name="x"' in on and 'value="on"' in on
    assert " checked" in on
    assert " checked" not in off
    assert "A &lt;b&gt; label" in on and "<b>" not in on
    assert 'data-x="1"' in toggle("x", "l", False, attrs='data-x="1"')


def test_every_page_carries_the_toggle_css() -> None:
    assert ".tgl-track" in render_login()


def test_disabled_buttons_look_disabled() -> None:
    from bot.web.pages import CSS

    assert ".btn:disabled{opacity:.45;cursor:not-allowed}" in CSS
