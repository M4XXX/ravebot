"""The DJ applications page of the admin page: the switches, the application channel,
what is missing, the open count and the declined list with a Clear button per row."""
from __future__ import annotations

from bot.web.pages import _csrf_field, _e, _message, _page, _sub_head, toggle
from bot.web.service import ActionResult, DjApplicationsPageData


def _status_lines(data: DjApplicationsPageData) -> str:
    lines = ""
    if data.missing:
        lines += (
            '<p class="msg err">Missing before applications can be turned on: '
            f"{_e(', '.join(data.missing))}.</p>"
        )
    if data.channel_problems:
        lines += (
            '<p class="msg err">The bot lacks these permissions in the application channel: '
            f"{_e(', '.join(data.channel_problems))}.</p>"
        )
    return lines


def _settings_card(data: DjApplicationsPageData, csrf: str) -> str:
    current = data.settings
    state = "DJ applications are on." if current.enabled else "DJ applications are off."
    channel = "" if current.channel_id is None else str(current.channel_id)
    return (
        '<section class="card"><h3>DJ applications</h3>'
        '<form method="post" action="/dj-applications/settings">'
        f"{_csrf_field(csrf)}"
        '<div class="cardhead">'
        + toggle("enabled", "Members can apply as DJ", current.enabled)
        + f"</div><p class=\"kv\">{_e(state)}</p>"
        '<label for="f-dja-channel">Application channel ID</label>'
        '<input class="in" id="f-dja-channel" name="channel" inputmode="numeric" '
        f'maxlength="20" autocomplete="off" value="{_e(channel)}">'
        '<p class="muted">The channel where the bot posts the Apply as DJ button. '
        "Leave it empty to clear it.</p>"
        '<div class="cardhead">'
        + toggle("review", "Require admin review", current.review)
        + "<span>Require admin review</span></div>"
        '<p class="muted">On: an admin accepts or declines in the DJ management channel. '
        "Off: the DJ role is given at once.</p>"
        f"{_status_lines(data)}"
        f'<p class="kv">{_e(str(data.open_count))} open</p>'
        '<div class="actions"><button class="btn" type="submit">Save</button></div>'
        "</form></section>"
    )


def _declined_card(data: DjApplicationsPageData, csrf: str) -> str:
    if not data.declined:
        body = '<p class="muted">No declined applicants.</p>'
    else:
        rows = "".join(
            f"<tr><td>{_e(row.name)}</td><td>{_e(row.decided_by)}</td><td>{_e(row.date)}</td>"
            '<td><form method="post" action="/dj-applications/clear">'
            f'{_csrf_field(csrf)}<input type="hidden" name="id" value="{row.application_id}">'
            '<button class="btn red" type="submit">Clear</button></form></td></tr>'
            for row in data.declined
        )
        body = (
            "<table><thead><tr><th>Applicant</th><th>Declined by</th><th>Applied</th>"
            f"<th></th></tr></thead><tbody>{rows}</tbody></table>"
        )
    return (
        '<section class="card"><h3>Declined applicants</h3>'
        '<p class="muted">A declined member cannot apply again until the decline is '
        f"cleared.</p>{body}</section>"
    )


def render_dj_applications(
    data: DjApplicationsPageData, csrf: str, message: ActionResult | None = None
) -> str:
    return _page(
        f"{_sub_head(csrf)}{_message(message)}"
        f"{_settings_card(data, csrf)}{_declined_card(data, csrf)}"
    )
