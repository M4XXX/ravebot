"""HTML of the Poster page of the admin page (no script: the editor adds its own file)."""
from bot.results import ActionResult
from bot.web.pages import _BRAND, _checkbox, _csrf_field, _e, _labeled, _message, _page
from bot.web.poster_service import PosterPageData


def _settings_card(data: PosterPageData, csrf: str, values: dict[str, str] | None) -> str:
    stored = data.settings
    if values is None:
        channel = str(stored.channel_id) if stored.channel_id else ""
        enabled, general, start = stored.enabled, stored.general, stored.start
    else:
        channel = values.get("channel", "")
        enabled, general, start = "enabled" in values, "general" in values, "start" in values
    if stored.channel_id is None:
        current = "No image channel is set."
    elif data.channel_name:
        current = f"Current image channel: #{data.channel_name} ({stored.channel_id})"
    else:
        current = f"Current image channel: {stored.channel_id} (not found on the server)"
    if data.missing:
        items = "".join(f"<li>{_e(line)}</li>" for line in data.missing)
        status = (
            '<p class="msg err">Posters stay inactive until this is fixed:</p>'
            f"<ul>{items}</ul>"
        )
    else:
        status = '<p class="msg ok">All requirements are met.</p>'
    return (
        '<section class="card"><h3>Event posters</h3>'
        f'<p class="kv">{_e(current)}</p>{status}'
        f'<form method="post" action="/poster/settings">{_csrf_field(csrf)}'
        + _checkbox("enabled", "Event posters on", enabled)
        + _labeled(
            "Image channel ID",
            f'<input class="in" type="text" name="channel" value="{_e(channel)}" '
            'maxlength="25" inputmode="numeric" placeholder="Image channel ID" '
            'aria-label="Image channel ID" autocomplete="off">',
            "The channel where the background images are posted. Empty clears the channel.",
        )
        + _checkbox("general", "Attach the poster to general announcements", general)
        + _checkbox("start", "Attach the poster to start announcements", start)
        + '<div class="actions"><button class="btn" type="submit">Save settings</button></div>'
        "</form></section>"
    )


def render_poster(
    data: PosterPageData,
    csrf: str,
    message: ActionResult | None = None,
    *,
    settings_values: dict[str, str] | None = None,
) -> str:
    """The Poster page. ``settings_values`` keep the typed settings after a refused save."""
    return _page(
        f'<div class="top"><div class="brand">{_BRAND}</div>'
        '<a class="btn g" href="/">Back</a></div>'
        f"{_message(message)}"
        f"{_settings_card(data, csrf, settings_values)}"
    )


def render_template_confirm(
    csrf: str, action: str, affected: int, template_json: str | None
) -> str:
    """Ask before a template is stored: ``action`` is "save" or "reset"."""
    noun = "event" if affected == 1 else "events"
    verb = "Save this template" if action == "save" else "Reset the template to the default"
    hidden = (
        f'<input type="hidden" name="template" value="{_e(template_json)}">'
        if template_json is not None
        else ""
    )
    return _page(
        f'<div class="top"><div class="brand">{_BRAND}</div></div>'
        f'<section class="card"><h3>{_e(verb)}?</h3>'
        f"<p>{affected} upcoming {noun} will get a new poster for review.</p>"
        f'<form method="post" action="/poster/template/{_e(action)}">{_csrf_field(csrf)}'
        f'<input type="hidden" name="confirm" value="1">{hidden}'
        '<div class="actions"><button class="btn" type="submit">Confirm</button>'
        '<a class="btn g" href="/poster">Cancel</a></div></form></section>'
    )
