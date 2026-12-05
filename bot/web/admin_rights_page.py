"""The rights of one added admin and the default rights tile of the Admins page.

Every right is one switch (field ``right``, value = the right key; checked = allowed),
grouped as in ``GROUPS``. The form carries ``rights_version()``; a form built from another
list of rights is refused. "All on" and "All off" per group are ``hidden`` buttons that the
shared field script reveals; without the script every switch still works on its own.
"""
from __future__ import annotations

from collections.abc import Mapping

from bot.services.admin_rights import GROUPS, Right, rights_version
from bot.web.pages import (
    _admin_row,
    _csrf_field,
    _e,
    _message,
    _page,
    _sub_head,
    toggle,
)
from bot.web.service import ActionResult, AdminRow

EDIT_FORM_ID = "rights-form"


def _tag(kind: str, text: str, title: str = "") -> str:
    tip = f' title="{_e(title)}"' if title else ""
    css = "tag" if kind == "custom" else "tag g"
    return f'<span class="{css}" data-tag="{kind}"{tip}>{_e(text)}</span>'


def _right_row(
    right: Right,
    field_id: str,
    on: bool,
    defaults: Mapping[str, bool],
    mark_differences: bool,
) -> str:
    stored = right.key in defaults
    tags = ""
    if mark_differences and on != defaults.get(right.key, False):
        tags += _tag("custom", "Custom", "Differs from the default rights")
    if not stored:
        tags += _tag("new", "New", "No default yet: off for admins until switched on")
    if right.sensitive:
        tags += _tag("sensitive", "Sensitive")
    hint = f"<small>{_e(right.includes)}</small>" if right.includes else ""
    switch = toggle("right", right.label, on, attrs=f'id="{field_id}"', value=right.key)
    rtags = f'<span class="rtags">{tags}</span>' if tags else ""
    return (
        f'<div class="row">{switch}'
        f'<label class="who" for="{field_id}">{_e(right.label)}{hint}</label>{rtags}</div>'
    )


def _groups(
    values: Mapping[str, bool],
    defaults: Mapping[str, bool],
    prefix: str,
    mark_differences: bool,
) -> str:
    html = ""
    number = 0
    for group, rights in GROUPS:
        rows = ""
        for right in rights:
            number += 1
            rows += _right_row(
                right, f"{prefix}-{number}", values.get(right.key, False), defaults,
                mark_differences,
            )
        buttons = "".join(
            f'<button type="button" class="btn g sm" hidden data-rights-all="{state}" '
            f'aria-label="{text} in {_e(group)}">{text}</button>'
            for state, text in (("on", "All on"), ("off", "All off"))
        )
        html += (
            f'<fieldset class="rgrp" data-rights-group><legend>{_e(group)}</legend>'
            f'<div class="rbtns">{buttons}</div>{rows}</fieldset>'
        )
    return html


def _version_field() -> str:
    return f'<input type="hidden" name="version" value="{_e(rights_version())}">'


def render_admin_rights(
    row: AdminRow,
    custom: Mapping[str, bool] | None,
    defaults: Mapping[str, bool],
    csrf: str,
    message: ActionResult | None = None,
) -> str:
    """The edit page of one added admin: their custom set, else the current defaults."""
    uid = _e(row.info.user_id)
    name = row.info.name or f"Unknown user ({row.info.user_id})"
    values = custom if custom is not None else defaults
    state = "Custom" if custom is not None else "Uses defaults"
    explain = (
        "This admin has custom rights and ignores the default rights. Switches tagged "
        "Custom differ from the defaults. Use defaults deletes the custom rights."
        if custom is not None
        else "This admin follows the default rights at the bottom of the Admins page. "
        "Saving here stores custom rights: from then on this admin ignores the defaults."
    )
    reset_disabled = "" if custom is not None else " disabled"
    body = (
        f"{_sub_head(csrf, '/admins', 'Back to the admins')}{_message(message)}"
        '<section class="card"><div class="cardhead">'
        f'<h3>Rights of {_e(name)}</h3><span class="tag g">{state}</span></div>'
        f"{_admin_row(row, 0, with_remove=False)}"
        f'<p class="muted">{explain} A switched off command is refused in Discord, also '
        "its buttons. Owners can always use every command.</p>"
        f'<form id="{EDIT_FORM_ID}" method="post" action="/admins/rights">{_csrf_field(csrf)}'
        f'<input type="hidden" name="id" value="{uid}">{_version_field()}'
        f"{_groups(values, defaults, 'r', mark_differences=True)}</form>"
        '<div class="actions"><a class="btn g cancel" href="/admins">Cancel</a>'
        f'<form method="post" action="/admins/rights/reset">{_csrf_field(csrf)}'
        f'<input type="hidden" name="id" value="{uid}">'
        f'<button class="btn g" type="submit"{reset_disabled}>Use defaults</button></form>'
        f'<button class="btn" type="submit" form="{EDIT_FORM_ID}" data-save-on-change>'
        "Save rights</button></div></section>"
    )
    return _page(body)


def render_defaults_tile(defaults: Mapping[str, bool], csrf: str) -> str:
    """The default rights tile at the bottom of the Admins page."""
    has_new = any(right.key not in defaults for _, rights in GROUPS for right in rights)
    # With new rights the unchanged form is worth saving: it stores them as off.
    save_attr = "" if has_new else " data-save-on-change"
    return (
        '<section class="card" id="defaults"><h3>Default rights</h3>'
        '<p class="muted">Admins without custom rights follow these switches; a change '
        "applies to them at once. Commands tagged New came with an update and stay off for "
        "admins until switched on. Owners can always use every command.</p>"
        f'<form method="post" action="/admins/rights/defaults">{_csrf_field(csrf)}'
        f"{_version_field()}{_groups(defaults, defaults, 'd', mark_differences=False)}"
        f'<div class="actions"><button class="btn" type="submit"{save_attr}>'
        "Save default rights</button></div></form></section>"
    )


def render_rights_unreadable() -> str:
    return (
        '<section class="card" id="defaults"><h3>Default rights</h3>'
        '<p class="msg err">The admin rights could not be read. Reload the page and try '
        "again.</p></section>"
    )
