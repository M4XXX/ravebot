"""aiohttp application for the admin page: routes, session and security middlewares.

Notes:
- The page is served over plain http, or over https only with ``ADMIN_PAGE_HTTPS`` (see
  ``bot.web.tls``); the session cookie carries ``Secure`` in the second case. It is always
  ``HttpOnly``, ``SameSite=Strict`` and signed. No HSTS header: browsers apply it to the
  whole host, so it would break other pages on the same server.
- Sessions are stateless signed tokens, so logout clears the cookie in the browser only;
  a copied token stays valid until it expires.
- The throttle key is ``request.remote`` only; ``X-Forwarded-For`` is never trusted.
- The app accepts bodies up to ``MAX_BACKUP`` for the backup upload only; the security
  middleware lowers every other request to ``MAX_DJ_UPLOAD`` (the DJ import file),
  ``MAX_UPLOAD`` (logo forms) or ``MAX_BODY``.
- Backup import, rebuild and the import retry are awaited in the request (aiohttp keeps
  serving other requests and the bot keeps running); the service holds no database
  connection across them.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import logging
import math
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode

from aiohttp import web
from multidict import MultiDictProxy

from bot.results import Change
from bot.services import schedule_settings
from bot.services.admin_management import RIGHTS_UNREADABLE
from bot.services.announcement_template import GENERAL, START
from bot.services.dj_admin import BOTH_TEXT, DjResult, parse_discord_id
from bot.services.dj_transfer_file import MAX_DJ_FILE
from bot.services.history import OWNER
from bot.services.schedule_settings import GridSettings, SchedulePlan
from bot.ui import texts
from bot.web.admin_rights_page import render_admin_rights
from bot.web.auth import (
    COOKIE_NAME,
    SESSION_LIFETIME_SECONDS,
    LoginThrottle,
    SessionManager,
    check_password,
)
from bot.web.discord_events_page import SCRIPT_PATH as DE_SCRIPT
from bot.web.discord_events_page import render_discord_events
from bot.web.dj_applications_page import render_dj_applications
from bot.web.overview import (
    OverviewFacts,
    build_alerts,
    build_tiles,
    render_admins,
    render_data,
    render_overview,
    render_sync,
)
from bot.web.pages import (
    FORMS_SCRIPT,
    ICON_PATH,
    LOGIN_SCRIPT,
    issue_choice_ok,
    render_announcements,
    render_announcements_general,
    render_announcements_start,
    render_apply,
    render_backup_import,
    render_booking_rules,
    render_confirm_delete_dj,
    render_confirm_issue,
    render_confirm_rebuild,
    render_confirm_recreate,
    render_confirm_remove,
    render_confirm_remove_announcement_rule,
    render_confirm_remove_rule,
    render_confirm_resync,
    render_confirm_retry_import,
    render_dj_form,
    render_djs,
    render_edit_announcement_rule,
    render_edit_event,
    render_edit_rule,
    render_login,
    render_notice,
    render_schedule,
    render_schedule_confirm,
    safe_url,
)
from bot.web.schedule_page import (
    CLEAN_OFF,
    CLEAN_ON,
    SCHEDULE_CHANGED,
    drops_from_choices,
    earlier_choices,
    plan_digest,
)
from bot.web.service import (
    ANN_KINDS,
    ANN_RULE_ADDED,
    ANN_RULE_NOT_FOUND,
    ANN_RULE_REMOVED,
    ANN_RULE_UPDATED,
    ANN_SETTINGS_RULE,
    ANN_SETTINGS_SAVED,
    DE_FONT_RESET,
    DE_FONT_SAVED,
    DE_FONT_UNKNOWN,
    DE_SETTINGS_SAVED,
    DE_TEMPLATE_RESET,
    DE_TEMPLATE_SAVED,
    DJA_SAVED,
    FORMAT_MESSAGE,
    ActionResult,
    ann_template_reset,
    ann_template_saved,
    normalize_newlines,
)

logger = logging.getLogger(__name__)

MAX_BODY = 4096
MAX_UPLOAD = 6 * 1024 * 1024  # a DJ logo (up to 5 MB) plus the other form fields
MAX_BACKUP = 512 * 1024 * 1024  # a backup file for /backup/import
BACKUP_PATH = "/backup/import"
APPLY_PATH = "/schedule/apply"
MAX_APPLY = 64 * 1024  # 104 changes (52 events x 2 fields) as shown and pick fields
SETTINGS_CONFIRM_PATH = "/schedule/settings/confirm"
MAX_SETTINGS_CONFIRM = 16 * 1024  # one keep_<n> choice per rule conflict
DJ_IMPORT_PATH = "/djs/import"
MAX_DJ_UPLOAD = MAX_DJ_FILE + 64 * 1024  # the DJ export file plus the form fields
DJ_EXPORT_PATH = "/djs/export"
DJ_APPLY_PATH = "/djs/import/apply"
# The DJ export form (one dj=<id> per ticked DJ, about 2900 member IDs fit) and the
# import apply form (one choice_<ref> per collision, at most MAX_DJS)
MAX_DJ_FORM = 64 * 1024
UPLOAD_PATHS = frozenset(
    {
        "/djs/add", "/djs/edit", "/djs/preview/poster", "/poster/assets/add", BACKUP_PATH,
        DJ_IMPORT_PATH,
    }
)
# A template of up to 6000 characters, url-encoded: a BMP character of 3 UTF-8 bytes becomes
# 9 bytes (%XX%XX%XX), so 6000 characters need at most 54000 bytes of the 64 KiB
MAX_TEMPLATE = 64 * 1024
DE_TEMPLATE_CHECK = "/discord-events/template/check"
DE_TEMPLATE_SAVE = "/discord-events/template/save"
DE_PREVIEW = "/discord-events/preview"
DE_FONT = "/discord-events/font"
TEMPLATE_PATHS = frozenset(
    f"/announcements/templates/{kind}/{action}"
    for kind in ANN_KINDS
    for action in ("check", "save")
) | {
    "/poster/preview",
    "/poster/template/save",
    "/poster/template/reset",
    "/poster/presets/save",
    "/poster/presets/update",
    DE_TEMPLATE_CHECK,
    DE_TEMPLATE_SAVE,
    DE_PREVIEW,
}
_DONE_TEXT = {
    "defaults-saved": "The defaults are saved.",
    "rule-added": "The rule was added.",
    "rule-updated": "The rule was updated.",
    "rule-removed": "The rule was removed.",
    "event-saved": "The event was saved.",
    "applied": "The changes were applied.",
    "saved": "Booking rules saved.",
    "kept": texts.APPLY_KEPT,
    "settings": schedule_settings.SAVED,
    "settings-later": schedule_settings.SAVED_EVENTS_LATER,
    "clean-on": CLEAN_ON,
    "clean-off": CLEAN_OFF,
}
# Announcements page: ?done= keys and their fixed texts (nothing user-made is echoed)
_ANN_DONE = {
    "settings-saved": ANN_SETTINGS_SAVED,
    "settings-rule": ANN_SETTINGS_RULE,
    "rule-added": ANN_RULE_ADDED,
    "rule-updated": ANN_RULE_UPDATED,
    "rule-removed": ANN_RULE_REMOVED,
    **{f"{kind}-saved": ann_template_saved(kind) for kind in ANN_KINDS},
    **{f"{kind}-reset": ann_template_reset(kind) for kind in ANN_KINDS},
}
_ANN_DONE_KEYS = {text: key for key, text in _ANN_DONE.items()}
# Discord events page: ?done= keys and their fixed texts
_DE_DONE = {
    "settings-saved": DE_SETTINGS_SAVED,
    "template-saved": DE_TEMPLATE_SAVED,
    "template-reset": DE_TEMPLATE_RESET,
    "font-saved": DE_FONT_SAVED,
    "font-reset": DE_FONT_RESET,
}
_DE_DONE_KEYS = {text: key for key, text in _DE_DONE.items()}
# DJ applications page: ?done= keys and their fixed texts
_DJA_DONE = {"saved": DJA_SAVED, "cleared": texts.DJ_REVIEW_CLEARED_REPLY}
_DJA_DONE_KEYS = {text: key for key, text in _DJA_DONE.items()}
NO_TEMPLATE_TEXT = "The template text is missing. Reload the page and try again."
ADMIN_NAME = "The admin page"
WRONG_PASSWORD = "Wrong password."
OWNER_MESSAGE = "Owners can only be changed with ADMIN_USER_IDS."
NOT_ADDED_MESSAGE = "This person is not an added admin."
NO_DJ_MESSAGE = "There is no DJ with this ID."
BOOKINGS_FAILED = "Could not read the bookings. Try again."
CSRF_MESSAGE = "This form has expired. Go back, reload the page and try again."
NO_BACKUP_FILE = "Choose a backup file to restore."
EXPORT_FAILED = "The backup could not be made. Try again or check the bot log."
NO_ISSUE_MESSAGE = "This conflict or warning is no longer open."
_ADMINS_DONE = {"defaults-saved": "The default rights are saved."}
_RIGHTS_DONE = {
    "saved": "The rights are saved.",
    "reset": "This admin uses the default rights again.",
}
WRONG_CHOICE_MESSAGE = "This choice does not fit this entry."

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; connect-src 'self'; "
        "img-src 'self' blob: https://cdn.discordapp.com; style-src 'unsafe-inline'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
}

# The login page's password toggle is public (the page has no session yet); it holds no
# data and only switches the field type. The shared field script stays behind the login.
_PUBLIC = {
    ("GET", "/login"), ("HEAD", "/login"), ("POST", "/login"),
    ("GET", LOGIN_SCRIPT), ("HEAD", LOGIN_SCRIPT),
    ("GET", ICON_PATH), ("HEAD", ICON_PATH),
    ("GET", "/favicon.ico"), ("HEAD", "/favicon.ico"),
}
_STATIC = Path(__file__).resolve().parent / "static"
_SAFE_METHODS = {"GET", "HEAD"}
_ERROR_TEXT = {
    400: "The request could not be read.",
    404: "Page not found.",
    405: "This action is not available here.",
    413: "The request is too large.",
}

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def _html(body: str, status: int = 200) -> web.Response:
    return web.Response(text=body, status=status, content_type="text/html", charset="utf-8")


def _script_handler(path: str) -> Handler:
    """Serve one file of bot/web/static, read once when the app is built."""
    text = (_STATIC / path.rsplit("/", 1)[-1]).read_text(encoding="utf-8")

    async def get_script(request: web.Request) -> web.Response:
        return web.Response(text=text, content_type="text/javascript", charset="utf-8")

    return get_script


def _ok_json(result: ActionResult, status: int) -> web.Response:
    return web.json_response({"ok": result.ok, "message": result.message}, status=status)


def _redirect(location: str) -> web.Response:
    return web.Response(status=303, headers={"Location": location})


def _from_http_exception(exc: web.HTTPException) -> web.Response:
    location = getattr(exc, "location", None)
    if 300 <= exc.status < 400 and location is not None:
        return _redirect(str(location))
    text = _ERROR_TEXT.get(exc.status, "Something went wrong.")
    resp = _html(render_notice(text), exc.status)
    if "Allow" in exc.headers:
        resp.headers["Allow"] = exc.headers["Allow"]
    return resp


@web.middleware
async def security_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    try:
        if request.method not in _SAFE_METHODS:
            length = request.content_length or 0
            body_max = MAX_BODY
            if request.path == APPLY_PATH:
                body_max = MAX_APPLY
            elif request.path == SETTINGS_CONFIRM_PATH:
                body_max = MAX_SETTINGS_CONFIRM
            elif request.path in TEMPLATE_PATHS:
                body_max = MAX_TEMPLATE
            elif request.path in (DJ_EXPORT_PATH, DJ_APPLY_PATH):
                body_max = MAX_DJ_FORM
            if request.path not in UPLOAD_PATHS and (
                length > body_max
                or "chunked" in request.headers.get("Transfer-Encoding", "").lower()
            ):
                raise web.HTTPRequestEntityTooLarge(max_size=body_max, actual_size=length)
            limit = MAX_UPLOAD
            if request.path == BACKUP_PATH:
                limit = MAX_BACKUP
            elif request.path == DJ_IMPORT_PATH:
                limit = MAX_DJ_UPLOAD
            if length > limit:
                raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=length)
            if limit != MAX_BACKUP:
                # The app allows MAX_BACKUP for the backup upload; every other body
                # (also a chunked logo upload) is read with the smaller limit.
                request = request.clone(client_max_size=limit)
        resp = await handler(request)
    except web.HTTPException as exc:
        resp = _from_http_exception(exc)
    except Exception:
        logger.exception("Admin page request failed: %s %s", request.method, request.path)
        resp = _html(render_notice("Something went wrong. Try again."), 500)
    resp.headers.update(SECURITY_HEADERS)
    return resp


async def _read_form(request: web.Request) -> MultiDictProxy[Any]:
    """The parsed form; 413 for oversized bodies, 400 for malformed ones."""
    try:
        return await request.post()
    except web.HTTPException:
        raise
    except Exception:
        raise web.HTTPBadRequest() from None


def _field(form: MultiDictProxy[Any], name: str) -> str | None:
    value = form.get(name)
    return value if isinstance(value, str) else None


def _notion_problem(service: Any) -> str | None:
    """The Notion problem of the service (test fakes may not have the method)."""
    getter = getattr(service, "notion_problem", None)
    return cast("str | None", getter()) if callable(getter) else None


async def _sync_status(service: Any) -> Any:
    """The sync status for the dashboard, or None (test fakes, failed read)."""
    getter = getattr(service, "sync_status", None)
    if not callable(getter):
        return None
    try:
        return await cast(Any, getter)()
    except Exception:
        logger.warning("Could not read the sync status for the admin page", exc_info=True)
        return None


async def _overview_facts(service: Any) -> OverviewFacts:
    """The landing page values, or empty ones (test fakes, failed read)."""
    getter = getattr(service, "overview", None)
    if not callable(getter):
        return OverviewFacts()
    try:
        facts: OverviewFacts = await getter()  # pyright: ignore[reportGeneralTypeIssues]
        return facts
    except Exception:
        logger.warning("Could not read the landing page values", exc_info=True)
        return OverviewFacts()


def _backup_filename() -> str:
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d-%H%M%S")
    return f"ravebot-{stamp}.ravebot.json.gz"


async def _upload_bytes(form: MultiDictProxy[Any], name: str) -> bytes | None:
    """The uploaded file (aiohttp keeps it in a temporary file until read), or None."""
    value = form.get(name)
    file = getattr(value, "file", None)
    if file is None or not getattr(value, "filename", ""):
        return None
    try:
        data = await asyncio.to_thread(file.read)
    finally:
        await asyncio.to_thread(file.close)
    return data or None


def _right_keys(form: MultiDictProxy[Any]) -> list[str]:
    """The right keys of the switched on switches (the service ignores unknown keys)."""
    return [value for value in form.getall("right", []) if isinstance(value, str)]


async def _default_rights(service: Any) -> tuple[dict[str, bool] | None, bool]:
    """(the default rights, unreadable) for the Admins page tile."""
    try:
        defaults = await service.default_rights()
    except Exception:
        logger.warning("Could not read the default rights for the admin page", exc_info=True)
        return None, True
    return defaults, defaults is None


def history_key(request: web.Request) -> str:
    """The admin history key of the route: ``web:<METHOD> <canonical path>``."""
    resource = request.match_info.route.resource
    path = resource.canonical if resource is not None else request.path
    return f"web:{request.method} {path}"


async def record_change(service: Any, request: web.Request, change: Change | None) -> None:
    """Record what a route changed, as the owner, under the route's key. Nothing happens
    without a change or without a recorder (test fakes); never raises."""
    if change is None:
        return
    recorder = getattr(service, "record_history", None)
    if not callable(recorder):
        return
    values = {
        name: value
        for name, value in (("old", change.old), ("new", change.new), ("count", change.count))
        if value is not None
    }
    try:
        await cast(Any, recorder)(OWNER, history_key(request), change.summary, **values)
    except Exception:
        logger.exception("History: recording %s failed", request.path)


def dj_change(action: str, result: DjResult) -> Change | None:
    """The history entry of a DJ add, edit or delete from the shared DJ service's result."""
    if not result.ok or not result.dj_name:
        return None
    if action == "add":
        return Change(f"added DJ {result.dj_name}")
    if action == "delete":
        return Change(f"removed DJ {result.dj_name}", count=result.count or None)
    if not result.changes:  # the shared service lists only the fields that changed
        return None
    one = result.changes[0] if len(result.changes) == 1 else None
    return Change(
        f"changed {', '.join(c[0] for c in result.changes)} of DJ {result.dj_name}",
        one[1] if one else None,
        one[2] if one else None,
    )


