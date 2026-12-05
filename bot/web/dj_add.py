"""Routes of the Add a DJ page: the Discord check, the poster preview and the page script.

Registered from ``create_app`` behind its login and CSRF check. Both endpoints only read,
so they also answer during maintenance.
"""
from pathlib import Path
from typing import Any

from aiohttp import web

from bot.services.dj_admin import (
    BAD_NAME_TEXT,
    BOTH_TEXT,
    normalize_discord_name,
    parse_discord_id,
)
from bot.web.app import _field, _read_form, _upload_bytes
from bot.web.poster_service import PreviewError

SCRIPT_PATH = "/static/dj-form.js"
_SCRIPT_FILE = Path(__file__).resolve().parent / "static" / "dj-form.js"
INVALID_TEXT = (
    "This is not a valid Discord user ID (17 to 20 digits). The DJ cannot be saved with it."
)
GUEST_TEXT = (
    "No Discord user ID: the bot books this DJ but never sends them messages."
)
NOT_MEMBER_TEXT = (
    "Found on Discord, but not on this server. The ID can still be saved; the bot cannot "
    "message them until they join."
)
NO_USER_TEXT = "No Discord user has this ID. It can still be saved."
FAILED_TEXT = "The Discord user could not be checked now. Try again; the DJ can still be added."
NO_SERVER = "this server"
ALREADY_DJ_TEXT = (
    "This member is already a DJ. A guest is not linked to them and a new DJ cannot be "
    "added with this name."
)
PENDING_TEXT = (
    "No member with this name on this server. The DJ is saved as a guest and linked "
    "automatically when someone with this name joins."
)


def _result(state: str, text: str, **extra: Any) -> web.Response:
    will_be = {
        "guest": "Guest", "guest_pending": "Guest", "invalid": None, "already_dj": None
    }.get(
        state, "Discord DJ"
    )
    body = {
        "state": state, "name": None, "avatar": None, "sees_channel": None,
        "will_be": will_be, "text": text, **extra,
    }
    return web.json_response(body)


def register(app: web.Application, service: Any) -> None:
    script = _SCRIPT_FILE.read_text(encoding="utf-8")

    async def get_script(request: web.Request) -> web.Response:
        return web.Response(text=script, content_type="text/javascript", charset="utf-8")

    def member_result(found: Any, **extra: Any) -> web.Response:
        info = found.info
        server = service.server_info()
        text = f"Member of {server.name if server else NO_SERVER}"
        channel = f"#{found.channel_name}" if found.channel_name else "the DJ channel"
        if found.sees_channel is True:
            text += f" · can see {channel}"
        elif found.sees_channel is False:
            text += f" · cannot see {channel} yet"
        return _result(
            "member", text, sees_channel=found.sees_channel,
            name=info.name, avatar=info.avatar_url, **extra,
        )

    async def check_name(raw_name: str) -> web.Response:
        try:
            name = normalize_discord_name(raw_name)
        except ValueError:
            return _result("invalid", BAD_NAME_TEXT)
        assert name is not None
        try:
            found = await service.check_discord_name(name)
        except Exception:
            return _result("unknown", FAILED_TEXT)
        if found is None:
            return _result("guest_pending", PENDING_TEXT)
        if found.already_dj:
            info = found.info
            return _result(
                "already_dj", ALREADY_DJ_TEXT, name=info.name, avatar=info.avatar_url,
                discord_id=str(info.user_id),
            )
        return member_result(found, discord_id=str(found.info.user_id))

    async def post_check(request: web.Request) -> web.Response:
        form = await _read_form(request)
        raw = (_field(form, "discord_id") or "").strip()
        raw_name = (_field(form, "discord_name") or "").strip()
        if raw and raw_name:
            return _result("invalid", BOTH_TEXT)
        if raw_name:
            return await check_name(raw_name)
        if not raw:
            return _result("guest", GUEST_TEXT)
        user_id = parse_discord_id(raw)
        if user_id is None:
            return _result("invalid", INVALID_TEXT)
        try:
            found = await service.check_discord_user(user_id)
        except Exception:
            return _result("unknown", FAILED_TEXT)
        if found is None:
            return _result("unknown", NO_USER_TEXT)
        info = found.info
        details = {"name": info.name, "avatar": info.avatar_url}
        if not info.on_server:
            return _result("not_member", NOT_MEMBER_TEXT, **details)
        return member_result(found)

    async def post_poster_preview(request: web.Request) -> web.Response:
        form = await _read_form(request)
        logo = await _upload_bytes(form, "logo")
        if not logo:
            # Editing a DJ: without a picked file the saved logo is shown.
            try:
                dj_id = int(_field(form, "id") or "")
            except ValueError:
                dj_id = None
            if dj_id is not None and not -(2**63) <= dj_id < 2**63:
                dj_id = None  # outside the database range: no stored logo
            if dj_id is not None:
                logo = await service.djs.get_dj_logo(dj_id)
        try:
            jpeg = await service.poster.dj_preview(_field(form, "name") or "", logo)
        except PreviewError as exc:
            return web.Response(text=str(exc), status=400, content_type="text/plain")
        return web.Response(body=jpeg, content_type="image/jpeg")

    app.router.add_get(SCRIPT_PATH, get_script)
    app.router.add_post("/djs/check", post_check)
    app.router.add_post("/djs/preview/poster", post_poster_preview)
