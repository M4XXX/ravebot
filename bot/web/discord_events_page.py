"""The Discord events page of the admin page: the on/off switch with the permission line,
the template of the Discord event description and the font of the event picture."""
from __future__ import annotations

from bot.services.announcement_template import (
    DEFAULT_TEMPLATES,
    DISCORD_EVENT,
    DISCORD_EVENT_LIMIT,
    MAX_LENGTH,
    PLACEHOLDERS,
    TemplateCheck,
)
from bot.web.overview import Permission, _permission_html
from bot.web.pages import (
    _PLACEHOLDER_HELP,
    TEMPLATE_MAXLENGTH,
    _ann_check_panel,
    _csrf_field,
    _e,
    _labeled,
    _message,
    _page,
    _sub_head,
    labeled_textarea,
    toggle,
)
from bot.web.service import ActionResult, DiscordEventsPageData

PERMISSION_NAME = "Create Events"
PERMISSION_PURPOSE = "Discord events"
PERMISSION_HINT = (
    'Give the bot\'s role the "Create Events" or "Manage Events" permission '
    "(Server Settings, Roles), otherwise no Discord events are created."
)
_SAVE = "/discord-events/template/save"
_CHECK = "/discord-events/template/check"
_PREVIEW = "/discord-events/preview"
_FONT = "/discord-events/font"
SCRIPT_PATH = "/static/discord-events.js"


def _switch_card(data: DiscordEventsPageData, csrf: str) -> str:
    on = data.settings.enabled
    state = "Discord events are on." if on else "Discord events are off."
    perm = Permission(PERMISSION_NAME, PERMISSION_PURPOSE, data.permission_ok, ())
    hint = (
        '<p class="muted">The bot may create and edit events.</p>'
        if data.permission_ok
        else f'<p class="msg err">{_e(PERMISSION_HINT)}</p>'
    )
    return (
        '<section class="card">'
        f'<form method="post" action="/discord-events/settings" data-de-form>{_csrf_field(csrf)}'
        '<div class="cardhead"><h3>Discord events</h3>'
        + toggle(
            "enabled", "Create a Discord event for every fully booked event", on,
            attrs="data-de-switch",
        )
        + "</div>"
        '<p class="muted" role="status" data-de-status></p>'
        f'<p class="kv" data-de-state>{_e(state)}</p>'
        f'<div class="perm">{_permission_html(perm)}</div>{hint}'
        '<noscript><div class="actions"><button class="btn" type="submit">Save</button>'
        "</div></noscript></form>"
        '<p class="muted">When an event is fully booked, the bot creates an event on the '
        "server's Events tab with the time, location, the description below and, once the "
        "poster is approved, a cover picture. It keeps it up to date and deletes it when the "
        "event is canceled. Switching off creates no new Discord events.</p>"
        "</section>"
    )


def _template_card(
    data: DiscordEventsPageData, csrf: str, draft: str | None, check: TemplateCheck | None
) -> str:
    stored = data.settings.template
    text = stored if draft is None else draft
    default = DEFAULT_TEMPLATES[DISCORD_EVENT]
    state = "the default template" if stored == default else "a custom template"
    names = "".join(
        f"<dt>{_e('{' + name + '}')}</dt><dd>{_e(_PLACEHOLDER_HELP.get(name, ''))}</dd>"
        for name in PLACEHOLDERS[DISCORD_EVENT]
    )
    panel = (
        _ann_check_panel(check, data.event, DISCORD_EVENT_LIMIT, data.names)
        if check is not None else ""
    )
    return (
        '<section class="card"><h3>Event description template</h3>'
        '<p class="muted">The description of each Discord event. The stored text is '
        f"{state}. Discord markdown works. A filled text over {DISCORD_EVENT_LIMIT} "
        "characters is shortened: whole lineup lines are cut from the end.</p>"
        f'<form method="post" action="{_SAVE}">{_csrf_field(csrf)}'
        + labeled_textarea(
            "text", "Event description template", text, maxlength=TEMPLATE_MAXLENGTH,
            rows=12, field_id="f-text-discord-event", css="in ta",
            helper=f"Placeholders from the list below · max. {TEMPLATE_MAXLENGTH} "
            f"characters (filled in: {DISCORD_EVENT_LIMIT} shown, max. {MAX_LENGTH}).",
            extra=f' data-placeholders="{_e(" ".join(PLACEHOLDERS[DISCORD_EVENT]))}"',
        )
        + '<div class="actions">'
        f'<button class="btn g" type="submit" formaction="{_CHECK}">Check and preview</button>'
        '<button class="btn" type="submit">Save</button></div></form>'
        f"{panel}"
        f'<dl class="ph">{names}</dl>'
        '<p class="muted">Write {{ and }} for a literal brace. Save always runs the check '
        "first and refuses a template that cannot be used. An empty text means the default "
        "template.</p>"
        f'<form method="post" action="{_SAVE}">{_csrf_field(csrf)}'
        '<input type="hidden" name="text" value="">'
        '<button class="btn red" type="submit">Reset to default</button></form>'
        "</section>"
    )


