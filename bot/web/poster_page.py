"""HTML of the Poster page of the admin page.

The editor runs from its own file (/static/poster-editor.js); the page carries its data
as JSON blocks and has no inline code.
"""
import json
from dataclasses import asdict
from typing import Any

from bot.poster.template import from_json
from bot.results import ActionResult
from bot.web.pages import (
    _BRAND,
    _checkbox,
    _csrf_field,
    _e,
    _labeled,
    _message,
    _page,
    _sub_head,
    labeled_input,
)
from bot.web.poster_service import PosterPageData

ASSET_IMAGE_PATH = "/poster/assets/image"  # the stored club logo, QR code or image


_CARD_CSS = (
    "<style>.pcard .pc-head,.pcard .pc-channel,.pcard .pc-foot{display:flex;flex-wrap:wrap;"
    "align-items:center;gap:8px 16px}.pcard .pc-head h3{margin:0}"
    ".pcard .pc-head .pill{margin-right:auto}"
    ".pcard .pc-head .row{margin:0}.pcard .pc-channel{margin:12px 0}"
    ".pcard .pc-channel{align-items:flex-start;gap:8px 24px}.pcard .pc-channel .fld{margin:0}"
    ".pcard .pc-side{flex:1 1 260px;min-width:0}.pcard .pc-channel .kv{margin:0;padding:6px 0 0}"
    ".pcard .pc-problems{margin:10px 0 0;padding:8px 12px;border-radius:8px;"
    "border:1px solid #c2415a88;background:#c2415a26}"
    ".pcard .pc-problems p{margin:0 0 4px}.pcard .pc-problems ul{margin:0;padding-left:18px}"
    ".pcard .pc-foot .btn{margin-left:auto}"
    ".pcard .pc-foot{padding-top:12px;border-top:1px solid #ffffff14}"
    ".tgl{position:relative;display:inline-flex;align-items:center;gap:10px;cursor:pointer}"
    ".tgl input{position:absolute;opacity:0;width:44px;height:24px;margin:0;cursor:pointer}"
    ".tgl-track{position:relative;flex:none;width:44px;height:24px;border-radius:999px;"
    "background:#ffffff26;border:1px solid #ffffff55;transition:background .15s}"
    ".tgl-track:after{content:\"\";position:absolute;top:2px;left:2px;width:18px;height:18px;"
    "border-radius:50%;background:#e8eaff;transition:transform .15s}"
    ".tgl input:checked+.tgl-track{background:#2f9e74;border-color:#4cd9a0}"
    ".tgl input:checked+.tgl-track:after{transform:translateX(20px);background:#fff}"
    ".tgl input:focus-visible+.tgl-track{outline:2px solid #2ad4ff;outline-offset:2px}"
    ".tgl-on,.tgl-off{min-width:2.2em;font-weight:600}.tgl-on{display:none;color:#7fe6bb}"
    ".tgl input:checked~.tgl-on{display:inline}.tgl input:checked~.tgl-off{display:none}"
    "@media (prefers-reduced-motion:reduce){.tgl-track,.tgl-track:after{transition:none}}"
    "@media (forced-colors:active){.tgl-track{border:1px solid CanvasText;background:Canvas}"
    ".tgl-track:after{background:CanvasText}"
    ".tgl input:checked+.tgl-track{background:Highlight;border-color:CanvasText}"
    ".tgl input:checked+.tgl-track:after{background:HighlightText}"
    ".tgl input:focus-visible+.tgl-track{outline-color:Highlight}}"
    ".pill{padding:2px 10px;border-radius:999px;border:1px solid;font-size:.9em}"
    ".pill.ok{background:#4cd9a01f;border-color:#4cd9a066}"
    ".pill.err{background:#c2415a26;border-color:#c2415a88}</style>"
)


