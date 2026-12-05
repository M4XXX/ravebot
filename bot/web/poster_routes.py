"""Routes of the Poster page; registered from ``create_app`` behind its login and CSRF check."""
from pathlib import Path
from typing import Any

from aiohttp import web

from bot.poster.template import TemplateError, default_template, to_json
from bot.results import ActionResult, Change
from bot.ui import texts
from bot.web.app import (
    _field,
    _html,
    _maintenance,
    _read_form,
    _redirect,
    _upload_bytes,
    record_change,
)
from bot.web.pages import render_notice
from bot.web.poster_page import (
    ASSET_IMAGE_PATH,
    EDITOR_SCRIPT,
    render_poster,
    render_template_confirm,
)
from bot.web.poster_service import (
    ASSET_REMOVED,
    ASSET_SAVED,
    SETTINGS_SAVED,
    TEMPLATE_CHECK_FAILED,
    TEMPLATE_RESET,
    TEMPLATE_SAVED,
    PresetError,
    PreviewError,
)

_DONE = {
    "settings-saved": SETTINGS_SAVED,
    "template-saved": TEMPLATE_SAVED,
    "template-reset": TEMPLATE_RESET,
    "asset-saved": ASSET_SAVED,
    "asset-removed": ASSET_REMOVED,
}
NO_TEMPLATE = "The template text is missing. Reload the page and try again."
_SETTING_FIELDS = ("channel", "enabled", "general", "start")
_SCRIPT_FILE = Path(__file__).resolve().parent / "static" / "poster-editor.js"


