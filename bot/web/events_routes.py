"""Routes of the Event overview page: the page, admin book and cancel, the page script.

Registered from ``create_app`` behind its login and CSRF check. Book and cancel are writes,
so they are refused during maintenance.
"""
from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlencode

from aiohttp import web

from bot.results import ActionResult
from bot.web.app import (
    _field,
    _html,
    _maintenance,
    _read_form,
    _redirect,
    _script_handler,
    record_change,
)
from bot.web.events_overview import BAD_SLOT, NO_DJ
from bot.web.events_page import EVENTS_SCRIPT, render_events
from bot.web.pages import render_notice

logger = logging.getLogger(__name__)

NOT_READY = "The event overview is not ready yet."
_DONE = {"booked": "The DJ is booked.", "cancelled": "The booking is cancelled."}


def _view(values: Any) -> tuple[bool, str]:
    """(past, order) from query or form values; anything unknown means the default."""
    past = values.get("past") == "1"
    order = "desc" if values.get("order") == "desc" else "asc"
    return past, order


def _int(raw: str | None) -> int | None:
    try:
        return int((raw or "").strip())
    except ValueError:
        return None


def register(app: web.Application, service: Any) -> None:
    def _events() -> Any:
        try:
            return getattr(service, "events", None)
        except RuntimeError:
            return None

    async def page(
        request: web.Request,
        past: bool,
        order: str,
        message: ActionResult | None = None,
        status: int = 200,
    ) -> web.Response:
        events = _events()
        if events is None:
            return _html(render_notice(NOT_READY), 503)
        data = await events.page(past, order)
        if data is None:
            return _html(render_notice(NOT_READY), 503)
        return _html(render_events(data, request["session"].csrf, message), status)

    async def get_page(request: web.Request) -> web.Response:
        past, order = _view(request.query)
        done = _DONE.get(request.query.get("done", ""))
        message = ActionResult(True, done) if done else None
        return await page(request, past, order, message)

    def _after(done: str, past: bool, order: str) -> web.Response:
        params = {"done": done}
        if past:
            params["past"] = "1"
        if order == "desc":
            params["order"] = "desc"
        return _redirect("/events?" + urlencode(params))

    async def change(request: web.Request, action: str) -> web.Response:
        form = await _read_form(request)
        past, order = _view(form)
        if refused := _maintenance(service):
            return await page(request, past, order, refused, 503)
        events = _events()
        if events is None:
            return _html(render_notice(NOT_READY), 503)
        slot = _int(_field(form, "slot"))
        if slot is None:
            return await page(request, past, order, ActionResult(False, BAD_SLOT), 400)
        dj_id = _int(_field(form, "dj"))
        if dj_id is None:
            return await page(request, past, order, ActionResult(False, NO_DJ), 400)
        uid = _field(form, "uid") or ""
        method = events.book if action == "book" else events.cancel
        result: ActionResult = await method(uid, slot, dj_id)
        await record_change(service, request, result.change)
        if not result.ok:
            return await page(request, past, order, result, 400)
        return _after("booked" if action == "book" else "cancelled", past, order)

    async def post_book(request: web.Request) -> web.Response:
        return await change(request, "book")

    async def post_cancel(request: web.Request) -> web.Response:
        return await change(request, "cancel")

    async def post_cancel_event(request: web.Request) -> web.Response:
        form = await _read_form(request)
        past, order = _view(form)
        if refused := _maintenance(service):
            return await page(request, past, order, refused, 503)
        events = _events()
        if events is None:
            return _html(render_notice(NOT_READY), 503)
        result: ActionResult = await events.cancel_event(_field(form, "uid") or "")
        await record_change(service, request, result.change)
        # The result names the DJs who got a DM and those to tell by hand: shown right here
        return await page(request, past, order, result, 200 if result.ok else 400)

    app.router.add_get("/events", get_page)
    app.router.add_post("/events/cancel-event", post_cancel_event)
    app.router.add_post("/events/book", post_book)
    app.router.add_post("/events/cancel", post_cancel)
    app.router.add_get(EVENTS_SCRIPT, _script_handler(EVENTS_SCRIPT))