def _toggle(name: str, label: str, checked: bool) -> str:
    """An on/off switch: a native checkbox (keyboard, form value) drawn as a track."""
    return (
        f'<label class="tgl"><input type="checkbox" role="switch" name="{name}" value="on" '
        f'aria-label="{_e(label)}"{" checked" if checked else ""}>'
        '<span class="tgl-track" aria-hidden="true"></span>'
        '<span class="tgl-on" aria-hidden="true">On</span>'
        '<span class="tgl-off" aria-hidden="true">Off</span></label>'
    )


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
        pill = f'<span class="pill err">{len(data.missing)} problem(s)</span>'
        problems = (
            '<div class="pc-problems"><p><b>Posters stay inactive until this is fixed:</b></p>'
            f"<ul>{items}</ul></div>"
        )
    else:
        pill = '<span class="pill ok">All requirements are met.</span>'
        problems = ""
    return (
        f"{_CARD_CSS}"
        '<section class="card pcard"><form method="post" action="/poster/settings">'
        f'{_csrf_field(csrf)}'
        f'<div class="pc-head"><h3>Event posters</h3>{pill}'
        + _toggle("enabled", "Event posters", enabled)
        + "</div>"
        '<div class="pc-channel">'
        + labeled_input(
            "channel", "Image channel ID", channel,
            helper="Only digits. The channel where the background images are posted. "
            "Empty clears the channel.",
            maxlength=25, check="digits", clear=True, extra=' inputmode="numeric"',
        )
        + f'<div class="pc-side"><p class="kv">{_e(current)}</p>{problems}</div></div>'
        '<div class="pc-foot">'
        + _checkbox("general", "Attach the poster to general announcements", general)
        + _checkbox("start", "Attach the poster to start announcements", start)
        + '<button class="btn" type="submit">Save settings</button></div>'
        "</form></section>"
    )


_ASSET_CARDS = (
    # kind, card title, accepted files, hint, data-file kind for the browser check
    (
        "club_logo", "Club logo", "image/png,image/jpeg",
        "PNG or JPEG, max. 5 MB. A new logo replaces the old one.", "image",
    ),
    (
        "qr", "QR code", "image/png,image/jpeg",
        "PNG or JPEG, max. 5 MB. A new QR code replaces the old one.", "image",
    ),
    (
        "image", "Images", "image/png,image/jpeg",
        "PNG or JPEG, max. 5 MB, at most 20 images.", "image",
    ),
    (
        "font", "Fonts", ".ttf,.otf,font/ttf,font/otf",
        "TTF or OTF, max. 5 MB, at most 10 fonts.", "font",
    ),
)
_ASSETS_CSS = (
    "<style>.agrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));"
    "gap:12px;margin-top:12px}.agrid .card{margin:0;display:flex;flex-direction:column}"
    ".agrid form.up{margin-top:auto}.agrid .fld{width:100%;margin-right:0}"
    ".agrid ul{list-style:none;margin:0 0 12px;padding:0}"
    ".agrid li{display:flex;align-items:center;justify-content:space-between;gap:12px;"
    "margin:6px 0;overflow-wrap:anywhere}.agrid li form{flex:none}"
    ".athumb{display:block;min-width:0;max-width:160px;max-height:120px;object-fit:contain;"
    "border-radius:6px;"
    "background:repeating-conic-gradient(#ffffff1a 0 25%,#0000 0 50%) 0 0/16px 16px}</style>"
)


def _asset_label(kind: str, title: str, asset_id: int, name: str) -> str:
    """An uploaded logo or QR code shows as the image itself, a font by its file name."""
    if kind == "font":
        return f"<span>{_e(name)}</span>"
    thumb = (
        f'<img class="athumb" src="{ASSET_IMAGE_PATH}?id={asset_id}" '
        f'alt="{_e(title)}: {_e(name)}" title="{_e(name)}">'
    )
    return f"{thumb}<span>{_e(name)}</span>" if kind == "image" else thumb


