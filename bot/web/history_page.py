"""The History page of the admin page: what the admins and the owner changed, newest first.

The first page and the "Load more" link work without JavaScript; /static/history.js loads
the next rows when the sentinel scrolls into view (no inline script, see the CSP).
"""
from __future__ import annotations

from bot.db.history import Entry
from bot.timezone import get_timezone
from bot.web.pages import _e, _page, _sub_head
from bot.web.service import HISTORY_PAGE_SIZE, HistoryPageData

PAGE_SIZE = HISTORY_PAGE_SIZE
SCRIPT_PATH = "/static/history.js"
EMPTY_TEXT = "No history yet."
NO_MORE_TEXT = "No more entries."

_TAG = (
    "display:inline-block;border:1px solid #ffffff33;border-radius:999px;padding:0 8px;"
    "font-size:12px;margin-right:6px"
)
_ROW = "border-bottom:1px solid #ffffff14;padding:8px 0;overflow-wrap:anywhere"


def _row(entry: Entry) -> str:
    when = entry.at.astimezone(get_timezone()).strftime("%Y-%m-%d %H:%M")
    owner = f'<span style="{_TAG}">Owner</span>' if entry.actor_kind == "owner" else ""
    detail = ""
    old, new = entry.old_value, entry.new_value
    if old is not None and new is not None:
        detail += f' <span class="muted">from {_e(old)} to {_e(new)}</span>'
    elif new is not None:  # the old value was not known
        detail += f' <span class="muted">to {_e(new)}</span>'
    elif old is not None:
        detail += f' <span class="muted">from {_e(old)}</span>'
    if entry.count is not None:
        detail += f' <span class="muted">{_e(entry.count)} items</span>'
    return (
        f'<div class="hrow" style="{_ROW}">'
        f'<span class="muted">{_e(when)}</span> <strong>{_e(entry.actor_name)}</strong> '
        f'{owner}<span style="{_TAG}">{_e(entry.area)}</span>{_e(entry.summary)}{detail}</div>'
    )


def render_history_rows(data: HistoryPageData) -> str:
    """The fragment: the rows, then the sentinel for the next page or the end note."""
    end = (
        f'<div data-next="{data.next_before}"></div>'
        if data.next_before is not None
        else f'<p class="muted">{NO_MORE_TEXT}</p>'
    )
    return "".join(_row(e) for e in data.entries) + end


def render_history(data: HistoryPageData, csrf: str, *, paged: bool = False) -> str:
    """The page; ``paged`` (a ``before`` was given) ends an empty page with the end note."""
    if not data.entries:
        body = f'<p class="muted">{NO_MORE_TEXT if paged else EMPTY_TEXT}</p>'
    else:
        body = f'<div data-hist-list>{render_history_rows(data)}</div>'
        if data.next_before is not None:
            body += (
                f'<p data-hist-more><a class="btn g" href="/history?before={data.next_before}">'
                "Load more</a></p>"
            )
    return _page(
        f"{_sub_head(csrf)}"
        '<section class="card"><h3>History</h3>'
        '<p class="muted">What the admins and the owner changed, newest first. '
        "Times are in the server time zone.</p>"
        f"{body}</section>"
        f'<script src="{SCRIPT_PATH}" defer></script>'
    )
