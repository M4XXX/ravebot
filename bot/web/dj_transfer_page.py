"""Pages of the DJ export and import (admin page, Data and backup area).

Every value from the database or from an uploaded file is escaped; links are shown as
text, never as clickable links. The pages need no JavaScript: Export all is a second
submit button, and every collision's choice is a radio pair with Keep old checked.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from bot.results import ActionResult
from bot.services.dj_transfer import Collision, FieldDiff, ImportResult, Preview
from bot.services.dj_transfer_file import FileDj
from bot.web.pages import _csrf_field, _e, _labeled, _message, _page, _sub_head

BACK = ("/data", "Back to Data and backup")
EMPTY = "(empty)"
_CSS = (
    "<style>"
    ".dt-list label.row{cursor:pointer}.dt-list input{width:18px;height:18px;margin:0}"
    ".dt-table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}"
    ".dt-table th,.dt-table td{padding:6px 8px;text-align:left;vertical-align:top;"
    "border-bottom:1px solid #ffffff18;overflow-wrap:anywhere}"
    ".dt-table th{font-size:11px;text-transform:uppercase;letter-spacing:.8px;color:#b9c0ff}"
    ".dt-table tr.diff td{background:#ffb86b1f}"
    ".dt-table .mark{font-size:11px;color:#ffd9a8;display:block}"
    ".dt-empty{opacity:.65;font-style:italic}"
    ".dt-choice{border:0;margin:8px 0 0;padding:0;display:flex;gap:18px;flex-wrap:wrap}"
    ".dt-choice legend{padding:0;margin-bottom:6px;font-weight:600}"
    ".dt-choice label{display:inline-flex;gap:6px;align-items:center;cursor:pointer}"
    ".dt-logo{display:block;width:64px;height:64px;object-fit:cover;border-radius:8px}"
    "</style>"
)


def _identity(dj_id: int, discord_name: str | None) -> str:
    if dj_id > 0:
        return f"Discord ID {dj_id}"
    return f"guest @{discord_name}" if discord_name else "guest"


def _file_identity(dj: FileDj) -> str:
    if dj.discord_id is not None:
        return f"Discord ID {dj.discord_id}"
    return f"guest @{dj.discord_name}" if dj.discord_name else "guest"


# --- export ---


def _export_row(row: Mapping[str, Any]) -> str:
    dj_id = int(row["discord_user_id"])
    details = [_identity(dj_id, row.get("discord_name")), row.get("stream_url_primary") or ""]
    if row.get("stream_url_backup"):
        details.append(f"backup {row['stream_url_backup']}")
    details.append("logo" if row.get("has_logo") else "no logo")
    small = " · ".join(_e(d) for d in details if d)
    return (
        f'<label class="row"><input type="checkbox" name="dj" value="{_e(dj_id)}">'
        f'<span class="who"><b>{_e(row["dj_name"])}</b><small>{small}</small></span></label>'
    )


def render_export(
    rows: Sequence[Mapping[str, Any]], csrf: str, message: ActionResult | None = None
) -> str:
    if not rows:
        body = '<p class="muted">No DJs yet, so there is nothing to export.</p>'
    else:
        items = "".join(_export_row(r) for r in rows)
        body = (
            '<form method="post" action="/djs/export">'
            f'{_csrf_field(csrf)}<div class="dt-list">{items}</div>'
            '<div class="actions">'
            '<button class="btn g" type="submit" name="scope" value="selected">'
            "Export selected</button>"
            '<button class="btn" type="submit" name="scope" value="all">Export all</button>'
            "</div></form>"
        )
    card = (
        f'<section class="card"><h3>Export DJs ({len(rows)})</h3>'
        "<p>Tick the DJs to export and press Export selected, or press Export all. The file "
        "holds each DJ's name, VRChat name, stream and backup link, Discord identity and "
        "logo.</p>"
        '<p class="muted">Not in the file: bookings, events, onboarding and the automatic '
        "booking switch. Exporting changes nothing.</p>"
        f"{body}</section>"
    )
    return _css_page(csrf, message, card)


def _css_page(csrf: str, message: ActionResult | None, *cards: str) -> str:
    """A sub page of Data and backup with the page's own styles."""
    return _page(_CSS + _sub_head(csrf, *BACK) + _message(message) + "".join(cards))


# --- import: upload ---