def _asset_card(data: PosterPageData, csrf: str, kind: str, title: str, accept: str,
                hint: str, check: str) -> str:
    rows = "".join(
        f"<li>{_asset_label(kind, title, a.id, a.name)}"
        f'<form method="post" action="/poster/assets/remove">{_csrf_field(csrf)}'
        f'<input type="hidden" name="id" value="{a.id}">'
        f'<button class="btn red" type="submit" aria-label="Remove {_e(a.name)}">Remove'
        "</button></form></li>"
        for a in data.assets
        if a.kind == kind
    )
    listing = f"<ul>{rows}</ul>" if rows else '<p class="muted">Nothing uploaded yet.</p>'
    field_id = f"f-file-{kind}"
    name_field = (
        _labeled(
            "Name",
            f"f-name-{kind}",
            f'<input class="in" type="text" id="f-name-{kind}" name="name" maxlength="100" '
            f'aria-describedby="f-name-{kind}-h">',
            "Shown in the editor. Empty uses the file name.",
        )
        if kind == "image"
        else ""
    )
    licence = (
        '<p class="muted">By uploading a font you confirm that you have the licence to use '
        "it for posters. You are responsible for the licence of every font you upload.</p>"
        if kind == "font"
        else ""
    )
    return (
        f'<section class="card"><h3>{_e(title)}</h3>{listing}'
        '<form class="up" method="post" action="/poster/assets/add" '
        'enctype="multipart/form-data">'
        f'{_csrf_field(csrf)}<input type="hidden" name="kind" value="{kind}">'
        + _labeled(
            "File",
            field_id,
            f'<input class="in" type="file" id="{field_id}" name="file" '
            f'aria-describedby="{field_id}-h" accept="{accept}" data-file="{check}">',
            hint,
        )
        + name_field
        + licence
        + '<div class="actions"><button class="btn" type="submit">Save</button></div>'
        "</form></section>"
    )


def _assets_card(data: PosterPageData, csrf: str) -> str:
    """Club logo, QR code and fonts: one card each, side by side (stacked on phones)."""
    cards = "".join(_asset_card(data, csrf, *spec) for spec in _ASSET_CARDS)
    return f'{_ASSETS_CSS}<div class="agrid">{cards}</div>'