def register(app: web.Application, service: Any) -> None:
    script = _SCRIPT_FILE.read_text(encoding="utf-8")

    async def get_script(request: web.Request) -> web.Response:
        return web.Response(text=script, content_type="text/javascript", charset="utf-8")

    async def page(
        request: web.Request,
        message: ActionResult | None = None,
        status: int = 200,
        **values: Any,
    ) -> web.Response:
        data = await service.poster.page_data()
        if data is None:
            return _html(render_notice(texts.SCHEDULE_NOT_READY), 503)
        return _html(render_poster(data, request["session"].csrf, message, **values), status)

    async def get_poster(request: web.Request) -> web.Response:
        text = _DONE.get(request.query.get("done", ""))
        return await page(request, ActionResult(True, text) if text else None)

    async def post_settings(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await page(request, refused, 503)
        form = await _read_form(request)
        values = {
            name: value for name in _SETTING_FIELDS if (value := _field(form, name)) is not None
        }
        result = await service.poster.save_settings(values)
        await record_change(service, request, result.change)
        if result.ok and result.message == SETTINGS_SAVED:
            return _redirect("/poster?done=settings-saved")
        return await page(request, result, 200 if result.ok else 400, settings_values=values)

    def _text(message: str, status: int) -> web.Response:
        return web.Response(text=message, status=status, content_type="text/plain")

    async def post_preview(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return _text(refused.message, 503)
        form = await _read_form(request)
        raw = _field(form, "template")
        if raw is None:
            return _text(NO_TEMPLATE, 400)
        try:
            jpeg = await service.poster.preview(
                raw, _field(form, "count") or "", _field(form, "event") or ""
            )
        except (TemplateError, PreviewError) as exc:
            return _text(str(exc), 400)
        return web.Response(body=jpeg, content_type="image/jpeg")

    def _edited(text: str | None) -> str | None:
        """The submitted template when it is valid, so a refused save keeps the edits."""
        if text is None:
            return None
        try:
            return to_json(service.poster.parse_template(text))
        except TemplateError:
            return None

    async def store(request: web.Request, action: str) -> web.Response:
        form = await _read_form(request)
        # The editor's layout (sent with Save, Reset and Cancel) when it is valid.
        kept = _edited(_field(form, "template"))
        preset = _field(form, "preset") or ""
        if refused := _maintenance(service):
            return await page(request, refused, 503, template_json=kept, preset_ref=preset)
        if _field(form, "back") == "1":  # Cancel on the confirmation: back to the editor
            return await page(request, template_json=kept, preset_ref=preset)
        if action == "reset":
            raw = to_json(default_template())
        else:
            text = _field(form, "template")
            if text is None:
                return await page(request, ActionResult(False, NO_TEMPLATE), 400)
            raw = text
        try:
            template = service.poster.parse_template(raw)
        except TemplateError as exc:
            return await page(request, ActionResult(False, str(exc)), 400)
        if _field(form, "confirm") != "1":
            affected = await service.poster.affected(template)
            if affected is None:
                return await page(request, ActionResult(False, TEMPLATE_CHECK_FAILED), 500)
            shown = None if action == "reset" else to_json(template)
            return _html(
                render_template_confirm(
                    request["session"].csrf, action, affected, shown, back_json=kept,
                    preset=preset,
                )
            )
        result = await service.poster.store_template(
            template, "" if action == "reset" else preset, reset=action == "reset"
        )
        await record_change(service, request, result.change)
        if result.ok:
            return _redirect(f"/poster?done=template-{'reset' if action == 'reset' else 'saved'}")
        return await page(request, result, 500, template_json=kept, preset_ref=preset)

    async def post_asset_add(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await page(request, refused, 503)
        form = await _read_form(request)
        result = await service.poster.add_asset(
            _field(form, "kind") or "",
            getattr(form.get("file"), "filename", "") or "",
            await _upload_bytes(form, "file"),
            _field(form, "name") or "",
        )
        await record_change(service, request, result.change)
        if result.ok:
            return _redirect("/poster?done=asset-saved")
        return await page(request, result, 400)

    async def preset_reply(selected: str) -> web.Response:
        try:
            presets = await service.poster.custom_presets()
        except PresetError as exc:
            return _text(str(exc), 500)
        return web.json_response({"presets": presets, "selected": selected})

    async def presets_by_ref() -> dict[str, dict[str, Any]]:
        """The custom presets by ref, for the history; empty when they cannot be read."""
        try:
            return {p["ref"]: p for p in await service.poster.custom_presets()}
        except PresetError:
            return {}

    async def post_preset_save(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return _text(refused.message, 503)
        form = await _read_form(request)
        raw = _field(form, "template")
        if raw is None:
            return _text(NO_TEMPLATE, 400)
        try:
            name = _field(form, "name") or ""
            ref = await service.poster.save_preset(name, raw)
        except (TemplateError, PresetError) as exc:
            return _text(str(exc), 400)
        await record_change(service, request, Change(f"saved poster preset {name.strip()}"))
        return await preset_reply(ref)

    async def post_preset_update(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return _text(refused.message, 503)
        form = await _read_form(request)
        raw = _field(form, "template")
        if raw is None:
            return _text(NO_TEMPLATE, 400)
        before = await presets_by_ref()
        try:
            ref = await service.poster.update_preset(_field(form, "preset") or "", raw)
        except (TemplateError, PresetError) as exc:
            return _text(str(exc), 400)
        old, new = before.get(ref), (await presets_by_ref()).get(ref)
        if old is None or new is None or old["template"] != new["template"]:
            name = (new or old or {}).get("name") or ref
            await record_change(service, request, Change(f"updated poster preset {name}"))
        return await preset_reply(ref)

    async def post_preset_delete(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return _text(refused.message, 503)
        form = await _read_form(request)
        ref = _field(form, "preset") or ""
        before = await presets_by_ref()
        try:
            await service.poster.delete_preset(ref)
        except PresetError as exc:
            return _text(str(exc), 400)
        name = before.get(ref, {}).get("name") or ref
        await record_change(service, request, Change(f"deleted poster preset {name}"))
        return await preset_reply("")

    async def get_asset_image(request: web.Request) -> web.Response:
        png = await service.poster.asset_image(request.query.get("id", ""))
        if png is None:
            return _text("Not found.", 404)
        # A replaced logo keeps its id, so the browser must not keep an old copy.
        return web.Response(body=png, content_type="image/png",
                            headers={"Cache-Control": "no-store"})

    async def post_asset_remove(request: web.Request) -> web.Response:
        if refused := _maintenance(service):
            return await page(request, refused, 503)
        result = await service.poster.remove_asset(_field(await _read_form(request), "id") or "")
        await record_change(service, request, result.change)
        if result.ok and result.message == ASSET_REMOVED:
            return _redirect("/poster?done=asset-removed")
        return await page(request, result, 200 if result.ok else 400)

    async def post_save(request: web.Request) -> web.Response:
        return await store(request, "save")

    async def post_reset(request: web.Request) -> web.Response:
        return await store(request, "reset")

    app.router.add_get("/poster", get_poster)
    app.router.add_get(EDITOR_SCRIPT, get_script)
    app.router.add_post("/poster/preview", post_preview)
    app.router.add_post("/poster/template/save", post_save)
    app.router.add_post("/poster/template/reset", post_reset)
    app.router.add_post("/poster/presets/save", post_preset_save)
    app.router.add_post("/poster/presets/update", post_preset_update)
    app.router.add_post("/poster/presets/delete", post_preset_delete)
    app.router.add_post("/poster/settings", post_settings)
    app.router.add_post("/poster/assets/add", post_asset_add)
    app.router.add_post("/poster/assets/remove", post_asset_remove)
    app.router.add_get(ASSET_IMAGE_PATH, get_asset_image)