def render_import(csrf: str, message: ActionResult | None = None) -> str:
    card = (
        '<section class="card"><h3>Import DJs</h3>'
        "<p>Upload a file from Export DJs. The bot checks the whole file and shows a preview: "
        "new DJs, DJs that match an existing one, and entries that cannot be imported. "
        "Nothing is written before you press Import on the preview.</p>"
        '<p class="muted">An import only adds and, where you choose Use new, overwrites DJ '
        "profiles. It never removes a DJ and never touches events or bookings.</p>"
        '<form method="post" action="/djs/import" enctype="multipart/form-data">'
        f"{_csrf_field(csrf)}"
        + _labeled(
            "DJ export file",
            "f-djfile",
            '<input class="in" type="file" id="f-djfile" name="djfile" '
            'accept=".zip,application/zip" aria-describedby="f-djfile-h" required>',
            "A .zip file from Export DJs.",
            wide=True,
        )
        + '<div class="actions"><button class="btn" type="submit">Check the file</button>'
        '<a class="btn g cancel" href="/data">Cancel</a></div></form></section>'
    )
    return _css_page(csrf, message, card)


# --- import: preview ---


def _logo_img(src: str, alt: str) -> str:
    return f'<img class="dt-logo" src="{_e(src)}" alt="{_e(alt)}" width="64" height="64">'


def _value(value: str | None) -> str:
    return _e(value) if value else f'<span class="dt-empty">{EMPTY}</span>'


def _new_row(dj: FileDj, token: str) -> str:
    details = [_file_identity(dj), dj.link]
    if dj.vrchat:
        details.append(f"VRChat {dj.vrchat}")
    if dj.alt_link:
        details.append(f"backup {dj.alt_link}")
    small = " · ".join(_e(d) for d in details)
    logo = (
        _logo_img(f"/djs/import/logo/{token}/{dj.ref}", f"Logo of {dj.name}")
        if dj.logo else '<span class="tag g">no logo</span>'
    )
    return (
        f'<div class="row">{logo}<div class="who"><b>{_e(dj.name)}</b>'
        f"<small>{small}</small></div></div>"
    )


def _diff_row(diff: FieldDiff, collision: Collision, token: str) -> str:
    if diff.label == "Logo":
        row = collision.existing[0]
        old = (
            _logo_img(f"/djs/logo/{int(row['discord_user_id'])}", "The logo in the bot")
            if diff.old else _value(None)
        )
        new = (
            _logo_img(f"/djs/import/logo/{token}/{collision.ref}", "The logo in the file")
            if diff.new else _value(None)
        )
    else:
        old, new = _value(diff.old), _value(diff.new)
    marks = []
    if diff.differs:
        marks.append("differs")
    if diff.info:
        marks.append("shown only, Use new keeps it")
    mark = f'<span class="mark">{_e(", ".join(marks))}</span>' if marks else ""
    css = ' class="diff"' if diff.differs else ""
    return (
        f'<tr{css}><th scope="row">{_e(diff.label)}{mark}</th>'
        f"<td>{old}</td><td>{new}</td></tr>"
    )


def _collision(collision: Collision, token: str) -> str:
    dj = collision.dj
    names = " and ".join(f"<b>{_e(r['dj_name'])}</b>" for r in collision.existing)
    on = ", ".join(collision.matched_on)
    head = (
        f'<h4 style="margin:0 0 6px">{_e(dj.name)} '
        f'<span class="muted">matches {names} on {_e(on)}</span></h4>'
    )
    if collision.can_overwrite:
        options = (
            f'<label><input type="radio" name="choice_{_e(collision.ref)}" value="keep" checked>'
            " Keep old</label>"
            f'<label><input type="radio" name="choice_{_e(collision.ref)}" value="use">'
            " Use new</label>"
        )
        locked = ""
    else:
        listed = "".join(
            f"<li>{_e(r['dj_name'])} "
            f"({_e(_identity(int(r['discord_user_id']), r.get('discord_name')))})</li>"
            for r in collision.existing
        )
        locked = (
            '<p class="msg warn">Use new is not possible: this DJ matches two different DJs '
            "in the bot, and overwriting either would leave a duplicate. The DJs in the bot:"
            f"</p><ul>{listed}</ul>"
        )
        options = (
            f'<label><input type="radio" name="choice_{_e(collision.ref)}" value="keep" checked>'
            " Keep old</label>"
        )
    table = (
        '<table class="dt-table"><thead><tr><th scope="col">Field</th>'
        '<th scope="col">In the bot</th><th scope="col">In the file</th></tr></thead><tbody>'
        + "".join(_diff_row(d, collision, token) for d in collision.diffs)
        + "</tbody></table>"
    )
    choice = (
        f'<fieldset class="dt-choice"><legend>Choice for {_e(dj.name)}</legend>'
        f"{options}</fieldset>"
    )
    return f'<section class="card">{head}{locked}{table}{choice}</section>'