_FONT_NAMES = {
    "michroma": "Michroma",
    "orbitron": "Orbitron",
    "audiowide": "Audiowide",
    "russo_one": "Russo One",
}
EDITOR_SCRIPT = "/static/poster-editor.js"
# The editor is wider than the other pages: list, 9:16 canvas, settings side by side.
_EDITOR_CSS = """<style>
.space{max-width:1120px}
.ed{display:flex;gap:16px;align-items:flex-start;flex-wrap:wrap}
.ed-col{flex:1 1 220px;min-width:0}
.tcard{position:relative}
.tcard .ed-tb{position:absolute;top:10px;right:16px;margin:0}
.ed-col h4,.ed-prev h4{margin:12px 0 6px;font-size:12px;text-transform:uppercase;letter-spacing:1px;
color:#b9c0ff}
.ed-col h4:first-child{margin-top:0}
.ed-prev{margin-top:4px}
.ed-list{list-style:none;margin:0;padding:0}
.ed-list li{display:flex;align-items:center;gap:6px;margin:4px 0;padding:4px 8px;
border:1px solid #ffffff22;border-radius:6px}
.ed-list li.sel{border-color:#ffd600}
.ed-list .pick{flex:1;text-align:left;background:none;border:0;color:inherit;font:inherit;
cursor:pointer;padding:2px 0}
.ed-list .x{background:none;border:0;color:#ff9fb1;font:inherit;cursor:pointer}
.ed-mid{flex:0 1 360px;min-width:0}
.ed-canvas{position:relative;flex:none;width:360px;max-width:100%;aspect-ratio:9/16;
background:#1a1d40;border-radius:4px;overflow:hidden;touch-action:none;user-select:none}
.ed-canvas img{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
.ed-box{position:absolute;border:1.5px dashed #ffd600;color:#fff;font-size:10px;
font-weight:700;overflow:hidden;cursor:move;outline:none}
.ed-box:focus-visible{box-shadow:0 0 0 2px #2ad4ff}
.ed-box.ph{background:#ffffff14;border-color:#b9c0ff}
.ed-box.off{opacity:.35;border-color:#888}
.ed-box.sel{border-style:solid;border-width:2.5px;overflow:visible;z-index:2}
.ed-box .grip{display:none;position:absolute;right:-6px;bottom:-6px;width:12px;height:12px;
background:#ffd600;cursor:nwse-resize}
.ed-box.sel .grip{display:block}
.ed-box span{position:absolute;left:0;top:0;max-width:100%;overflow:hidden;
white-space:nowrap;text-overflow:ellipsis;padding:0 3px;background:#000000a0;
pointer-events:none}
.ed-f{display:flex;justify-content:space-between;align-items:center;gap:8px;margin:5px 0}
.ed-f>span,.ed-f>label{font-size:12px;color:#b9c0ff}
.ed-f .in{width:130px;margin:0}
.ed-f input[type=number].in{width:80px}
.ed-f textarea.in{width:100%;min-height:44px}
.ed-f.wide{flex-direction:column;align-items:stretch}
.ed-count{display:flex;gap:4px;align-items:center}
.ed-count .in{width:64px;margin:0}
#pe-status{min-height:1.4em;margin:6px 0 0;font-size:12.5px}
.ed-tb{display:flex;justify-content:flex-end;margin-bottom:8px}
.ed-presets .ed-f{margin:0 0 6px}.ed-presets .ed-f .in{width:100%}
.ed-presets .actions{justify-content:flex-start;margin:6px 0 0}
.ed-presets .muted{margin:4px 0}
.ed-foot{display:flex;justify-content:space-between;align-items:center;gap:12px;
flex-wrap:wrap;margin-top:16px;padding-top:14px;border-top:1px solid #ffffff22}
.ed-fsbar{display:none;justify-content:space-between;align-items:center;gap:8px;
flex-wrap:wrap;margin-bottom:8px}
.ed-fsbar>span:last-child{display:flex;gap:6px}
.ed-wrap.fs{display:flex;flex-direction:column;box-sizing:border-box;width:100%;height:100%;
padding:12px;background:#05060f;overflow:hidden}
.ed-wrap.fs-over{position:fixed;inset:0;z-index:1000;width:auto;height:auto}
.ed-wrap.fs .ed-tb,.tcard .ed-wrap.fs .ed-tb{display:none}
.ed-wrap.fs .ed-fsbar{display:flex}
.ed-wrap.fs .ed{flex:1 1 auto;min-height:0;flex-wrap:nowrap;align-items:stretch}
.ed-wrap.fs .ed-col{flex:0 0 240px;min-height:0;overflow-y:auto;padding-right:4px}
.ed-prev{width:360px;max-width:100%}
.ed-wrap.fs .ed-mid{flex:1 1 auto;display:flex;flex-direction:column;align-items:center}
.ed-wrap.fs .ed-canvas{width:auto;max-width:none;
height:max(200px,min(calc(100vh - 200px),calc((100vw - 580px) * 16 / 9)))}
body.pe-lock{overflow:hidden}
/* a filter on the card would pin the fixed overlay to the card, not the window */
body.pe-lock .card{backdrop-filter:none}
</style>"""


def _json_block(element_id: str, value: Any) -> str:
    """Data for the editor; ``<`` is escaped so no text can end the block."""
    raw = json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")
    return f'<script type="application/json" id="{element_id}">{raw}</script>'


def _fonts(data: PosterPageData) -> list[dict[str, str]]:
    names = {f"upload:{a.id}": a.name for a in data.assets if a.kind == "font"}
    return [
        {"id": font_id, "name": _FONT_NAMES.get(font_id) or names.get(font_id, font_id)}
        for font_id in data.font_ids
    ]


