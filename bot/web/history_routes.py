"""Routes of the History page: the page and the fragment the script loads. GET only."""
from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from bot.web.app import _html, _script_handler
from bot.web.history_page import SCRIPT_PATH, render_history, render_history_rows
from bot.web.pages import render_notice

NOT_READY = "The history is not ready yet."
BAD_BEFORE = "The before value must be a whole number of at most 18 digits, 1 or more."
_BEFORE = re.compile(r"[0-9]{1,18}")


def _before(raw: str) -> int | None:
    """The id from ?before=, or None when it is not 1 to 18 plain digits, at least 1."""
    if _BEFORE.fullmatch(raw) is None or int(raw) < 1:
        return None
    return int(raw)


def _bad() -> web.Response:
    return web.Response(text=BAD_BEFORE, status=400, content_type="text/plain")


def register(app: web.Application, service: Any) -> None:
    def _page_data() -> Any:
        return getattr(service, "history_page", None)

    async def get_page(request: web.Request) -> web.Response:
        raw = request.query.get("before")
        before = None if raw is None else _before(raw)
        if raw is not None and before is None:
            return _bad()
        loader = _page_data()
        data = None if loader is None else await loader(before)
        if data is None:
            return _html(render_notice(NOT_READY), 503)
        return _html(render_history(data, request["session"].csrf, paged=before is not None))

    async def get_more(request: web.Request) -> web.Response:
        raw = request.query.get("before")
        before = None if raw is None else _before(raw)
        if before is None:
            return _bad()
        loader = _page_data()
        data = None if loader is None else await loader(before)
        if data is None:
            return _html(render_notice(NOT_READY), 503)
        return _html(render_history_rows(data))

    app.router.add_get("/history", get_page)
    app.router.add_get("/history/more", get_more)
    app.router.add_get(SCRIPT_PATH, _script_handler(SCRIPT_PATH))
