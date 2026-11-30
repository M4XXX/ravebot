"""Routes of the Poster page; registered from ``create_app`` behind its login and CSRF check."""
from typing import Any

from aiohttp import web

from bot.results import ActionResult
from bot.ui import texts
from bot.web.app import _field, _html, _maintenance, _read_form, _redirect
from bot.web.pages import render_notice
from bot.web.poster_page import render_poster
from bot.web.poster_service import SETTINGS_SAVED

_DONE = {"settings-saved": SETTINGS_SAVED}
_SETTING_FIELDS = ("channel", "enabled", "general", "start")


def register(app: web.Application, service: Any) -> None:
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
        if result.ok and result.message == SETTINGS_SAVED:
            return _redirect("/poster?done=settings-saved")
        return await page(request, result, 200 if result.ok else 400, settings_values=values)

    app.router.add_get("/poster", get_poster)
    app.router.add_post("/poster/settings", post_settings)