def _based_on(data: PosterPageData, preset_ref: str | None) -> dict[str, Any]:
    """The base shown to the editor: the stored one, or ``preset_ref`` after Cancel."""
    if preset_ref is None or preset_ref == data.based_on.get("ref"):
        return data.based_on
    for entry in data.presets:
        if entry["ref"] == preset_ref:
            return {"ref": preset_ref, "name": entry["name"], "removed": False}
    return {"ref": "", "name": "", "removed": False}


_PRESET_BAR = (
    '<div class="ed-presets"><div class="ed-f wide"><label for="pe-preset">Preset</label>'
    '<select class="in" id="pe-preset"></select></div>'
    '<p class="muted" id="pe-based-on"></p><p class="muted" id="pe-modified" hidden></p>'
    '<div class="actions">'
    '<button class="btn g sm" type="button" id="pe-preset-reset">Reset to preset</button>'
    '<button class="btn g sm" type="button" id="pe-preset-save">Save as preset</button>'
    '<button class="btn g sm" type="button" id="pe-preset-update">Update preset</button>'
    '<button class="btn red sm" type="button" id="pe-preset-delete">Delete preset</button>'
    "</div></div>"
)


def _editor_card(
    data: PosterPageData, csrf: str, template_json: str | None, preset_ref: str | None = None
) -> str:
    # Kept edits (refused save, Cancel) are unsaved: the editor asks before leaving.
    edited = ' data-edited="1"' if template_json is not None else ""
    events = "".join(
        f'<option value="{_e(ev.page_id)}">{_e(ev.date.isoformat())} {_e(ev.event_id)}</option>'
        for ev in data.events
    )
    return (
        f'{_EDITOR_CSS}<section class="card tcard"><h3>Template</h3>'
        + _json_block(
            "poster-template", asdict(from_json(template_json or data.template_json))
        )
        + _json_block("poster-presets", data.presets)
        + _json_block("poster-based-on", _based_on(data, preset_ref))
        + _json_block("poster-fonts", _fonts(data))
        + _json_block(
            "poster-images",
            [{"id": a.id, "name": a.name} for a in data.assets if a.kind == "image"],
        )
        + '<p class="muted">Drag a box to move it, drag its corner to resize it. Arrow keys '
        "move the selected box by 1 px, with Shift by 10 px. Saving applies to all events.</p>"
        '<div class="ed-wrap" id="pe-wrap">'
        '<div class="ed-tb"><button class="btn g" type="button" id="pe-fs">'
        "\u26f6 Full screen</button></div>"
        '<div class="ed-fsbar" id="pe-fs-bar">'
        '<span class="muted">Poster template \u00b7 full screen</span><span>'
        '<button class="btn sm" type="submit" form="pe-save">Save</button>'
        '<button class="btn g sm" type="button" id="pe-fs-exit">\u2715 Exit full screen'
        "</button></span></div>"
        f'<div class="ed" id="pe-editor"{edited}>'
        f'<div class="ed-col"><h4>Presets</h4>{_PRESET_BAR}'
        '<h4>Elements</h4><ul class="ed-list" id="pe-elements"></ul>'
        '<button class="btn g" type="button" id="pe-add">+ Add own text</button>'
        '<button class="btn g" type="button" id="pe-add-line">+ Add line</button>'
        '<button class="btn g" type="button" id="pe-add-frame">+ Add frame</button>'
        '<button class="btn g" type="button" id="pe-add-image">+ Add image</button>'
        "<h4>Whole poster</h4>"
        '<label class="ed-f"><span>Darken background (%)</span>'
        '<input class="in" type="number" id="pe-darken" min="0" max="90" step="1"></label>'
        '<label class="ed-f"><span>Text outline</span>'
        '<input type="checkbox" id="pe-outline"></label>'
        '<label class="ed-f"><span>Font for all elements</span>'
        '<select class="in" id="pe-font-all"></select></label>'
        '<button class="btn g" type="button" id="pe-font-all-apply">Apply to all</button></div>'
        '<div class="ed-mid"><div class="ed-canvas" id="pe-canvas">'
        '<img id="pe-bg" alt="" hidden></div><p id="pe-status" role="status"></p>'
        '<div class="ed-prev"><h4>Preview</h4>'
        '<div class="ed-f"><label for="pe-count">Test with N DJs</label><span class="ed-count">'
        '<button class="btn g" type="button" id="pe-minus" aria-label="One DJ less">-</button>'
        '<input class="in" type="number" id="pe-count" min="1" max="100" value="6" '
        'aria-label="Number of test DJs">'
        '<button class="btn g" type="button" id="pe-plus" aria-label="One DJ more">+</button>'
        "</span></div>"
        '<label class="ed-f"><span>Event</span><select class="in" id="pe-event">'
        f'<option value="">Sample DJs</option>{events}</select></label></div>'
        '</div>'
        '<div class="ed-col"><h4 id="pe-selected">Selected: nothing</h4>'
        '<div id="pe-props"></div>'
        "</div></div></div>"
        '<div class="ed-foot">'
        f'<form method="post" action="/poster/template/reset" id="pe-reset">{_csrf_field(csrf)}'
        '<input type="hidden" name="template" value="">'
        '<input type="hidden" name="preset" value="">'
        '<button class="btn red" type="submit">Reset to default template</button></form>'
        f'<form method="post" action="/poster/template/save" id="pe-save">{_csrf_field(csrf)}'
        '<input type="hidden" name="template" value="">'
        '<input type="hidden" name="preset" value="">'
        '<button class="btn lg" type="submit">Save template for all posters</button></form>'
        "</div></section>"
        f'<script src="{EDITOR_SCRIPT}" defer></script>'
    )