def _maintenance(service: Any) -> ActionResult | None:
    """The refusal for a write while an import replaces the data, or None."""
    getter = getattr(service, "maintenance", None)
    text = cast("str | None", getter()) if callable(getter) else None
    return ActionResult(False, text) if text else None


def _logo_bytes(form: MultiDictProxy[Any]) -> bytes | None:
    """The uploaded logo file, or None when no file was chosen."""
    value = form.get("logo")
    file = getattr(value, "file", None)
    if file is None or not getattr(value, "filename", ""):
        return None
    return file.read() or None


_DJ_FIELDS = ("name", "link", "alt_link", "vrchat", "discord_id", "discord_name")


def _dj_values(form: MultiDictProxy[Any]) -> dict[str, str]:
    return {name: (_field(form, name) or "") for name in _DJ_FIELDS}


_RULE_FIELDS = (
    "slot_limit_enabled",
    "slot_limit_max",
    "cancel_cutoff_enabled",
    "cancel_cutoff_minutes",
)


def _sched_values(form: MultiDictProxy[Any], *names: str) -> dict[str, str]:
    return {name: (_field(form, name) or "") for name in names}


def _settings_values(form: MultiDictProxy[Any]) -> dict[str, str]:
    """The Schedule tile's fields; ``enabled`` is only present when the switch is on."""
    values = _sched_values(form, "interval", "first_date", "lookahead")
    if "enabled" in form:
        values["enabled"] = "on"
    return values