def _counts(preview: Preview) -> str:
    return (
        f"{len(preview.new)} new, {len(preview.collisions)} collisions, "
        f"{len(preview.identical)} already identical, {len(preview.rejected)} cannot be "
        "imported."
    )


def _group(title: str, explain: str, rows: str) -> str:
    note = f'<p class="muted">{_e(explain)}</p>' if explain else ""
    return f'<section class="card"><h3>{_e(title)}</h3>{note}{rows}</section>'


def render_preview(preview: Preview, csrf: str) -> str:
    token = preview.token
    summary = (
        '<section class="card"><h3>Import preview</h3>'
        f"<p>{_e(_counts(preview))}</p>"
        '<p class="muted">Nothing is written before you press Import. Every collision stays '
        "Keep old unless you choose Use new. Use new overwrites the profile fields with the "
        f"file's values; {EMPTY} in the file clears the value. A DJ keeps their identity and "
        "bookings.</p></section>"
    )
    parts: list[str] = []
    if preview.new:
        parts.append(_group(
            f"New ({len(preview.new)})", "These DJs are added.",
            "".join(_new_row(dj, token) for dj in preview.new),
        ))
    if preview.collisions:
        parts.append(_group(
            f"Collisions ({len(preview.collisions)})",
            "Each of these matches a DJ in the bot. Choose per DJ.", "",
        ))
        parts += [_collision(c, token) for c in preview.collisions]
    if preview.identical:
        parts.append(_group(
            f"Already identical ({len(preview.identical)})",
            "The bot already has these DJs with the same profile, so they are skipped. "
            "Check the identities if they differ.",
            "".join(
                f'<div class="row"><div class="who"><b>{_e(i.dj.name)}</b><small>'
                f"in the bot: {_e(i.existing_name)}, {_e(i.existing_identity)} \u00b7 "
                f"in the file: {_e(i.file_identity)}</small></div></div>"
                for i in preview.identical
            ),
        ))
    if preview.rejected:
        parts.append(_group(
            f"Cannot be imported ({len(preview.rejected)})", "",
            "".join(
                f'<div class="row"><div class="who"><b>{_e(r.label)}</b>'
                f"<small>{_e(r.reason)}</small></div></div>"
                for r in preview.rejected
            ),
        ))
    form = (
        '<form method="post" action="/djs/import/apply">'
        f'{_csrf_field(csrf)}<input type="hidden" name="token" value="{_e(token)}">'
        + "".join(parts)
        + '<section class="card"><p>Nothing is written before you press Import. The bot '
        "first saves a safety backup of the current data.</p>"
        '<div class="actions"><button class="btn lg" type="submit">Import</button>'
        '<a class="btn g cancel" href="/data">Cancel</a></div></section></form>'
    )
    return _css_page(csrf, None, summary, form)


# --- import: result ---


def _list_card(title: str, items: list[tuple[str, str]], explain: str = "") -> str:
    if not items:
        return ""
    rows = "".join(
        f'<div class="row"><div class="who"><b>{_e(name)}</b>'
        + (f"<small>{_e(reason)}</small>" if reason else "")
        + "</div></div>"
        for name, reason in items
    )
    note = f'<p class="muted">{_e(explain)}</p>' if explain else ""
    return f'<section class="card"><h3>{_e(title)} ({len(items)})</h3>{note}{rows}</section>'


def render_result(result: ImportResult, csrf: str) -> str:
    cards = [
        _list_card("Added", [(n, "") for n in result.added]),
        _list_card("Overwritten", [(n, "") for n in result.overwritten]),
        _list_card(
            "Skipped",
            [(n, f"skipped: {reason}") for n, reason in result.skip_reasons],
        ),
        _list_card(
            "Changed since the preview",
            [(n, "changed since the preview, not applied") for n in result.changed],
            "These DJs changed in the bot (or a DJ with the same name or Discord identity was "
            "added) after the preview, so they were not touched. Upload the file again to "
            "see the current state.",
        ),
        _list_card("Failed", result.failed),
    ]
    if result.notes:
        notes = "".join(f"<li>{_e(n)}</li>" for n in result.notes)
        link = (
            "<p>When a guest was overwritten and the stored Discord user name belongs to a "
            "member of this server, the DJ was linked to that member.</p>"
            if result.linked else ""
        )
        cards.append(f'<section class="card"><h3>Notes</h3>{link}<ul>{notes}</ul></section>')
    cards.append(
        '<div class="actions"><a class="btn g" href="/djs">Go to the DJ list</a>'
        '<a class="btn" href="/data">Back to Data and backup</a></div>'
    )
    return _css_page(csrf, ActionResult(result.ok, result.message), *cards)