def render_poster(
    data: PosterPageData,
    csrf: str,
    message: ActionResult | None = None,
    *,
    settings_values: dict[str, str] | None = None,
    template_json: str | None = None,
    preset_ref: str | None = None,
) -> str:
    """The Poster page. ``settings_values`` keep the typed settings, ``template_json``
    (a valid template) the edited layout and ``preset_ref`` its base after a refused save."""
    return _page(
        f"{_sub_head(csrf)}"
        f"{_message(message)}"
        f"{_settings_card(data, csrf, settings_values)}"
        f"{_editor_card(data, csrf, template_json, preset_ref)}"
        f"{_assets_card(data, csrf)}"
    )


def render_template_confirm(
    csrf: str,
    action: str,
    affected: int,
    template_json: str | None,
    *,
    back_json: str | None = None,
    preset: str = "",
) -> str:
    """Ask before a template is stored: ``action`` is "save" or "reset".

    Cancel posts ``back_json`` (the editor's layout) back, so the edits stay.
    """
    noun = "event" if affected == 1 else "events"
    verb = "Save this template" if action == "save" else "Reset the template to the default"
    hidden = (
        f'<input type="hidden" name="template" value="{_e(template_json)}">'
        if template_json is not None
        else ""
    )
    back = (
        f'<input type="hidden" name="template" value="{_e(back_json)}">'
        if back_json is not None
        else ""
    )
    ref = f'<input type="hidden" name="preset" value="{_e(preset)}">'
    # Confirm on a reset stores no base; Cancel keeps the real one.
    confirm_ref = '<input type="hidden" name="preset" value="">' if action == "reset" else ref
    return _page(
        f'<div class="top"><div class="brand">{_BRAND}</div></div>'
        f'<section class="card"><h3>{_e(verb)}?</h3>'
        f"<p>{affected} upcoming {noun} will get a new poster for review.</p>"
        '<div class="actions">'
        f'<form method="post" action="/poster/template/{_e(action)}">{_csrf_field(csrf)}'
        f'<input type="hidden" name="confirm" value="1">{hidden}{confirm_ref}'
        '<button class="btn" type="submit">Confirm</button></form>'
        f'<form class="cancel" method="post" action="/poster/template/save">{_csrf_field(csrf)}'
        f'<input type="hidden" name="back" value="1">{back}{ref}'
        '<button class="btn g" type="submit">Cancel</button></form></div></section>'
    )