def _keep_choices(form: MultiDictProxy[Any]) -> dict[int, str]:
    """keep_<conflict index> radio values of the confirmation step."""
    choices: dict[int, str] = {}
    for key, value in form.items():
        index = key.removeprefix("keep_")
        if (
            index != key
            and index.isascii()
            and index.isdigit()
            and len(index) <= 6
            and isinstance(value, str)
        ):
            choices[int(index)] = value
    return choices


def create_app(
    service: Any,
    password: str,
    *,
    sessions: SessionManager | None = None,
    throttle: LoginThrottle | None = None,
    fail_delay: float = 0.5,
    cookie_name: str = COOKIE_NAME,
    secure_cookie: bool = False,
) -> web.Application:
    """Build the admin page app. ``service`` is an ``AdminPageService`` (or a compatible fake)."""
    placeholder_icon = (_STATIC / "icon.png").read_bytes()
    sessions = sessions if sessions is not None else SessionManager()
    throttle = throttle if throttle is not None else LoginThrottle()

    @web.middleware
    async def session_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
        session = sessions.verify(request.cookies.get(cookie_name))
        if (request.method, request.path) in _PUBLIC:
            request["session"] = session
            return await handler(request)
        if session is None:
            return _redirect("/login")
        request["session"] = session
        if request.method not in _SAFE_METHODS:
            form = await _read_form(request)
            if not sessions.csrf_ok(session, _field(form, "csrf")):
                return _html(render_notice(CSRF_MESSAGE), 403)
        return await handler(request)

    async def dashboard(
        request: web.Request, message: ActionResult | None = None, status: int = 200
    ) -> web.Response:
        rows = await service.list_admins()
        problem = _notion_problem(service)
        sync = await _sync_status(service)
        paused = getattr(service, "maintenance", None)
        facts = await _overview_facts(service)
        page = render_overview(
            service.server_info(),
            facts.permissions,
            build_tiles(len(rows), facts, sync),
            build_alerts(sync, problem, bool(paused()) if callable(paused) else False),
            request["session"].csrf,
            message,
        )
        return _html(page, status)

    async def get_icon(request: web.Request) -> web.Response:
        """The tab icon: the server's icon for a logged-in admin when it has one, else the
        RaveBot placeholder. Without a session the placeholder is all anyone gets, so the
        public route does not reveal the server (the CDN URL holds the server ID)."""
        getter = getattr(service, "server_info", None)
        info = getter() if callable(getter) and request["session"] is not None else None
        icon_url = safe_url(getattr(info, "icon_url", None))
        if icon_url:
            url = re.sub(r"([?&])size=\d+", "", icon_url).rstrip("?&")
            url += ("&" if "?" in url else "?") + "size=64"
            return web.Response(
                status=302, headers={"Location": url, "Cache-Control": "private, max-age=300"}
            )
        return web.Response(
            body=placeholder_icon, content_type="image/png",
            headers={"Cache-Control": "private, max-age=300"},
        )

    async def get_login(request: web.Request) -> web.Response:
        if request["session"] is not None:
            return _redirect("/")
        return _html(render_login())

    async def post_login(request: web.Request) -> web.Response:
        key = request.remote or "unknown"
        # Read the body first. From blocked_for to record_failure/record_success there
        # is no await, so parallel requests cannot all pass the block check at once.
        given = _field(await _read_form(request), "password")
        blocked = throttle.blocked_for(key)
        if blocked > 0:
            minutes = max(1, math.ceil(blocked / 60))
            unit = "minute" if minutes == 1 else "minutes"
            error = f"Too many attempts. Try again in {minutes} {unit}."
            await asyncio.sleep(fail_delay)
            return _html(render_login(error), 429)
        if given is None:
            return _html(render_login("Enter the password."), 400)
        if not check_password(given, password):
            throttle.record_failure(key)
            logger.info("Admin page login failed from %s", key)
            await asyncio.sleep(fail_delay)
            return _html(render_login(WRONG_PASSWORD), 401)
        throttle.record_success(key)
        token, _ = sessions.create()
        resp = _redirect("/")
        resp.set_cookie(
            cookie_name,
            token,
            max_age=SESSION_LIFETIME_SECONDS,
            path="/",
            httponly=True,
            samesite="Strict",
            secure=secure_cookie,
        )
        return resp

    async def post_logout(request: web.Request) -> web.Response:
        sessions.revoke(request.cookies.get(cookie_name))
        resp = _redirect("/login")
        resp.del_cookie(
            cookie_name, path="/", httponly=True, samesite="Strict", secure=secure_cookie
        )
        return resp

    async def get_index(request: web.Request) -> web.Response:
        return await dashboard(request)

    async def admins_page(
        request: web.Request, message: ActionResult | None = None, status: int = 200
    ) -> web.Response:
        rows = await service.list_admins()
        defaults, unreadable = await _default_rights(service)
        page = render_admins(rows, request["session"].csrf, message, defaults, unreadable)
        return _html(page, status)

    async def get_admins(request: web.Request) -> web.Response:
        done = _ADMINS_DONE.get(request.query.get("done", ""))
        return await admins_page(request, ActionResult(True, done) if done else None)

    async def data_page(
        request: web.Request, message: ActionResult | None = None, status: int = 200
    ) -> web.Response:
        sync = await _sync_status(service)
        return _html(render_data(sync, request["session"].csrf, message), status)

    async def get_data(request: web.Request) -> web.Response:
        return await data_page(request)

    async def sync_page(
        request: web.Request, message: ActionResult | None = None, status: int = 200
    ) -> web.Response:
        sync = await _sync_status(service)
        unreadable = sync is None and callable(getattr(service, "sync_status", None))
        page = render_sync(sync, request["session"].csrf, message, unreadable)
        return _html(page, status)

    async def get_sync(request: web.Request) -> web.Response:
        return await sync_page(request)

    async def get_remove(request: web.Request) -> web.Response:
        raw = request.query.get("id", "")
        row = await service.admin_row(raw)
        if row is None:
            return await admins_page(request, ActionResult(False, NOT_ADDED_MESSAGE), 400)
        if row.is_owner:
            return await admins_page(request, ActionResult(False, OWNER_MESSAGE), 400)
        return _html(render_confirm_remove(row, request["session"].csrf))

    async def post_action(
        request: web.Request, action: Callable[[str], Awaitable[ActionResult]]
    ) -> web.Response:
        raw = _field(await _read_form(request), "id")
        if raw is None:
            return await admins_page(request, ActionResult(False, FORMAT_MESSAGE), 400)
        result = await action(raw)
        await record_change(service, request, result.change)
        return await admins_page(request, result, 200 if result.ok else 400)

    async def post_add(request: web.Request) -> web.Response:
        return await post_action(request, service.add_admin)

    async def post_remove(request: web.Request) -> web.Response:
        return await post_action(request, service.remove_admin)

    # --- admin rights ---

    async def rights_page(
        request: web.Request, raw: str, message: ActionResult | None = None, status: int = 200
    ) -> web.Response:
        """The edit page of an added admin; the Admins page with a message otherwise."""
        row = await service.admin_row(raw)
        if row is None:
            fallback = message or ActionResult(False, NOT_ADDED_MESSAGE)
            return await admins_page(request, fallback, 400)
        if row.is_owner:
            return await admins_page(request, message or ActionResult(False, OWNER_MESSAGE), 400)
        defaults = await service.default_rights()
        if defaults is None:
            unreadable = message or ActionResult(False, RIGHTS_UNREADABLE)
            return await admins_page(request, unreadable, 503)
        custom = service.custom_rights(row.info.user_id)
        page = render_admin_rights(row, custom, defaults, request["session"].csrf, message)
        return _html(page, status)

    async def get_rights(request: web.Request) -> web.Response:
        done = _RIGHTS_DONE.get(request.query.get("done", ""))
        message = ActionResult(True, done) if done else None
        return await rights_page(request, request.query.get("id", ""), message)

    async def rights_action(
        request: web.Request,
        action: Callable[[str, MultiDictProxy[Any]], Awaitable[ActionResult]],
        done: str,
    ) -> web.Response:
        form = await _read_form(request)
        raw = (_field(form, "id") or "").strip()
        if refused := _maintenance(service):
            return await rights_page(request, raw, refused, 503)
        result = await action(raw, form)
        await record_change(service, request, result.change)
        if result.ok:
            return _redirect("/admins/rights?" + urlencode({"id": raw, "done": done}))
        return await rights_page(request, raw, result, 400)

    async def post_rights(request: web.Request) -> web.Response:
        async def save(raw: str, form: MultiDictProxy[Any]) -> ActionResult:
            return cast(
                ActionResult,
                await service.save_admin_rights(
                    raw, _right_keys(form), _field(form, "version") or ""
                ),
            )

        return await rights_action(request, save, "saved")

    async def post_rights_reset(request: web.Request) -> web.Response:
        async def reset(raw: str, form: MultiDictProxy[Any]) -> ActionResult:
            return cast(ActionResult, await service.use_default_rights(raw))

        return await rights_action(request, reset, "reset")

    async def post_default_rights(request: web.Request) -> web.Response:
        form = await _read_form(request)
        if refused := _maintenance(service):
            return await admins_page(request, refused, 503)
        result = await service.save_default_rights(
            _right_keys(form), _field(form, "version") or ""
        )
        await record_change(service, request, result.change)
        if result.ok:
            return _redirect("/admins?done=defaults-saved#defaults")
        status = 503 if result.message == RIGHTS_UNREADABLE else 400
        return await admins_page(request, result, status)

    # --- DJ list ---

    async def djs_page(
        request: web.Request,
        message: ActionResult | None = None,
        status: int = 200,
        query: str = "",
    ) -> web.Response:
        rows = await service.djs.list_djs()
        return _html(render_djs(rows, request["session"].csrf, message, query), status)

    async def get_djs(request: web.Request) -> web.Response:
        done = ActionResult(True, "Added the DJ.") if request.query.get("done") == "added" else None
        return await djs_page(request, done, query=request.query.get("q", "")[:80])

    async def dj_add_page(
        request: web.Request,
        message: ActionResult | None = None,
        status: int = 200,
        values: dict[str, str] | None = None,
    ) -> web.Response:
        page = render_dj_form(request["session"].csrf, message=message, values=values)
        return _html(page, status)

    async def get_dj_add(request: web.Request) -> web.Response:
        return await dj_add_page(request)

    async def post_dj_add(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await dj_add_page(request, refused, 503)
        form = await _read_form(request)
        values = _dj_values(form)
        raw_discord = values["discord_id"].strip()
        if raw_discord and values["discord_name"].strip():
            return await dj_add_page(request, ActionResult(False, BOTH_TEXT), 400, values)
        discord_id = parse_discord_id(raw_discord) if raw_discord else None
        if raw_discord and discord_id is None:
            return await dj_add_page(request, ActionResult(False, FORMAT_MESSAGE), 400, values)
        result = await service.djs.add_dj(
            admin_name=ADMIN_NAME,
            name=values["name"],
            link=values["link"],
            alt_link=values["alt_link"],
            vrchat=values["vrchat"],
            discord_id=discord_id,
            logo=_logo_bytes(form),
            discord_name=values["discord_name"] or None,
        )
        await record_change(service, request, dj_change("add", result))
        if not result.ok:
            return await dj_add_page(request, ActionResult(False, result.message), 400, values)
        if result.warnings:
            # Warnings are free text, so they are shown now instead of in a redirect URL.
            return await djs_page(request, ActionResult(True, result.message, result.warnings))
        return _redirect("/djs?done=added")

    async def _dj_or_none(raw: str | None) -> dict | None:
        try:
            dj_id = int(raw or "")
        except ValueError:
            return None
        return await service.djs.get_dj(dj_id)

    async def get_dj_edit(request: web.Request) -> web.Response:
        row = await _dj_or_none(request.query.get("id"))
        if row is None:
            return await djs_page(request, ActionResult(False, NO_DJ_MESSAGE), 404)
        return _html(render_dj_form(request["session"].csrf, row=row))

    async def post_dj_edit(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await djs_page(request, refused, 503)
        form = await _read_form(request)
        row = await _dj_or_none(_field(form, "id"))
        if row is None:
            return await djs_page(request, ActionResult(False, NO_DJ_MESSAGE), 404)
        values = _dj_values(form)

        def form_refused(text: str) -> web.Response:
            page = render_dj_form(
                request["session"].csrf, row=row,
                message=ActionResult(False, text), values=values,
            )
            return _html(page, 400)

        # The ID cannot be changed (the field is shown read-only); a name next to it is
        # refused like on the add page.
        if values["discord_id"].strip() and values["discord_name"].strip():
            return form_refused(BOTH_TEXT)
        fields = {k: values[k] for k in ("name", "link", "alt_link", "vrchat")}
        if "discord_name" in form:  # only the guest form has it; the service checks
            fields["discord_name"] = values["discord_name"]
        result = await service.djs.edit_dj(
            admin_name=ADMIN_NAME,
            dj_id=row["discord_user_id"],
            fields=fields,
            logo=_logo_bytes(form),
        )
        await record_change(service, request, dj_change("edit", result))
        if not result.ok:
            return form_refused(result.message)
        return await djs_page(request, ActionResult(True, result.message, result.warnings))

    async def get_dj_delete(request: web.Request) -> web.Response:
        row = await _dj_or_none(request.query.get("id"))
        if row is None:
            return await djs_page(request, ActionResult(False, NO_DJ_MESSAGE), 404)
        try:
            found = await service.djs.future_bookings(row["discord_user_id"])
        except Exception:
            logger.warning("Could not list the bookings of a DJ", exc_info=True)
            return await djs_page(request, ActionResult(False, BOOKINGS_FAILED), 502)
        bookings = [(e.event_id, f"slot {i + 1} at {texts.plain_time(e, i)}") for e, i in found]
        return _html(render_confirm_delete_dj(row, bookings, request["session"].csrf))

    async def post_dj_delete(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await djs_page(request, refused, 503)
        row = await _dj_or_none(_field(await _read_form(request), "id"))
        if row is None:
            return await djs_page(request, ActionResult(False, NO_DJ_MESSAGE), 404)
        result = await service.djs.delete_dj(
            admin_name=ADMIN_NAME, dj_id=row["discord_user_id"]
        )
        await record_change(service, request, dj_change("delete", result))
        return await djs_page(
            request, ActionResult(result.ok, result.message), 200 if result.ok else 400
        )

    # --- booking rules ---

    async def booking_rules_page(
        request: web.Request,
        message: ActionResult | None = None,
        status: int = 200,
        values: dict[str, str] | None = None,
    ) -> web.Response:
        rules = await service.booking_rules()
        return _html(render_booking_rules(rules, request["session"].csrf, message, values), status)

    async def get_booking_rules(request: web.Request) -> web.Response:
        return await booking_rules_page(request, _done(request))

    async def post_booking_rules(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await booking_rules_page(request, refused, 503)
        form = await _read_form(request)
        values = {
            name: value
            for name in _RULE_FIELDS
            if (value := _field(form, name)) is not None
        }
        result = await service.set_booking_rules(values)
        await record_change(service, request, result.change)
        if not result.ok:
            return await booking_rules_page(request, result, 400, values)
        return _redirect("/booking-rules?done=saved")

    # --- schedule ---

    def _schedule_service() -> Any:
        return getattr(service, "schedule", None)

    async def schedule_page(
        request: web.Request,
        message: ActionResult | None = None,
        status: int = 200,
        values: dict[str, str] | None = None,
        settings: dict[str, str] | None = None,
    ) -> web.Response:
        schedule = _schedule_service()
        overview = await schedule.overview() if schedule is not None else None
        if overview is None:
            return _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        options = [(d.label, d.date.isoformat()) for d in overview.anchors]
        page = render_schedule(
            overview, options, request["session"].csrf, message, values, settings
        )
        return _html(page, status)

    async def after_change(request: web.Request, done: str) -> web.Response:
        """Post/redirect/get: the apply list while events differ from the rules, else the
        schedule page. ``done`` picks a fixed message text; nothing user-made is echoed."""
        if await _schedule_service().has_pending():
            return _redirect(f"/schedule/apply?done={done}")
        return _redirect(f"/schedule?done={done}")

    def _done(request: web.Request) -> ActionResult | None:
        text = _DONE_TEXT.get(request.query.get("done", ""))
        return ActionResult(True, text) if text else None

    async def get_schedule(request: web.Request) -> web.Response:
        return await schedule_page(request, _done(request))

    async def post_schedule_defaults(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await schedule_page(request, refused, 503)
        schedule = _schedule_service()
        if schedule is None:
            return _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        values = _sched_values(await _read_form(request), "name", "genre", "location")
        result = await schedule.set_defaults(
            values["name"], values["genre"], values["location"]
        )
        await record_change(service, request, result.change)
        if not result.ok:
            return await schedule_page(request, result, 400, values)
        return await after_change(request, "defaults-saved")

    async def post_rule_add(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await schedule_page(request, refused, 503)
        schedule = _schedule_service()
        if schedule is None:
            return _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        values = _sched_values(await _read_form(request), "field", "value", "every", "start")
        result = await schedule.add_rule(
            values["field"], values["value"], values["every"], values["start"]
        )
        await record_change(service, request, result.change)
        if not result.ok:
            return await schedule_page(request, result, 400, values)
        return await after_change(request, "rule-added")

    async def settings_confirm_page(
        request: web.Request,
        new: GridSettings,
        plan: SchedulePlan,
        settings: dict[str, str],
        choices: dict[int, str] | None = None,
        message: ActionResult | None = None,
        status: int = 200,
    ) -> web.Response:
        """The confirmation step of a schedule change, or the tile when it cannot be
        applied at all."""
        schedule = _schedule_service()
        context = await schedule.change_context()
        if context is None:
            return _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        if plan.refusal:
            refused = ActionResult(False, plan.refusal)
            return await schedule_page(request, refused, 400, settings=settings)
        old, numbers = context
        if choices is None:
            choices = {}
        digest = plan_digest(plan, old, new)
        page = render_schedule_confirm(
            old, new, plan, numbers, digest, request["session"].csrf, choices, message
        )
        return _html(page, status)

    async def _digest(plan: SchedulePlan, new: GridSettings) -> str:
        """The digest of ``plan`` with the stored grid it was computed against."""
        context = await _schedule_service().change_context()
        return plan_digest(plan, context[0] if context is not None else None, new)

    async def settings_saved(request: web.Request, result: ActionResult) -> web.Response:
        later = result.message == schedule_settings.SAVED_EVENTS_LATER
        return await after_change(request, "settings-later" if later else "settings")

    async def _read_settings(
        request: web.Request,
    ) -> tuple[Any, dict[str, str], GridSettings | None, web.Response | None]:
        """(form, typed values, grid, None) or the response refusing the post."""
        if refused := _maintenance(service):
            return None, {}, None, await schedule_page(request, refused, 503)
        schedule = _schedule_service()
        if schedule is None:
            return None, {}, None, _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        form = await _read_form(request)
        values = _settings_values(form)
        new, error = schedule.parse_settings(values)
        if new is None:
            bad = await schedule_page(
                request, ActionResult(False, error or ""), 400, settings=values
            )
            return form, values, None, bad
        return form, values, new, None

    async def post_schedule_settings(request: web.Request) -> web.Response:
        """Save the Schedule tile: the switch and the number of future events at once;
        a new interval or first date (or a rule conflict) goes to the confirmation."""
        _, values, new, refused = await _read_settings(request)
        if refused is not None or new is None:
            return cast("web.Response", refused)
        schedule = _schedule_service()
        plan = await schedule.preview_change(new)
        if plan.refusal:
            return await schedule_page(request, ActionResult(False, plan.refusal), 400,
                                       settings=values)
        if plan.grid_changed or plan.conflicts:
            return await settings_confirm_page(request, new, plan, values)
        result = await schedule.confirm_change(new, frozenset(), await _digest(plan, new))
        await record_change(service, request, result.change)
        if not result.ok:
            return await schedule_page(request, result, 400, settings=values)
        return await settings_saved(request, result)

    async def post_schedule_settings_confirm(request: web.Request) -> web.Response:
        form, values, new, refused = await _read_settings(request)
        if refused is not None or new is None:
            return cast("web.Response", refused)
        schedule = _schedule_service()
        digest = _field(form, "digest") or ""
        choices = _keep_choices(form)
        plan = await schedule.preview_change(new)
        if _field(form, "resolve_all"):
            context = await schedule.change_context()
            numbers = context[1] if context is not None else {}
            changed = None
            if plan_digest(plan, context[0] if context else None, new) != digest:
                changed = ActionResult(False, SCHEDULE_CHANGED)
            return await settings_confirm_page(
                request, new, plan, values, earlier_choices(plan, numbers), changed
            )
        result = await schedule.confirm_change(new, drops_from_choices(plan, choices), digest)
        await record_change(service, request, result.change)
        if result.ok:
            return await settings_saved(request, result)
        fresh = await schedule.preview_change(new)
        # The choices are kept only while the conflicts they point at are the same
        kept = choices if await _digest(fresh, new) == digest else {}
        return await settings_confirm_page(request, new, fresh, values, kept, result, 400)

    async def post_schedule_lineup(request: web.Request) -> web.Response:
        # The page's script saves on switching and wants JSON; a plain form gets a page.
        wants_json = "application/json" in request.headers.get("Accept", "")
        if refused := _maintenance(service):
            if wants_json:
                return _ok_json(refused, 503)
            return await schedule_page(request, refused, 503)
        schedule = _schedule_service()
        if schedule is None:
            if wants_json:
                return _ok_json(ActionResult(False, texts.SCHEDULE_NOT_READY), 503)
            return _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        on = _field(await _read_form(request), "clean_old") is not None
        result = await schedule.set_clean_old(on)
        await record_change(service, request, result.change)
        if wants_json:
            return _ok_json(result, 200 if result.ok else 400)
        if not result.ok:
            return await schedule_page(request, result, 400)
        return _redirect(f"/schedule?done=clean-{'on' if on else 'off'}")

    async def _rule_or_none(request: web.Request) -> Any:
        schedule = _schedule_service()
        if schedule is None:
            return None
        return await schedule.get_rule(int(request.match_info["id"]))

    async def _no_rule(request: web.Request) -> web.Response:
        return await schedule_page(request, ActionResult(False, texts.RULE_NOT_FOUND), 404)

    async def get_rule_edit(request: web.Request) -> web.Response:
        view = await _rule_or_none(request)
        if view is None:
            return await _no_rule(request)
        options = await _schedule_service().anchor_options(view.rule.anchor)
        return _html(render_edit_rule(view, options, request["session"].csrf))

    async def post_rule_edit(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await schedule_page(request, refused, 503)
        view = await _rule_or_none(request)
        if view is None:
            return await _no_rule(request)
        schedule = _schedule_service()
        values = _sched_values(await _read_form(request), "value", "every", "start")
        result = await schedule.edit_rule(
            view.rule.id, view.rule.field, values["value"], values["every"], values["start"]
        )
        await record_change(service, request, result.change)
        if not result.ok:
            options = await schedule.anchor_options(view.rule.anchor)
            page = render_edit_rule(view, options, request["session"].csrf, result, values)
            return _html(page, 404 if result.message == texts.RULE_NOT_FOUND else 400)
        return await after_change(request, "rule-updated")

    async def get_rule_remove(request: web.Request) -> web.Response:
        view = await _rule_or_none(request)
        if view is None:
            return await _no_rule(request)
        return _html(render_confirm_remove_rule(view, request["session"].csrf))

    async def post_rule_remove(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await schedule_page(request, refused, 503)
        view = await _rule_or_none(request)
        if view is None:
            return await _no_rule(request)
        result = await _schedule_service().remove_rule(view.rule.id)
        await record_change(service, request, result.change)
        if not result.ok:
            return await schedule_page(request, result, 400)
        return await after_change(request, "rule-removed")

    async def _event_or_none(request: web.Request) -> Any:
        schedule = _schedule_service()
        if schedule is None:
            return None
        return await schedule.get_event(request.match_info["uid"])

    async def _no_event(request: web.Request) -> web.Response:
        return await schedule_page(request, ActionResult(False, texts.EDIT_EVENT_NOT_FOUND), 404)

    async def get_schedule_event(request: web.Request) -> web.Response:
        event = await _event_or_none(request)
        if event is None:
            return await _no_event(request)
        return _html(render_edit_event(event, request["session"].csrf))

    async def post_schedule_event(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await schedule_page(request, refused, 503)
        event = await _event_or_none(request)
        if event is None:
            return await _no_event(request)
        form = await _read_form(request)
        values = _sched_values(form, "name", "genre", "location", "note")
        # The values the form first showed; a form without them compares to the stored row
        names = ("name", "genre", "location", "note")
        original = (
            {name: _field(form, f"orig_{name}") or "" for name in names}
            if all(f"orig_{name}" in form for name in names)
            else None
        )
        result = await _schedule_service().set_event(
            event.page_id, values["name"], values["genre"], values["location"],
            values["note"], original,
        )
        await record_change(service, request, result.change)
        if not result.ok:
            page = render_edit_event(
                event, request["session"].csrf, result, values, original
            )
            return _html(page, 404 if result.message == texts.EDIT_EVENT_NOT_FOUND else 400)
        return await after_change(request, "event-saved")

    async def apply_page(
        request: web.Request, message: ActionResult | None = None, status: int = 200
    ) -> web.Response:
        schedule = _schedule_service()
        if schedule is None:
            return _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        changes = await schedule.pending()
        return _html(render_apply(changes, request["session"].csrf, message), status)

    async def get_schedule_apply(request: web.Request) -> web.Response:
        return await apply_page(request, _done(request))

    async def post_schedule_apply(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await schedule_page(request, refused, 503)
        schedule = _schedule_service()
        if schedule is None:
            return _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        form = await _read_form(request)
        picks = [v for v in form.getall("pick", []) if isinstance(v, str)]
        shown = [v for v in form.getall("shown", []) if isinstance(v, str)]
        result = await schedule.apply(_field(form, "choice") or "", picks, shown)
        await record_change(service, request, result.change)
        if not result.ok:
            return await apply_page(request, result, 400)
        if _field(form, "choice") == "keep":
            return _redirect("/schedule?done=kept")  # kept: do not list them again
        return await after_change(request, "applied")

    # --- announcements ---

    async def announcements_page(
        request: web.Request,
        message: ActionResult | None = None,
        status: int = 200,
        *,
        view: str = "",
        **values: Any,
    ) -> web.Response:
        """The Announcements page (``view`` "") or its general or start sub page."""
        data = await service.announcements()
        if data is None:
            return _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        csrf = request["session"].csrf
        if view == GENERAL:
            page = render_announcements_general(data, csrf, message, **values)
        elif view == START:
            page = render_announcements_start(data, csrf, message, **values)
        else:
            page = render_announcements(data, csrf, message, **values)
        return _html(page, status)

    async def ann_after(
        request: web.Request, result: ActionResult, view: str = "", **values: Any
    ) -> web.Response:
        """Post/redirect/get with a fixed ?done= text; any other result shows the page."""
        key = _ANN_DONE_KEYS.get(result.message)
        if result.ok and key is not None:
            return _redirect(f"/announcements{'/' + view if view else ''}?done={key}")
        return await announcements_page(
            request, result, 200 if result.ok else 400, view=view, **values
        )

    def _sub_page(view: str):
        async def get_sub(request: web.Request) -> web.Response:
            text = _ANN_DONE.get(request.query.get("done", ""))
            return await announcements_page(
                request, ActionResult(True, text) if text else None, view=view
            )

        return get_sub

    async def get_announcements(request: web.Request) -> web.Response:
        text = _ANN_DONE.get(request.query.get("done", ""))
        return await announcements_page(request, ActionResult(True, text) if text else None)

    async def post_announcement_settings(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await announcements_page(request, refused, 503)
        form = await _read_form(request)
        values = {
            name: value
            for name in ("channel", *ANN_KINDS, "publish")
            if (value := _field(form, name)) is not None
        }
        result = await service.save_announcement_settings(values)
        await record_change(service, request, result.change)
        return await ann_after(request, result, settings_values=values)

    async def post_announcement_rule_add(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await announcements_page(request, refused, 503, view=GENERAL)
        values = _sched_values(await _read_form(request), "days", "time")
        result = await service.add_rule(values)
        await record_change(service, request, result.change)
        return await ann_after(request, result, GENERAL, rule_values=values)

    async def _ann_rule_or_none(request: web.Request) -> Any:
        return await service.get_announcement_rule(int(request.match_info["id"]))

    async def _no_ann_rule(request: web.Request) -> web.Response:
        return await announcements_page(
            request, ActionResult(False, ANN_RULE_NOT_FOUND), 404, view=GENERAL
        )

    async def get_announcement_rule_edit(request: web.Request) -> web.Response:
        rule = await _ann_rule_or_none(request)
        if rule is None:
            return await _no_ann_rule(request)
        return _html(render_edit_announcement_rule(rule, request["session"].csrf))

    async def post_announcement_rule_edit(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await announcements_page(request, refused, 503, view=GENERAL)
        rule = await _ann_rule_or_none(request)
        if rule is None:
            return await _no_ann_rule(request)
        values = _sched_values(await _read_form(request), "days", "time")
        result = await service.edit_rule(rule.id, values)
        await record_change(service, request, result.change)
        if result.ok:
            return await ann_after(request, result, GENERAL)
        if result.message == ANN_RULE_NOT_FOUND:
            return await _no_ann_rule(request)
        page = render_edit_announcement_rule(rule, request["session"].csrf, result, values)
        return _html(page, 400)

    async def get_announcement_rule_remove(request: web.Request) -> web.Response:
        rule = await _ann_rule_or_none(request)
        if rule is None:
            return await _no_ann_rule(request)
        return _html(render_confirm_remove_announcement_rule(rule, request["session"].csrf))

    async def post_announcement_rule_remove(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await announcements_page(request, refused, 503, view=GENERAL)
        rule = await _ann_rule_or_none(request)
        if rule is None:
            return await _no_ann_rule(request)
        result = await service.remove_rule(rule.id)
        await record_change(service, request, result.change)
        if not result.ok and result.message == ANN_RULE_NOT_FOUND:
            return await _no_ann_rule(request)
        return await ann_after(request, result, GENERAL)

    async def _template_text(request: web.Request) -> str | None:
        text = _field(await _read_form(request), "text")
        return None if text is None else normalize_newlines(text)

    async def post_template_check(request: web.Request) -> web.Response:
        kind = request.match_info["kind"]
        text = await _template_text(request)
        if text is None:
            return await announcements_page(
                request, ActionResult(False, NO_TEMPLATE_TEXT), 400, view=kind
            )
        check = await service.check_template(kind, text)
        return await announcements_page(
            request, view=kind, drafts={kind: text}, checked=(kind, check)
        )

    async def post_template_save(request: web.Request) -> web.Response:
        kind = request.match_info["kind"]
        if refused := _maintenance(service):
            return await announcements_page(request, refused, 503, view=kind)
        text = await _template_text(request)
        if text is None:
            return await announcements_page(
                request, ActionResult(False, NO_TEMPLATE_TEXT), 400, view=kind
            )
        result = await service.save_template(kind, text)
        await record_change(service, request, result.change)
        if result.ok:
            return await ann_after(request, result, kind)
        check = await service.check_template(kind, text)
        return await announcements_page(
            request, result, 400, view=kind, drafts={kind: text}, checked=(kind, check)
        )

    # --- Discord scheduled events ---

    async def discord_events_page(
        request: web.Request,
        message: ActionResult | None = None,
        status: int = 200,
        **values: Any,
    ) -> web.Response:
        data = await service.discord_events()
        if data is None:
            return _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        page = render_discord_events(data, request["session"].csrf, message, **values)
        return _html(page, status)

    async def de_after(request: web.Request, result: ActionResult, **values: Any) -> web.Response:
        """Post/redirect/get with a fixed ?done= text; any other result shows the page."""
        key = _DE_DONE_KEYS.get(result.message)
        if result.ok and key is not None:
            return _redirect(f"/discord-events?done={key}")
        return await discord_events_page(request, result, 200 if result.ok else 400, **values)

    async def get_discord_events(request: web.Request) -> web.Response:
        text = _DE_DONE.get(request.query.get("done", ""))
        return await discord_events_page(request, ActionResult(True, text) if text else None)

    async def post_discord_events_settings(request: web.Request) -> web.Response:
        wants_json = "application/json" in request.headers.get("Accept", "")
        if refused := _maintenance(service):
            if wants_json:
                return _ok_json(refused, 503)
            return await discord_events_page(request, refused, 503)
        form = await _read_form(request)
        enabled = _field(form, "enabled")
        raw = {} if enabled is None else {"enabled": enabled}
        result = await service.save_discord_events_enabled(raw)
        await record_change(service, request, result.change)
        if wants_json:
            return _ok_json(result, 200)
        return await de_after(request, result)

    # --- DJ applications ---

    async def dj_applications_page(
        request: web.Request, message: ActionResult | None = None, status: int = 200
    ) -> web.Response:
        data = await service.dj_applications()
        if data is None:
            return _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        return _html(render_dj_applications(data, request["session"].csrf, message), status)

    async def dja_after(request: web.Request, result: ActionResult) -> web.Response:
        key = _DJA_DONE_KEYS.get(result.message)
        if result.ok and key is not None:
            return _redirect(f"/dj-applications?done={key}")
        return await dj_applications_page(request, result, 200 if result.ok else 400)

    async def get_dj_applications(request: web.Request) -> web.Response:
        text = _DJA_DONE.get(request.query.get("done", ""))
        return await dj_applications_page(request, ActionResult(True, text) if text else None)

    async def post_dj_applications_settings(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await dj_applications_page(request, refused, 503)
        form = await _read_form(request)
        raw = {name: value for name in ("enabled", "review", "text", "channel")
               if (value := _field(form, name)) is not None}
        result = await service.save_dj_applications(raw)
        await record_change(service, request, result.change)
        return await dja_after(request, result)

    async def post_dj_applications_clear(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await dj_applications_page(request, refused, 503)
        form = await _read_form(request)
        raw = (_field(form, "id") or "").strip()
        if not (raw.isascii() and raw.isdigit() and len(raw) <= 18):
            return await dj_applications_page(
                request, ActionResult(False, texts.DJ_REVIEW_UNKNOWN), 400
            )
        result = await service.clear_dj_decline(int(raw))
        await record_change(service, request, result.change)
        return await dja_after(request, result)

    async def post_discord_event_check(request: web.Request) -> web.Response:
        text = await _template_text(request)
        if text is None:
            return await discord_events_page(request, ActionResult(False, NO_TEMPLATE_TEXT), 400)
        check = await service.check_discord_event_template(text)
        return await discord_events_page(request, draft=text, checked=check)

    async def post_discord_event_preview(request: web.Request) -> web.Response:
        # Read-only: no maintenance refusal.
        text = await _template_text(request)
        if text is None:
            return web.json_response({"ok": False, "message": NO_TEMPLATE_TEXT}, status=400)
        preview = await service.preview_discord_event(text)
        return web.json_response(dataclasses.asdict(preview))

    async def post_discord_event_save(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await discord_events_page(request, refused, 503)
        text = await _template_text(request)
        if text is None:
            return await discord_events_page(request, ActionResult(False, NO_TEMPLATE_TEXT), 400)
        result = await service.save_discord_event_template(text)
        await record_change(service, request, result.change)
        if result.ok:
            return await de_after(request, result)
        check = await service.check_discord_event_template(text)
        return await discord_events_page(request, result, 400, draft=text, checked=check)

    async def post_discord_event_font(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await discord_events_page(request, refused, 503)
        font = _field(await _read_form(request), "font")
        if font is None:
            return await discord_events_page(request, ActionResult(False, DE_FONT_UNKNOWN), 400)
        result = await service.save_discord_event_font(font)
        await record_change(service, request, result.change)
        return await de_after(request, result)

    # --- Notion databases ---

    async def get_notion_recreate(request: web.Request) -> web.Response:
        problem = _notion_problem(service)
        if not problem:
            return _redirect("/sync")
        pending = getattr(service, "notion_import_pending", None)
        import_pending = bool(await cast(Any, pending)()) if callable(pending) else False
        return _html(
            render_confirm_recreate(problem, request["session"].csrf, import_pending)
        )

    async def post_notion_recreate(request: web.Request) -> web.Response:
        result = await service.recreate_notion()
        await record_change(service, request, result.change)
        return await sync_page(request, result, 200 if result.ok else 400)

    # --- data and backup ---

    async def get_backup_export(request: web.Request) -> web.StreamResponse:
        try:
            data = await service.export_backup()
        except Exception:
            logger.exception("The backup export for the admin page failed")
            return await data_page(request, ActionResult(False, EXPORT_FAILED), 500)
        return web.Response(
            body=data,
            content_type="application/gzip",
            headers={
                "Content-Disposition": f'attachment; filename="{_backup_filename()}"'
            },
        )

    async def get_backup_import(request: web.Request) -> web.Response:
        return _html(render_backup_import(request["session"].csrf))

    async def post_backup_import(request: web.Request) -> web.Response:
        data = await _upload_bytes(await _read_form(request), "backup")
        if data is None:
            return await data_page(request, ActionResult(False, NO_BACKUP_FILE), 400)
        result = await service.import_backup(data)
        await record_change(service, request, result.change)
        del data
        return await data_page(request, result, 200 if result.ok else 400)

    # --- Notion sync (hidden without Notion, decision 10) ---

    async def _sync_enabled() -> bool:
        sync = await _sync_status(service)
        return sync is not None and sync.enabled

    async def get_sync_rebuild(request: web.Request) -> web.Response:
        if not await _sync_enabled():
            return _redirect("/sync")
        return _html(render_confirm_rebuild(request["session"].csrf))

    async def post_sync_rebuild(request: web.Request) -> web.Response:
        result = await service.rebuild_from_notion()
        await record_change(service, request, result.change)
        return await sync_page(request, result, 200 if result.ok else 400)

    async def get_sync_resync(request: web.Request) -> web.Response:
        if not await _sync_enabled():
            return _redirect("/sync")
        return _html(render_confirm_resync(request["session"].csrf))

    async def post_sync_resync(request: web.Request) -> web.Response:
        result = await service.resync_all()
        await record_change(service, request, result.change)
        return await sync_page(request, result, 200 if result.ok else 400)

    async def get_sync_retry(request: web.Request) -> web.Response:
        sync = await _sync_status(service)
        if sync is None or not sync.problem or not (sync.enabled or sync.can_retry):
            return _redirect("/sync")
        return _html(render_confirm_retry_import(sync.problem, request["session"].csrf))

    async def post_sync_retry(request: web.Request) -> web.Response:
        result = await service.retry_import()
        await record_change(service, request, result.change)
        return await sync_page(request, result, 200 if result.ok else 400)

    async def get_sync_issue(request: web.Request) -> web.Response:
        if not await _sync_enabled():
            return _redirect("/sync")
        issue = await service.open_issue(request.match_info["id"])
        if issue is None:
            return await sync_page(request, ActionResult(False, NO_ISSUE_MESSAGE), 404)
        choice = request.query.get("choice", "")
        if not issue_choice_ok(issue, choice):
            return await sync_page(request, ActionResult(False, WRONG_CHOICE_MESSAGE), 400)
        return _html(render_confirm_issue(issue, choice, request["session"].csrf))

    async def post_sync_issue(request: web.Request) -> web.Response:
        choice = _field(await _read_form(request), "choice") or ""
        result = await service.resolve_issue(request.match_info["id"], choice)
        await record_change(service, request, result.change)
        return await sync_page(request, result, 200 if result.ok else 400)

    app = web.Application(
        middlewares=[security_middleware, session_middleware], client_max_size=MAX_BACKUP
    )
    app.router.add_get("/login", get_login)
    app.router.add_get(ICON_PATH, get_icon)
    app.router.add_get("/favicon.ico", get_icon)
    for path in (FORMS_SCRIPT, LOGIN_SCRIPT, DE_SCRIPT):
        app.router.add_get(path, _script_handler(path))
    app.router.add_post("/login", post_login)
    app.router.add_post("/logout", post_logout)
    app.router.add_get("/", get_index)
    app.router.add_get("/admins", get_admins)
    app.router.add_get("/data", get_data)
    app.router.add_get("/sync", get_sync)
    app.router.add_get("/admins/remove", get_remove)
    app.router.add_post("/admins/remove", post_remove)
    app.router.add_post("/admins/add", post_add)
    app.router.add_get("/admins/rights", get_rights)
    app.router.add_post("/admins/rights", post_rights)
    app.router.add_post("/admins/rights/reset", post_rights_reset)
    app.router.add_post("/admins/rights/defaults", post_default_rights)
    app.router.add_get("/notion/recreate", get_notion_recreate)
    app.router.add_post("/notion/recreate", post_notion_recreate)
    app.router.add_get("/djs", get_djs)
    app.router.add_get("/djs/add", get_dj_add)
    app.router.add_post("/djs/add", post_dj_add)
    app.router.add_get("/djs/edit", get_dj_edit)
    app.router.add_post("/djs/edit", post_dj_edit)
    app.router.add_get("/djs/delete", get_dj_delete)
    app.router.add_post("/djs/delete", post_dj_delete)
    app.router.add_get("/booking-rules", get_booking_rules)
    app.router.add_post("/booking-rules", post_booking_rules)
    app.router.add_get("/announcements", get_announcements)
    app.router.add_get("/announcements/general", _sub_page(GENERAL))
    app.router.add_get("/announcements/start", _sub_page(START))
    app.router.add_post("/announcements", post_announcement_settings)
    app.router.add_post("/announcements/settings", post_announcement_settings)
    app.router.add_post("/announcements/rules/add", post_announcement_rule_add)
    ann_rule = r"/announcements/rules/{id:\d{1,18}}"
    app.router.add_get(f"{ann_rule}/edit", get_announcement_rule_edit)
    app.router.add_post(f"{ann_rule}/edit", post_announcement_rule_edit)
    app.router.add_get(f"{ann_rule}/remove", get_announcement_rule_remove)
    app.router.add_post(f"{ann_rule}/remove", post_announcement_rule_remove)
    ann_template = "/announcements/templates/{kind:" + "|".join(ANN_KINDS) + "}"
    app.router.add_post(f"{ann_template}/check", post_template_check)
    app.router.add_post(f"{ann_template}/save", post_template_save)
    app.router.add_get("/discord-events", get_discord_events)
    app.router.add_post("/discord-events/settings", post_discord_events_settings)
    app.router.add_get("/dj-applications", get_dj_applications)
    app.router.add_post("/dj-applications/settings", post_dj_applications_settings)
    app.router.add_post("/dj-applications/clear", post_dj_applications_clear)
    app.router.add_post(DE_TEMPLATE_CHECK, post_discord_event_check)
    app.router.add_post(DE_TEMPLATE_SAVE, post_discord_event_save)
    app.router.add_post(DE_PREVIEW, post_discord_event_preview)
    app.router.add_post(DE_FONT, post_discord_event_font)
    from bot.web import poster_routes  # after this module: the routes use its helpers

    poster_routes.register(app, service)
    from bot.web import dj_add

    dj_add.register(app, service)
    from bot.web import events_routes

    events_routes.register(app, service)
    from bot.web import history_routes

    history_routes.register(app, service)
    from bot.web import dj_transfer_routes

    dj_transfer_routes.register(app, service)
    app.router.add_get("/schedule", get_schedule)
    app.router.add_post("/schedule/defaults", post_schedule_defaults)
    app.router.add_post("/schedule/rules/add", post_rule_add)
    app.router.add_get(r"/schedule/rules/{id:\d{1,18}}/edit", get_rule_edit)
    app.router.add_post(r"/schedule/rules/{id:\d{1,18}}/edit", post_rule_edit)
    app.router.add_get(r"/schedule/rules/{id:\d{1,18}}/remove", get_rule_remove)
    app.router.add_post(r"/schedule/rules/{id:\d{1,18}}/remove", post_rule_remove)
    app.router.add_get(r"/schedule/events/{uid:[^/]+}", get_schedule_event)
    app.router.add_post(r"/schedule/events/{uid:[^/]+}", post_schedule_event)
    app.router.add_get("/schedule/apply", get_schedule_apply)
    app.router.add_post("/schedule/apply", post_schedule_apply)
    app.router.add_post("/schedule/settings", post_schedule_settings)
    app.router.add_post("/schedule/lineup", post_schedule_lineup)
    app.router.add_post(SETTINGS_CONFIRM_PATH, post_schedule_settings_confirm)
    app.router.add_get("/backup/export", get_backup_export)
    app.router.add_get(BACKUP_PATH, get_backup_import)
    app.router.add_post(BACKUP_PATH, post_backup_import)
    app.router.add_get("/sync/rebuild", get_sync_rebuild)
    app.router.add_post("/sync/rebuild", post_sync_rebuild)
    app.router.add_get("/sync/resync", get_sync_resync)
    app.router.add_post("/sync/resync", post_sync_resync)
    app.router.add_get("/sync/retry-import", get_sync_retry)
    app.router.add_post("/sync/retry-import", post_sync_retry)
    app.router.add_get(r"/sync/issues/{id:\d{1,18}}", get_sync_issue)
    app.router.add_post(r"/sync/issues/{id:\d{1,18}}", post_sync_issue)
    return app
