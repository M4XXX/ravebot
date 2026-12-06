"""Routes of the DJ export and import (Data and backup area of the admin page).

Registered from ``create_app`` behind its login and CSRF check. The export and the logo
images only read, so they also answer during maintenance; the upload (which holds a
preview) and the apply are refused then. The upload's body limit is the DJ file limit
(``MAX_DJ_UPLOAD`` in bot/web/app.py), the export and apply forms have their own limits.
"""
from __future__ import annotations

import datetime
import logging
import re
from typing import Any

from aiohttp import web
from multidict import MultiDictProxy

from bot.results import ActionResult
from bot.services.dj_transfer import USE_NEW
from bot.services.dj_transfer_file import FileRefusal
from bot.web.app import (
    ADMIN_NAME,
    DJ_APPLY_PATH,
    DJ_EXPORT_PATH,
    DJ_IMPORT_PATH,
    _field,
    _html,
    _maintenance,
    _read_form,
    _upload_bytes,
    record_change,
)
from bot.web.dj_transfer_page import (
    render_export,
    render_import,
    render_preview,
    render_result,
)

logger = logging.getLogger(__name__)

NO_CHOICE = "Choose at least one DJ, or press Export all."
EXPORT_FAILED = "The DJ export could not be made. Try again or check the bot log."
NO_FILE = "Choose a DJ export file to import."
CHECK_FAILED = "The file could not be checked. Try again or check the bot log. Nothing was changed."
APPLY_FAILED = "The DJ import failed. Check the result in the DJ list and the bot log."
_CHOICE = re.compile(r"choice_([0-9]{1,6})")
_INT64 = range(-(2**63), 2**63)


def _export_filename() -> str:
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d-%H%M%S")
    return f"ravebot-djs-{stamp}.zip"


def _chosen_ids(form: MultiDictProxy[Any]) -> list[int]:
    """The ticked DJ ids, in order, without duplicates; values that are no id are ignored."""
    ids: list[int] = []
    for value in form.getall("dj", []):
        if not isinstance(value, str) or not re.fullmatch(r"-?[0-9]{1,20}", value.strip()):
            continue
        dj_id = int(value.strip())
        if dj_id in _INT64 and dj_id != 0 and dj_id not in ids:
            ids.append(dj_id)
    return ids


def _choices(form: MultiDictProxy[Any]) -> dict[str, str]:
    """choice_<ref> -> "use" for every Use new; anything else is left out (the service
    keeps)."""
    found: dict[str, str] = {}
    for key, value in form.items():
        match = _CHOICE.fullmatch(key)
        if match and value == USE_NEW:
            found[match.group(1)] = USE_NEW
    return found


def _png(data: bytes | None) -> web.Response:
    if not data:
        raise web.HTTPNotFound()
    return web.Response(body=data, content_type="image/png")


def register(app: web.Application, service: Any) -> None:
    async def export_page(
        request: web.Request, message: ActionResult | None = None, status: int = 200
    ) -> web.Response:
        rows = await service.djs.list_djs()
        return _html(render_export(rows, request["session"].csrf, message), status)

    async def import_page(
        request: web.Request, message: ActionResult | None = None, status: int = 200
    ) -> web.Response:
        return _html(render_import(request["session"].csrf, message), status)

    async def get_export(request: web.Request) -> web.Response:
        return await export_page(request)

    async def post_export(request: web.Request) -> web.StreamResponse:
        form = await _read_form(request)
        ids: list[int] | None = None
        if _field(form, "scope") != "all":
            ids = _chosen_ids(form)
            if not ids:
                return await export_page(request, ActionResult(False, NO_CHOICE), 400)
        try:
            data = await service.transfer.export(ids)
        except ValueError as exc:
            return await export_page(request, ActionResult(False, str(exc)), 400)
        except Exception:
            logger.exception("The DJ export for the admin page failed")
            return await export_page(request, ActionResult(False, EXPORT_FAILED), 500)
        return web.Response(
            body=data,
            content_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{_export_filename()}"'},
        )

    async def get_import(request: web.Request) -> web.Response:
        return await import_page(request)

    async def post_import(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await import_page(request, refused, 503)
        data = await _upload_bytes(await _read_form(request), "djfile")
        if data is None:
            return await import_page(request, ActionResult(False, NO_FILE), 400)
        try:
            preview = await service.transfer.prepare(data)
        except FileRefusal as refusal:
            return await import_page(request, ActionResult(False, str(refusal)), 400)
        except Exception:
            logger.exception("Checking a DJ import file failed")
            return await import_page(request, ActionResult(False, CHECK_FAILED), 500)
        finally:
            del data
        return _html(render_preview(preview, request["session"].csrf))

    async def post_apply(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await import_page(request, refused, 503)
        form = await _read_form(request)
        token = (_field(form, "token") or "")[:100]
        try:
            result = await service.transfer.apply(token, _choices(form), admin_name=ADMIN_NAME)
        except Exception:
            logger.exception("The DJ import from the admin page failed")
            return await import_page(request, ActionResult(False, APPLY_FAILED), 500)
        await record_change(service, request, result.change)
        if not result.ok:
            return await import_page(request, ActionResult(False, result.message), 400)
        return _html(render_result(result, request["session"].csrf))

    async def get_import_logo(request: web.Request) -> web.Response:
        preview = service.transfer.store.peek(request.match_info["token"])
        ref = request.match_info["ref"]
        if preview is None:
            raise web.HTTPNotFound()
        djs = [*preview.new, *(c.dj for c in preview.collisions)]
        return _png(next((dj.logo for dj in djs if dj.ref == ref), None))

    async def get_dj_logo(request: web.Request) -> web.Response:
        dj_id = int(request.match_info["dj_id"])
        if dj_id not in _INT64:
            raise web.HTTPNotFound()
        return _png(await service.djs.get_dj_logo(dj_id))

    app.router.add_get(DJ_EXPORT_PATH, get_export)
    app.router.add_post(DJ_EXPORT_PATH, post_export)
    app.router.add_get(DJ_IMPORT_PATH, get_import)
    app.router.add_post(DJ_IMPORT_PATH, post_import)
    app.router.add_post(DJ_APPLY_PATH, post_apply)
    app.router.add_get(r"/djs/import/logo/{token:[A-Za-z0-9_-]{1,64}}/{ref:[0-9]{1,6}}",
                       get_import_logo)
    app.router.add_get(r"/djs/logo/{dj_id:-?[0-9]{1,20}}", get_dj_logo)