def _font_card(data: DiscordEventsPageData, csrf: str) -> str:
    chosen = data.settings.cover_font
    gone = bool(chosen) and chosen not in data.fonts
    default = f"Poster title font ({data.poster_font})"
    if gone:
        state = f"The chosen font was removed, so the {default[0].lower()}{default[1:]} is used."
    elif chosen:
        state = f"Own choice: {data.fonts[chosen]}. Poster title font: {data.poster_font}."
    else:
        state = f"In use: {default[0].lower()}{default[1:]}."
    options = "".join(
        f'<option value="{_e(font_id)}"{" selected" if font_id == chosen else ""}>'
        f"{_e(name)}</option>"
        for font_id, name in [("", default), *data.fonts.items()]
    )
    reset = (
        f'<form method="post" action="{_FONT}">{_csrf_field(csrf)}'
        '<input type="hidden" name="font" value="">'
        '<button class="btn red" type="submit">Reset to poster font</button></form>'
        if chosen else ""
    )
    return (
        '<section class="card"><h3>Event picture font</h3>'
        f'<p class="kv">{_e(state)}</p>'
        '<p class="muted">The font on the cover picture of all Discord events. It follows the '
        "title font of the poster template until you choose another one here. The poster "
        "template and the lineup posters are never changed. Pictures of existing Discord events "
        "are updated without a new poster review.</p>"
        f'<form method="post" action="{_FONT}">{_csrf_field(csrf)}'
        + _labeled("Font", "f-de-font", f'<select class="in" id="f-de-font" name="font">{options}'
                   "</select>")
        + '<div class="actions"><button class="btn" type="submit">Save</button></div></form>'
        f"{reset}</section>"
    )


def _preview_card() -> str:
    box = "border:1px solid #ffffff22;border-radius:8px;padding:12px;max-width:420px"
    cover = (
        "height:90px;border-radius:6px;background:#ffffff14;display:flex;"
        "align-items:center;justify-content:center;opacity:.6;margin-bottom:8px"
    )
    return (
        f'<section class="card" data-de-preview data-de-preview-url="{_PREVIEW}">'
        "<h3>Preview</h3>"
        f'<div style="{box}">'
        f'<div style="{cover}">Cover picture</div>'
        '<p class="muted" style="margin:0" data-de-pv-when></p>'
        '<p style="margin:4px 0;font-weight:600" data-de-pv-name></p>'
        '<p class="muted" style="margin:0 0 8px" data-de-pv-location></p>'
        '<div class="dc" style="margin:0;padding:0;background:none" '
        "data-de-pv-description></div></div>"
        '<p class="msg err" role="status" data-de-pv-problems hidden></p>'
        '<p class="muted">Preview with the next upcoming event, or sample data when there is '
        "none. Nothing is sent to Discord.</p>"
        "</section>"
    )


def render_discord_events(
    data: DiscordEventsPageData,
    csrf: str,
    message: ActionResult | None = None,
    draft: str | None = None,
    checked: TemplateCheck | None = None,
) -> str:
    """The Discord events page. ``draft`` keeps typed text after a check or a refused save;
    ``checked`` is the check result shown under the editor."""
    return _page(
        f"{_sub_head(csrf)}{_message(message)}"
        f"{_switch_card(data, csrf)}"
        f"{_template_card(data, csrf, draft, checked)}"
        f"{_font_card(data, csrf)}"
        f"{_preview_card()}"
        f'<script src="{SCRIPT_PATH}" defer></script>'
    )
