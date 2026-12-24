"""Server rendered HTML for the admin page (space theme, inline CSS).

Every page works without JavaScript; the shared script /static/admin-forms.js only adds
live field checks, clear buttons, counters and the DJ list filter on top.
"""

from __future__ import annotations

import datetime
import json
import re
from html import escape
from typing import Any
from urllib.parse import quote

from bot.db.announcements import AnnouncementRule
from bot.db.issues import IssueRow
from bot.policy import MAX_CUTOFF_MINUTES, MAX_SLOT_LIMIT, MIN_SLOT_LIMIT, BookingRules
from bot.poster.data import dj_preview_lineup
from bot.services.announcement_settings import rule_post_time
from bot.services.announcement_template import (
    DEFAULT_TEMPLATES,
    GENERAL,
    MAX_LENGTH,
    PLACEHOLDERS,
    START,
    TemplateCheck,
)
from bot.services.schedule_rules import Rule
from bot.services.schedule_settings import (
    MAX_INTERVAL_DAYS,
    MAX_LOOKAHEAD,
    GridSettings,
    SchedulePlan,
)
from bot.timezone import get_timezone
from bot.ui import texts
from bot.web.discord_markdown import Names, render_markdown
from bot.web.schedule_page import PendingView, RuleView, ScheduleOverview, pick_key
from bot.web.service import (
    ActionResult,
    AdminRow,
    AnnouncementPageData,
    SyncStatus,
)

_CDN = "https://cdn.discordapp.com/"
_BRAND = "Rave<span>Bot</span>&nbsp;Admin&nbsp;Page"
_AVATAR_VARIANTS = ("", " b", " c")
FORMS_SCRIPT = "/static/admin-forms.js"
LOGIN_SCRIPT = "/static/login.js"
ICON_PATH = "/icon"

CSS = """
*{box-sizing:border-box}
:root{color-scheme:dark}
[hidden]{display:none!important}
html{min-height:100%;background:#05060f}
body{margin:0;min-height:100vh;color:#e8eaff;font:14px/1.45 system-ui,-apple-system,"Segoe UI",
Roboto,sans-serif;background:radial-gradient(ellipse at 20% 0%,#1b1f4b 0%,#0b0d24 55%,#05060f 100%)
fixed}
body:before{content:"";position:fixed;inset:0;pointer-events:none;background-image:
radial-gradient(1.5px 1.5px at 12% 20%,#fff8 50%,transparent 51%),
radial-gradient(1px 1px at 70% 35%,#fff9 50%,transparent 51%),
radial-gradient(1.5px 1.5px at 85% 12%,#fff7 50%,transparent 51%),
radial-gradient(1px 1px at 40% 80%,#fff6 50%,transparent 51%),
radial-gradient(1px 1px at 92% 70%,#fff8 50%,transparent 51%),
radial-gradient(1.5px 1.5px at 25% 60%,#fff6 50%,transparent 51%)}
.space{position:relative;max-width:720px;margin:0 auto;padding:22px 16px}
.top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.brand{font-size:20px;font-weight:700;letter-spacing:.5px;line-height:1.6;padding-bottom:4px;
overflow:visible;white-space:nowrap}
.brand span{color:#9d8cff}
.card{background:#ffffff0d;border:1px solid #ffffff22;border-radius:10px;padding:14px 16px;
margin:12px 0;backdrop-filter:blur(2px)}
.card h3{margin:0 0 8px;font-size:14px;color:#b9c0ff;text-transform:uppercase;letter-spacing:1px}
.row{display:flex;align-items:center;flex-wrap:wrap;gap:12px;padding:8px 0;
border-top:1px solid #ffffff14}
.row:first-of-type{border-top:none}
.av{width:38px;height:38px;border-radius:50%;flex:none;object-fit:cover;
background:linear-gradient(135deg,#7c5cff,#2ad4ff)}
.av.b{background:linear-gradient(135deg,#ff7ca8,#ffb86b)}
.av.c{background:linear-gradient(135deg,#4cd9a0,#2a8cff)}
.who{min-width:0;overflow-wrap:anywhere}
.who b{display:block}
.who small{opacity:.65}
.tag.g{border-color:#ffb86b99;color:#ffd9a8}
.tag{margin-left:auto;font-size:11px;padding:2px 8px;border-radius:999px;border:1px solid #9d8cff88;
color:#cfc6ff;white-space:nowrap}
.btn{display:inline-block;padding:6px 14px;border:0;border-radius:6px;background:#7c5cff;
color:#fff;font:inherit;font-size:12.5px;text-decoration:none;cursor:pointer}
.btn:disabled{opacity:.45;cursor:not-allowed}
.btn.red{background:#c2415a}
.btn.back{margin:4px 0 8px}
.backbar{margin-top:16px}
.btn.g{background:#ffffff1f}
.btn.lg{padding:10px 22px;font-size:14px;font-weight:600}
.btn:focus-visible,.in:focus-visible,select:focus-visible,textarea:focus-visible,
input:focus-visible{outline:2px solid #2ad4ff;outline-offset:2px}
.in:focus-visible,select:focus-visible,textarea:focus-visible{border-color:#9d8cff}
.in{display:inline-block;width:230px;max-width:100%;min-height:32px;padding:6px 10px;
border:1px solid #ffffff55;border-radius:6px;background:#0a0c22;color:#e8eaff;font:inherit;
margin:0 8px 8px 0}
select.in{padding-right:6px}
option{background:#14163a;color:#e8eaff}
input[type=checkbox]{width:18px;height:18px;margin:0;flex:none;accent-color:#7c5cff;
vertical-align:middle;cursor:pointer}
label:has(>input[type=checkbox]){cursor:pointer}
input[type=color].in{width:44px;height:32px;padding:2px;cursor:pointer}
input[type=number].in{min-width:64px}
input[type=file]{color:#e8eaff;font:inherit;max-width:100%}
input[type=file]::file-selector-button{margin-right:10px;padding:5px 12px;border:0;
border-radius:6px;background:#ffffff1f;color:#e8eaff;font:inherit;cursor:pointer}
.in::placeholder{color:#e8eaff;opacity:.6}
.srv{display:flex;align-items:center;gap:12px}
.planet{width:42px;height:42px;border-radius:50%;flex:none;object-fit:cover;
background:radial-gradient(circle at 30% 30%,#ffd89b,#c2693a 60%,#5a2a1a)}
.login{max-width:340px;margin:30px auto;text-align:center}
.login .brand,.login p,.login .in,.login .btn{display:block;text-align:center;margin-left:auto;
margin-right:auto}
.login .in{width:100%;margin:0}
.login .box{width:200px;margin:0 auto 16px}
.login label{display:block;font-size:12px;font-weight:600;color:#b9c0ff;margin-bottom:4px}
.login .btn{width:90px}
.login .planet{width:64px;height:64px;margin:0 auto 12px}
.muted{opacity:.65;font-size:12.5px}
.msg{padding:8px 12px;border-radius:8px;margin:12px 0;border:1px solid}
.msg.ok{background:#4cd9a01f;border-color:#4cd9a066}
.msg.err{background:#c2415a26;border-color:#c2415a88}
.msg.warn{background:#ffb86b1f;border-color:#ffb86b}
.actions{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end;margin-top:12px}
.actions .cancel{order:-1;margin-right:auto}
.kv{margin:4px 0;padding-left:18px;overflow-wrap:anywhere}
.chanrow{display:flex;flex-wrap:wrap;align-items:flex-end;gap:8px 16px}
.chanrow .kv{padding-left:0;margin:0 0 12px}
.cardhead{display:flex;align-items:center;justify-content:space-between;gap:8px 16px}
.cardhead h3{margin:0}
.hsw{display:inline-flex;align-items:center;gap:10px}
.conflict{border:1px solid #ffb86b;border-radius:8px;padding:10px 12px;margin:12px 0}
.conflict b{color:#ffb86b}
.conflict label{display:flex;align-items:center;gap:8px;margin-top:6px;cursor:pointer}
.fld{display:inline-flex;flex-direction:column;width:230px;max-width:100%;margin:0 8px 12px 0;
vertical-align:top}
.fld>label{font-size:12px;font-weight:600;color:#b9c0ff;margin-bottom:4px}
.fld .in{width:100%;margin:0}
.fld.wide{width:100%}
.box{position:relative;display:block}
.box.ic1 .in{padding-right:34px}.box.ic2 .in{padding-right:60px}
.ic{position:absolute;right:8px;top:50%;transform:translateY(-50%);width:20px;height:20px;
border-radius:50%;display:flex;align-items:center;justify-content:center;font:700 12px/1 inherit;
border:0;padding:0;color:inherit;background:none}
.ic[hidden]{display:none}
.box.ic2 .ic.x{right:34px}
.ic.ok{background:#4cd9a033;color:#4cd9a0}
.ic.warn{background:#ffb86b33;color:#ffb86b}
.ic.bad{background:#c2415a40;color:#ff8da1}
.ic.x{background:#ffffff1f;color:#e8eaff;cursor:pointer}
.ic.eye{color:#cfc6ff;font-size:14px;cursor:pointer;border-radius:4px}
.ic:focus-visible{outline:2px solid #2ad4ff;outline-offset:1px}
.fld .in.okb{border-color:#4cd9a088}.fld .in.badb{border-color:#c2415aaa}
.fld .in.warnb{border-color:#ffb86baa}
input[type=number].in:invalid{border-color:#c2415aaa}
.fld small.err{opacity:1;color:#ff8da1}.fld small.warn{opacity:1;color:#ffd9a8}
.fld small.okt{opacity:1;color:#7fe6bb}
.fld small.count{align-self:flex-end;margin-top:2px}
input[type=search]::-webkit-search-cancel-button{-webkit-appearance:none;appearance:none}
.thumb{display:block;width:64px;height:64px;object-fit:cover;border-radius:8px;margin-top:6px}
.idrow{display:flex;gap:8px;align-items:flex-end;flex-wrap:wrap}
.idrow .fld{margin:0}
.idrow .in,.idrow .btn{height:34px}
.idrow.end .btn{margin-left:auto}
.idhelp{display:flex;gap:8px;flex-wrap:wrap;margin:4px 0 12px}
.idhelp small{width:230px;max-width:100%;opacity:.6;font-size:11.5px;line-height:1.35}
.idhelp small.err{opacity:1;color:#ff8da1}.idhelp small.warn{opacity:1;color:#ffd9a8}
.idhelp small.okt{opacity:1;color:#7fe6bb}
.chk:empty{display:none}
.previews{display:flex;gap:12px;flex-wrap:wrap}
.previews .card{flex:1 1 280px}
.previews img{max-width:100%;border-radius:8px}
.chk .row{margin:0 0 12px;padding:10px 12px;border:1px solid #4cd9a066;background:#4cd9a01f;
border-radius:8px}
.chk .row.warn{border-color:#ffb86b;background:#ffb86b1f}
.dc{background:#313338;border-radius:8px;padding:12px 14px;color:#dbdee1;
font-family:"gg sans","Segoe UI",sans-serif}
.dc .bot{display:flex;gap:10px}
.dc .bav{width:40px;height:40px;border-radius:50%;flex:none;
background:linear-gradient(135deg,#7c5cff,#2ad4ff)}
.dc .nm{font-weight:600;color:#fff}
.dc .nm .bt{background:#5865f2;color:#fff;font-size:10px;padding:1px 4px;border-radius:3px;
margin:0 4px}
.dc .nm .when{font-size:11px;color:#949ba4;font-weight:400}
.dc .em{margin-top:6px;border-left:4px solid #9d8cff;background:#2b2d31;border-radius:4px;
padding:10px 12px;max-width:420px}
.dc .em b{color:#fff}
.dc .rows{display:flex;flex-direction:column;gap:2px;margin-top:8px;font-size:13.5px}
.dc .new{background:#9d8cff33;border-radius:3px;padding:0 4px;color:#fff}
.fld small{opacity:.6;font-size:11.5px;margin-top:4px;line-height:1.35}
.sub{margin-top:16px;padding:14px 14px 4px;border:1px solid #9d8cff44;border-radius:8px;
background:#9d8cff0f}
.sub h4{margin:0 0 4px;font-size:13px;color:#e8eaff}
.sub>p{margin:0 0 12px}
form{margin:0}
.ta{display:block;width:100%;margin:0 0 8px;font:12.5px/1.45 ui-monospace,Menlo,Consolas,monospace}
.pv{white-space:pre-wrap;overflow-wrap:anywhere;margin:0 0 12px;padding:10px 12px;border-radius:6px;
background:#00000040;font:12.5px/1.45 ui-monospace,Menlo,Consolas,monospace}
.ask{border:1px solid #ffffff33;border-radius:12px;background:#14172f;color:#e8eaff;
max-width:440px;padding:20px}
.ask::backdrop{background:#000000a6}
.ask h3{margin:0 0 8px}
.ask p{margin:0 0 16px}
.ask .actions{margin:0}
[data-autosave-status]:empty{display:none}
.dc{white-space:pre-wrap;overflow-wrap:anywhere;margin:0 0 12px;padding:12px 14px;
border-radius:8px;background:#1a1a1e;color:#dfe0e2;font:16px/1.375 "gg sans","Noto Sans",
"Helvetica Neue",Helvetica,Arial,sans-serif}
.dc strong{font-weight:700}
.dc a{color:#7bb0f5;text-decoration:none}
.dc a:hover,.dc a:focus-visible{text-decoration:underline}
.dc code,.dc .dc-c{background:#111214;border-radius:4px;padding:1px 4px;
font:.875em/1.3 ui-monospace,Menlo,Consolas,monospace}
.dc .dc-c{margin:4px 0;padding:8px;border:1px solid #ffffff1f;white-space:pre-wrap}
.dc blockquote{margin:0;padding:0 0 0 12px;border-left:4px solid #65666c}
.dc-h1,.dc-h2,.dc-h3{font-weight:700;margin:8px 0 4px;color:#fff}
.dc-h1{font-size:24px}
.dc-h2{font-size:20px}
.dc-h3{font-size:16px}
.dc-s{font-size:13px;opacity:.7}
.dc-l{display:flex;gap:8px;padding-left:8px}
.dc-l>div{min-width:0}
.dc-t{background:#ffffff14;border-radius:3px;padding:0 2px}
.dc-m{background:#5865f24d;color:#c9cdfb;border-radius:3px;padding:0 2px;font-weight:500}
.dc-e{height:1.375em;width:auto;vertical-align:bottom}
.dc-sp{background:#46474e;border-radius:4px}
.dc-sp>span{opacity:0}
.dc-sp:hover,.dc-sp:focus{background:#ffffff14}
.dc-sp:hover>span,.dc-sp:focus>span{opacity:1}
.raw{margin:0 0 12px}
.raw summary{cursor:pointer;font-size:12.5px;opacity:.8;margin-bottom:8px}
.ph{display:grid;grid-template-columns:max-content 1fr;gap:2px 12px;margin:8px 0 12px;
font-size:12.5px}
.ph dt{font-family:ui-monospace,Menlo,Consolas,monospace;color:#cfc6ff}
.ph dd{margin:0;opacity:.8}
a.msg{display:block;color:inherit;text-decoration:none}
a.msg:hover,a.msg:focus-visible{background:#c2415a40;outline:none}
.msg .go{float:right;margin-left:12px;opacity:.8}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));grid-auto-rows:1fr;
gap:12px;margin-top:12px}
@media (max-width:560px){.tiles{grid-template-columns:1fr;grid-auto-rows:auto}}
.tiles.stack{grid-template-columns:1fr;grid-auto-rows:auto}
.tile.wide{grid-column:1/-1}
.ver{font-size:12px;font-weight:400;opacity:.6;letter-spacing:0}
.tile{display:flex;flex-direction:column;background:#ffffff0d;border:1px solid #ffffff22;
border-radius:10px;padding:14px 16px;color:inherit;text-decoration:none;
transition:background .15s,border-color .15s,transform .15s}
.tile:hover,.tile:focus-visible{background:#9d8cff1f;border-color:#9d8cff99;
transform:translateY(-1px);outline:none}
.tile .t{font-size:14px;color:#b9c0ff;text-transform:uppercase;letter-spacing:1px;
font-weight:600;display:flex;justify-content:space-between}
.tile .t i{font-style:normal;opacity:.6}
.tile .s{margin-top:6px;font-size:12.5px;opacity:.75}
.tile .s+.s{margin-top:3px}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#4cd9a0;
margin-right:6px;vertical-align:middle}
.dot.off{background:#ffffff55}.dot.warn{background:#ffb86b}
.perm{display:grid;grid-template-columns:22px 1fr 22px 1fr;gap:4px 8px;margin-top:12px;
padding-top:10px;border-top:1px solid #ffffff14;font-size:13px}
.perm span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.perm .y{color:#4cd9a0;font-weight:700}.perm .n{color:#ff8da1;font-weight:700}
.perm small{opacity:.65}
@media (max-width:560px){.perm{grid-template-columns:22px 1fr}}
.rcount{display:inline-block;margin-left:8px;font-size:11px;padding:1px 8px;border-radius:999px;
background:#9d8cff33;color:#e8eaff;letter-spacing:0;text-transform:none;vertical-align:middle}
.rlist{list-style:none;margin:8px 0 0;padding:0;border:1px solid #ffffff1a;border-radius:8px;
overflow:hidden}
.rlist li{display:grid;grid-template-columns:44px 1fr auto;align-items:center;gap:12px;
padding:10px 12px;border-top:1px solid #ffffff14;background:#00000022}
.rlist li:first-child{border-top:none}
.rlist li:nth-child(even){background:#ffffff08}
.num{width:32px;height:32px;border-radius:8px;background:#7c5cff33;color:#cfc6ff;display:flex;
align-items:center;justify-content:center;font-weight:700;font-size:13px}
.rmain b{display:block;font-size:14px}.rmain small{opacity:.65;font-size:12px}
.racts{display:flex;gap:6px}
.btn.sm{padding:4px 10px;font-size:12px}
.addbox{margin-top:16px;border:1px solid #9d8cff44;border-radius:10px;background:#9d8cff0f;
overflow:hidden}
.addbox .ah{padding:12px 14px 4px}.addbox .ah h4{margin:0 0 4px;font-size:13px}
.addbox .ah p{margin:0}
.addbox .ab{padding:4px 14px 2px}
.addbox .af{display:flex;justify-content:flex-end;gap:8px;padding:12px 14px;
border-top:1px solid #9d8cff33;background:#00000026}
.empty{padding:16px;text-align:center;opacity:.7;border:1px dashed #ffffff33;border-radius:8px;
margin-top:8px}
@media (max-width:560px){.rlist li{grid-template-columns:44px 1fr}
.racts{grid-column:1/-1;justify-content:flex-end}}
.space:has(.ev-wrap){max-width:1240px}
.ev-bar{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;
margin:10px 0 14px}
.ev-past{display:inline-flex;align-items:center;gap:7px;color:inherit;text-decoration:none}
.ev-box{width:15px;height:15px;border:1px solid #9d8cff;border-radius:3px;display:inline-block}
.ev-past.on .ev-box{background:#9d8cff}
.ev-seg{display:inline-flex;border:1px solid #9d8cff66;border-radius:6px;overflow:hidden}
.ev-sort{padding:5px 12px;font-size:12px;color:#b9c0ff;text-decoration:none}
.ev-sort.on{background:#9d8cff;color:#14122a;font-weight:700}
.ev-wrap{overflow-x:auto;margin-bottom:18px}
.ev-table{border-collapse:collapse;width:100%;font-size:13px}
.ev-table th,.ev-table td{padding:7px 9px;text-align:left;border-bottom:1px solid #ffffff18;
white-space:nowrap}
.ev-table th{font-size:11px;text-transform:uppercase;letter-spacing:.8px;color:#b9c0ff;
border-bottom:1px solid #ffffff44}
.ev-table th small{display:block;font-size:13px;color:#fff;letter-spacing:0;text-transform:none}
.ev-notes{white-space:normal!important;min-width:140px;opacity:.8}
.ev-pill{display:inline-block;padding:1px 8px;border-radius:10px;font-size:11px;
background:#ffffff14}
.ev-pill.ok{background:#2c5a3e;color:#bff5d2}.ev-pill.warn{background:#5a4a1f;color:#ffe2a0}
.ev-tag{font-size:10px;padding:1px 6px;border-radius:3px;background:#9d8cff44;margin-left:6px;
text-transform:uppercase;letter-spacing:.6px}
.ev-past-row td{opacity:.55}
.ev-sep td{background:#9d8cff22;font-size:11px;text-transform:uppercase;letter-spacing:1px;
padding:4px 9px}
.ev-book{background:none;color:#9d8cff;border:1px dashed #9d8cff88;border-radius:4px;
padding:1px 8px;font:inherit;font-size:12px;cursor:pointer}
.ev-book:hover,.ev-book:focus-visible{background:#9d8cff33;border-style:solid;color:#fff}
.ev-dj{background:none;border:0;border-bottom:1px dotted #ffffff88;color:inherit;font:inherit;
padding:0;cursor:pointer}
.ev-pop{position:absolute;z-index:20;width:260px;background:#1d1a3a;border:1px solid #9d8cff;
border-radius:8px;padding:10px;box-shadow:0 8px 24px #000a}
.ev-pop input[type=search]{width:100%;box-sizing:border-box;background:#0e0c20;color:#fff;
border:1px solid #ffffff33;border-radius:4px;padding:5px 7px;margin-bottom:6px}
.ev-list{max-height:220px;overflow-y:auto;display:flex;flex-direction:column}
.ev-list button{background:none;border:0;color:inherit;text-align:left;padding:5px 7px;
border-radius:4px;font:inherit;cursor:pointer}
.ev-list button:hover,.ev-list button:focus-visible{background:#9d8cff33}
.ev-cap{font-size:12px;opacity:.75;margin:0 0 8px}
.ev-pop dl{display:grid;grid-template-columns:auto 1fr;gap:3px 10px;margin:0 0 10px;
font-size:12.5px}
.ev-pop dt{opacity:.6}.ev-pop dd{margin:0}
.ev-pop h4{margin:0 0 8px;font-size:15px}
.ev-status{border:0;font:inherit;font-size:11px;color:inherit;cursor:pointer}
.ev-status:hover,.ev-status:focus-visible{outline:1px solid #9d8cff;outline-offset:1px}
.rtags{margin-left:auto;display:flex;flex-wrap:wrap;gap:6px}.rtags .tag{margin-left:0}
.rgrp{border:0;margin:14px 0 0;padding:0;min-width:0}
.rgrp legend{padding:0;font-size:13px;font-weight:600;color:#e8eaff}
.rbtns{display:flex;gap:6px;justify-content:flex-end;margin:-20px 0 2px}
.rbtns:not(:has(button:not([hidden]))){display:none}
.rgrp .who{flex:1 1 12em}.rgrp .who small{display:block}
"""


def _e(value: object) -> str:
    return escape(str(value), quote=True)


def safe_url(url: str | None) -> str | None:
    return url if url and url.startswith(_CDN) else None


_BACK_LINK = re.compile(r'<a class="btn g back" href="([^"]*)">')


def _back_button(body: str) -> str:
    """A sub page (one with the top back link from ``_sub_head``) also gets a Back
    button at the bottom left, to the same place. The href is already escaped."""
    found = _BACK_LINK.search(body)
    if found is None:
        return ""
    return f'<div class="backbar"><a class="btn g" href="{found.group(1)}">\u2190 Back</a></div>'


TOGGLE_CSS = (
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
)


def toggle(
    name: str, label: str, checked: bool, *, attrs: str = "", value: str = "on"
) -> str:
    """An on/off switch: a native checkbox (keyboard, form value) drawn as a track."""
    extra = f" {attrs}" if attrs else ""
    return (
        f'<label class="tgl"><input type="checkbox" role="switch" name="{name}" '
        f'value="{_e(value)}" '
        f'aria-label="{_e(label)}"{" checked" if checked else ""}{extra}>'
        '<span class="tgl-track" aria-hidden="true"></span>'
        '<span class="tgl-on" aria-hidden="true">On</span>'
        '<span class="tgl-off" aria-hidden="true">Off</span></label>'
    )


def _page(body: str, script: str = FORMS_SCRIPT) -> str:
    """The page shell. ``script`` is the shared field script; the login page gets the
    public password toggle instead (the shared one sits behind the login)."""
    body += _back_button(body)
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="referrer" content="no-referrer">'
        f'<link rel="icon" href="{ICON_PATH}">'
        f"<title>RaveBot Admin Page</title><style>{CSS}{TOGGLE_CSS}</style>"
        f'<script src="{script}" defer></script></head>'
        f'<body><main class="space">{body}</main></body></html>'
    )


def _csrf_field(csrf: str) -> str:
    return f'<input type="hidden" name="csrf" value="{_e(csrf)}">'


def _message(message: ActionResult | None) -> str:
    if message is None:
        return ""
    kind = "ok" if message.ok else "err"
    html = f'<p class="msg {kind}" role="status">{_e(message.message)}</p>'
    for warning in message.warnings:
        html += f'<p class="msg warn" role="status">{_e(warning)}</p>'
    return html


def _image(url: str | None, css_class: str) -> str:
    safe = safe_url(url)
    if safe is None:
        return f'<div class="{css_class}"></div>'
    return (
        f'<img class="{css_class}" src="{_e(safe)}" alt="" width="38" height="38" '
        'referrerpolicy="no-referrer">'
    )


def _admin_row(row: AdminRow, index: int, with_remove: bool = True) -> str:
    info = row.info
    name = info.name or "Unknown user"
    detail = _e(info.user_id) + ("" if info.on_server else " &middot; not on the server")
    if row.is_owner:
        tail = '<span class="tag">Owner (environment key)</span>'
    else:
        rights = "Custom" if row.custom else "Uses defaults"
        tail = (
            '<span class="rtags"><span class="tag">Added here</span>'
            f'<span class="tag g">{rights}</span></span>'
        )
        if with_remove:
            uid = _e(info.user_id)
            tail += (
                f'<a class="btn g" href="/admins/rights?id={uid}">Edit</a>'
                f'<a class="btn red" href="/admins/remove?id={uid}">Remove</a>'
            )

    variant = _AVATAR_VARIANTS[index % len(_AVATAR_VARIANTS)]
    return (
        f'<div class="row">{_image(info.avatar_url, "av" + variant)}'
        f'<div class="who"><b>{_e(name)}</b><small>{detail}</small></div>{tail}</div>'
    )


def render_login(error: str | None = None) -> str:
    error_html = f'<p class="msg err" role="alert">{_e(error)}</p>' if error else ""
    return _page(
        '<div class="login card"><div class="planet"></div>'
        f'<div class="brand">{_BRAND}</div>'
        '<p class="muted">Enter the admin password</p>'
        f"{error_html}"
        '<form method="post" action="/login">'
        '<label for="f-password">Admin password</label>'
        '<span class="box"><input class="in" type="password" id="f-password" name="password" '
        'autocomplete="current-password" required autofocus data-reveal></span>'
        '<button class="btn" type="submit">Launch</button></form></div>',
        LOGIN_SCRIPT,
    )


def render_confirm_recreate(problem: str, csrf: str, import_pending: bool = False) -> str:
    if import_pending:
        warning = (
            '<p class="msg err"><b>The one-time import from Notion has not run yet.</b> '
            "Creating the new, empty databases marks the one-time import from Notion as "
            "done for good with zero events: the bot never imports the old databases "
            "later. It then starts with no events and no bookings, creates new events on "
            "its own and starts DJ outreach for them.</p>"
            "<p>If the integration only lost access to the old databases, share the "
            "Notion page with it again and retry the import instead.</p>"
        )
    else:
        warning = (
            "<p>If the one-time import from Notion after the update has not run yet, "
            "creating the new, empty databases marks the one-time import from Notion as "
            "done for good: the bot never imports the old databases later.</p>"
        )
    return _page(
        f"{_TOP}"
        '<section class="card"><h3>Create new Notion databases</h3>'
        f'<p class="muted">{_e(problem)}</p>'
        "<p>The bot creates a new set of Events, Slots, DJs and Bot data databases on the "
        "Notion page. Nothing is copied: bookings and DJs in the old databases stay there, "
        "and the bookings the bot remembers point to the old events.</p>"
        f"{warning}"
        '<div class="actions"><form method="post" action="/notion/recreate">'
        f'{_csrf_field(csrf)}<button class="btn red" type="submit">Create new databases'
        '</button></form><a class="btn g cancel" href="/sync">Cancel</a></div></section>'
    )


def _time(value: datetime.datetime | None) -> str:
    if value is None:
        return "never"
    return value.astimezone(datetime.UTC).strftime("%Y-%m-%d %H:%M UTC")


_ISSUE_LABELS = {
    "postgres": "Keep Postgres",
    "notion": "Keep Notion",
    "resynced": "Resync Postgres to Notion",
}


def _issue_choices(issue: IssueRow) -> tuple[str, ...]:
    return ("postgres", "notion") if issue.kind == "conflict" else ("resynced",)


def _issue_row(issue: IssueRow) -> str:
    kind = "Conflict" if issue.kind == "conflict" else "Warning"
    where = " ".join(str(x) for x in (issue.entity, issue.entity_key) if x)
    detail = f"{_e(where)} &middot; " if where else ""
    buttons = "".join(
        f'<a class="btn g" href="/sync/issues/{_e(issue.id)}?choice={choice}">'
        f"{_ISSUE_LABELS[choice]}</a>"
        for choice in _issue_choices(issue)
    )
    return (
        f'<div class="row"><div class="who"><b>{_e(issue.summary)}</b>'
        f"<small>{detail}since {_time(issue.created_at)}</small></div>"
        f'<span class="tag g">{kind}</span>{buttons}</div>'
    )


def _retry_block(problem: str) -> str:
    return (
        f'<p class="msg err">{_e(problem)}</p>'
        '<p>Booking and the Notion sync are paused until the import from Notion '
        "works. Fix the data in Notion, then retry, or rebuild from Notion.</p>"
        '<a class="btn red" href="/sync/retry-import">Retry the import from Notion</a>'
    )


def _sync_card(sync: SyncStatus | None) -> str:
    if sync is None:
        return ""
    if not sync.enabled:
        if not (sync.can_retry and sync.problem):
            return ""
        # Notion is configured but its databases could not be reached at startup.
        return (
            '<section class="card"><h3>Notion sync</h3>'
            f"{_retry_block(sync.problem)}</section>"
        )
    problem = _retry_block(sync.problem) if sync.problem else ""
    box = sync.outbox
    waiting = f"{box.count} waiting"
    if box.oldest is not None:
        waiting += f", oldest since {_time(box.oldest)}"
    errors = ""
    if sync.last_error:
        errors += f'<p class="msg err">Last sync error: {_e(sync.last_error)}</p>'
    if box.last_error:
        errors += f'<p class="msg err">Last Notion write error: {_e(box.last_error)}</p>'
    conflicts = [i for i in sync.issues if i.kind == "conflict"]
    warnings = [i for i in sync.issues if i.kind != "conflict"]
    issue_html = "".join(_issue_row(i) for i in conflicts + warnings)
    if not issue_html:
        issue_html = '<p class="muted">No open conflicts or warnings.</p>'
    return (
        '<section class="card"><h3>Notion sync</h3>'
        f"{problem}"
        f"<p>Last sync: {_time(sync.last_run)}<br>Changes for Notion: {_e(waiting)}</p>"
        f"{errors}"
        f"<p><b>Conflicts ({len(conflicts)}) and warnings ({len(warnings)})</b></p>"
        f"{issue_html}"
        '<div class="actions"><a class="btn g" href="/sync/resync">Resync all to Notion</a>'
        '<a class="btn red" href="/sync/rebuild">Rebuild from Notion</a></div></section>'
    )


def _confirm(
    title: str, body: str, action: str, button: str, csrf: str, extra: str = "",
    cancel: str = "/sync",
) -> str:
    return _page(
        f"{_TOP}"
        f'<section class="card"><h3>{_e(title)}</h3>{body}'
        f'<div class="actions"><form method="post" action="{_e(action)}">'
        f'{_csrf_field(csrf)}{extra}<button class="btn red" type="submit">{_e(button)}'
        f'</button></form><a class="btn g cancel" href="{_e(cancel)}">Cancel</a></div></section>'
    )


def render_backup_import(csrf: str) -> str:
    return _page(
        f"{_TOP}"
        '<section class="card"><h3>Restore a backup</h3>'
        "<p>The backup replaces the whole database in one step: events, slots, DJs, "
        "settings and the admins added here. Changes made since the backup are lost.</p>"
        '<p class="muted">The bot first saves a safety backup of the current data. Bookings '
        "and edits are refused while the restore runs. A file from a newer bot version is "
        "refused. With Notion set up, everything is written to Notion again afterwards.</p>"
        '<form method="post" action="/backup/import" enctype="multipart/form-data">'
        f"{_csrf_field(csrf)}"
        + _labeled(
            "Backup file",
            "f-backup",
            '<input class="in" type="file" id="f-backup" name="backup" '
            'accept=".gz,application/gzip" aria-describedby="f-backup-h" data-file="gz" '
            "required>",
            "A .gz file from Download a backup.",
            wide=True,
        )
        + '<div class="actions"><button class="btn red" type="submit">Replace the database'
        '</button><a class="btn g cancel" href="/data">Cancel</a></div></form></section>'
    )


def render_confirm_rebuild(csrf: str) -> str:
    body = (
        "<p>The bot saves a safety backup, then replaces events, slots, DJs with logos, "
        "settings and the bot data with what Notion holds.</p>"
        '<p class="muted">Bookings and edits are refused while it runs. Changes still '
        "waiting for Notion and open conflicts are dropped. Admins added here are not in "
        "Notion: the owners from ADMIN_USER_IDS keep working, the others come back only "
        "from a backup file.</p>"
    )
    return _confirm("Rebuild from Notion", body, "/sync/rebuild", "Rebuild from Notion", csrf)


def render_confirm_resync(csrf: str) -> str:
    body = (
        "<p>Every event, DJ and slot is written to Notion again.</p>"
        '<p class="muted">Hand edits in Notion that the bot has not taken over are '
        "overwritten with the bot's data.</p>"
    )
    return _confirm("Resync all to Notion", body, "/sync/resync", "Resync all", csrf)


def render_confirm_retry_import(problem: str, csrf: str) -> str:
    body = (
        f'<p class="msg err">{_e(problem)}</p>'
        "<p>The bot saves a safety backup and runs the import from Notion again. When it "
        "works, booking and the Notion sync start again.</p>"
        '<p class="muted">Fix the problems above in Notion first, or the import fails '
        "again.</p>"
    )
    return _confirm(
        "Retry the import from Notion", body, "/sync/retry-import", "Retry the import", csrf
    )


_CHOICE_TEXT = {
    "postgres": "The bot's version is kept and written to Notion. The Notion edit is "
    "overwritten.",
    "notion": "Notion's version is applied to the bot after the same checks as a command. "
    "If the checks fail, the conflict stays open.",
    "resynced": "The bot's version is written to Notion again. The Notion edit is "
    "overwritten.",
}


def _payload(title: str, payload: dict | None) -> str:
    if not payload:
        return ""
    items = "".join(
        f"<li>{_e(key)}: {_e(json.dumps(value, ensure_ascii=False, default=str))}</li>"
        for key, value in sorted(payload.items(), key=lambda kv: str(kv[0]))
    )
    return f"<p><b>{_e(title)}</b></p><ul class=\"kv\">{items}</ul>"


def render_confirm_issue(issue: IssueRow, choice: str, csrf: str) -> str:
    where = " ".join(str(x) for x in (issue.entity, issue.entity_key) if x)
    body = (
        f"<p><b>{_e(issue.summary)}</b></p>"
        f'<p class="muted">{_e(where)} &middot; since {_time(issue.created_at)}</p>'
        f'{_payload("In the bot", issue.pg_payload)}'
        f'{_payload("In Notion", issue.notion_payload)}'
        f"<p>{_e(_CHOICE_TEXT[choice])}</p>"
    )
    extra = f'<input type="hidden" name="choice" value="{_e(choice)}">'
    label = _ISSUE_LABELS[choice]
    return _confirm(label, body, f"/sync/issues/{issue.id}", label, csrf, extra)


def issue_choice_ok(issue: IssueRow, choice: str) -> bool:
    return choice in _issue_choices(issue)


def render_confirm_remove(row: AdminRow, csrf: str) -> str:
    label = row.info.name or f"Unknown user ({row.info.user_id})"
    return _page(
        f'<div class="top"><div class="brand">{_BRAND}</div></div>'
        '<section class="card"><h3>Remove an admin</h3>'
        f"{_admin_row(row, 0, with_remove=False)}"
        f"<p>Remove {_e(label)}?</p>"
        '<p class="muted">The person loses the admin commands right away.</p>'
        '<div class="actions"><form method="post" action="/admins/remove">'
        f'{_csrf_field(csrf)}<input type="hidden" name="id" value="{_e(row.info.user_id)}">'
        '<button class="btn red" type="submit">Remove</button></form>'
        '<a class="btn g cancel" href="/admins">Cancel</a></div></section>'
    )


_TOP = f'<div class="top"><div class="brand">{_BRAND}</div></div>'


def _dj_row(row: dict, actions: bool = True, hidden: bool = False) -> str:
    guest = row["discord_user_id"] < 0
    tag = '<span class="tag g">Guest</span>' if guest else '<span class="tag">Discord</span>'
    link = row["stream_url_primary"] or ""
    dj_id = _e(row["discord_user_id"])
    buttons = (
        f'<a class="btn g" href="/djs/edit?id={dj_id}">Edit</a>'
        f'<a class="btn red" href="/djs/delete?id={dj_id}">Delete</a>'
        if actions
        else ""
    )
    name = _e(str(row["dj_name"] or "").lower())
    return (
        f'<div class="row" data-name="{name}"{" hidden" if hidden else ""}>'
        f'<div class="who"><b>{_e(row["dj_name"])}</b>'
        f"<small>{_e(link)}</small></div>{tag}{buttons}</div>"
    )


def labeled_input(
    name: str,
    label: str,
    value: str,
    *,
    helper: str = "",
    required: bool = False,
    maxlength: int | None = None,
    kind: str = "text",
    check: str | None = None,
    clear: bool = False,
    field_id: str | None = None,
    extra: str = "",
    wide: bool = False,
) -> str:
    """A text input with its label above and a helper line below.

    ``check`` is the rule name the shared page script validates (required, maxlen,
    digits:17-20, digits, int:LOW-HIGH, hhmm, link); ``clear`` asks it for an x button.
    ``extra`` holds further fixed attributes (never user input). The helper sits outside
    the label (linked with aria-describedby), so it is not part of the field's name.
    """
    fid, control = _input_control(
        name, value, required=required, maxlength=maxlength, kind=kind, check=check,
        clear=clear, field_id=field_id, extra=extra,
    )
    return _labeled(label, fid, control, helper, wide)


def labeled_input_parts(
    name: str, label: str, value: str, *, helper: str = "", **options: Any
) -> tuple[str, str]:
    """labeled_input split in two for ``id_row``: (label + input, helper line)."""
    fid, control = _input_control(name, value, **options)
    field = f'<div class="fld"><label for="{_e(fid)}">{_e(label)}</label>{control}</div>'
    return field, f'<small data-helper id="{_e(fid)}-h">{_e(helper)}</small>'


def id_row(fields: list[tuple[str, str]], button: str, *, end: bool = False) -> str:
    """Inputs (from labeled_input_parts) and a button level in one row; the helper
    lines follow in a row of their own below, each under its input, so a long helper
    never pushes an input or the button out of line. ``end`` puts the button at the
    right edge of the row."""
    inputs = "".join(field for field, _ in fields)
    helpers = "".join(helper for _, helper in fields)
    cls = "idrow end" if end else "idrow"
    return f'<div class="{cls}">{inputs}{button}</div><div class="idhelp">{helpers}</div>'


def _input_control(
    name: str,
    value: str,
    *,
    required: bool = False,
    maxlength: int | None = None,
    kind: str = "text",
    check: str | None = None,
    clear: bool = False,
    field_id: str | None = None,
    extra: str = "",
) -> tuple[str, str]:
    """The input of labeled_input in its box: (field id, HTML)."""
    fid = field_id or f"f-{name}"
    attrs = (
        f'class="in" type="{_e(kind)}" id="{_e(fid)}" name="{_e(name)}" value="{_e(value)}" '
        f'autocomplete="off" aria-describedby="{_e(fid)}-h"'
    )
    if required:
        attrs += " required"
    if maxlength is not None:
        attrs += f' maxlength="{int(maxlength)}"'
    if check:
        attrs += f' data-check="{_e(check)}"'
    if clear:
        attrs += " data-clear"
    return fid, f'<span class="box"><input {attrs}{extra}></span>'


def labeled_textarea(
    name: str,
    label: str,
    value: str,
    *,
    maxlength: int,
    helper: str = "",
    rows: int = 4,
    field_id: str | None = None,
    css: str = "in",
    extra: str = "",
) -> str:
    """A text area with label, helper and a live "n / max" counter (data-count)."""
    fid = field_id or f"f-{name}"
    control = (
        f'<textarea class="{css}" id="{_e(fid)}" name="{_e(name)}" rows="{int(rows)}" '
        f'maxlength="{int(maxlength)}" aria-describedby="{_e(fid)}-h" data-count{extra}>'
        f"\n{_e(value)}</textarea>"
    )
    return _labeled(label, fid, control, helper, wide=True)


def _labeled(label: str, field_id: str, control: str, hint: str = "", wide: bool = False) -> str:
    """A form control (carrying ``id=field_id``) with a visible label above it and a hint
    below; the hint is the control's description (``<field_id>-h``)."""
    css = "fld wide" if wide else "fld"
    return (
        f'<div class="{css}"><label for="{_e(field_id)}">{_e(label)}</label>{control}'
        f'<small data-helper id="{_e(field_id)}-h">{_e(hint)}</small></div>'
    )


def _dj_fields(values: dict[str, str]) -> str:
    def val(name: str) -> str:
        return values.get(name, "")

    return (
        labeled_input(
            "name", "DJ name", val("name"), helper="Required \u00b7 max. 80 characters",
            required=True, maxlength=80, check="required", clear=True,
        )
        + labeled_input(
            "link", "Stream link", val("link"), helper="Required \u00b7 max. 500 characters",
            required=True, maxlength=500, check="link", clear=True,
        )
        + labeled_input(
            "alt_link", "Backup stream link", val("alt_link"),
            helper="Optional \u00b7 max. 500 characters", maxlength=500, check="link",
            clear=True,
        )
        + labeled_input(
            "vrchat", "VRChat name", val("vrchat"),
            helper="Optional \u00b7 max. 80 characters", maxlength=80, check="maxlen",
            clear=True,
        )
    )


def _logo_field() -> str:
    return _labeled(
        "Logo",
        "f-logo",
        '<input class="in" type="file" id="f-logo" name="logo" accept="image/png,image/jpeg" '
        'aria-describedby="f-logo-h" data-file="image">',
        "Optional \u00b7 PNG or JPEG, max. 5 MB",
        wide=True,
    )


def _sub_head(
    csrf: str, href: str = "/", text: str = "Back to the overview"
) -> str:
    """The top of every sub page: brand and Log out, then the back link."""
    return (
        f'<div class="top"><div class="brand">{_BRAND}</div>'
        f'<form method="post" action="/logout">{_csrf_field(csrf)}'
        '<button class="btn g" type="submit">Log out</button></form></div>'
        f'<a class="btn g back" href="{_e(href)}">\u2190 {_e(text)}</a>'
    )


def render_djs(
    rows: list[dict],
    csrf: str,
    message: ActionResult | None = None,
    query: str = "",
) -> str:
    needle = query.strip().lower()
    matches = [needle in str(r["dj_name"] or "").lower() for r in rows]
    shown = sum(matches)
    # Every row is sent; rows not matching ?q= are hidden, so the live filter can show
    # them again while typing and the page still filters without JavaScript.
    items = "".join(_dj_row(r, hidden=not m) for r, m in zip(rows, matches, strict=True))
    if not rows:
        items = '<p class="muted">No DJs yet.</p>'
    else:
        items += (
            '<p class="muted" data-filter-empty'
            f'{"" if shown == 0 else " hidden"}>No DJ matches the search.</p>'
        )
    search = (
        '<form method="get" action="/djs" role="search">'
        + _labeled(
            "Search",
            "f-q",
            '<span class="box"><input class="in" type="search" id="f-q" name="q" '
            f'maxlength="80" value="{_e(query)}" placeholder="Search by DJ name" '
            'autocomplete="off" aria-describedby="f-q-h" data-filter="dj-list" data-clear>'
            "</span>",
            wide=True,
        ).replace(
            '<small data-helper id="f-q-h"></small>',
            f'<small id="f-q-h" data-filter-count>{shown} of {len(rows)} DJs match</small>',
        )
        + '<noscript><button class="btn g" type="submit">Search</button></noscript></form>'
    )
    return _page(
        f"{_sub_head(csrf)}"
        f"{_message(message)}"
        '<a class="tile" href="/djs/add"><div class="t">+ Add a DJ <i>\u2192</i></div>'
        '<div class="s">Name, stream links, logo, Discord user ID</div></a>'
        f'<section class="card"><h3>DJ list ({len(rows)})</h3>{search}'
        f'<div data-list="dj-list">{items}</div></section>'
    )


def _sample_attrs() -> str:
    """The sample lineup (one source with the poster preview) as data attributes."""
    return "".join(f' data-{key}="{_e(value)}"' for key, value in dj_preview_lineup().items())


def render_dj_form(
    csrf: str,
    *,
    row: dict | None = None,
    message: ActionResult | None = None,
    values: dict[str, str] | None = None,
    checks: dict[str, str] | None = None,
) -> str:
    """The one DJ form: ``row=None`` adds a DJ, a DJ row edits that DJ (same previews)."""
    if values is not None:
        shown = values
    elif row is not None:
        shown = {
            "name": row["dj_name"] or "",
            "link": row["stream_url_primary"] or "",
            "alt_link": row["stream_url_backup"] or "",
            "vrchat": row["vrchat_name"] or "",
            "discord_name": row.get("discord_name") or "",
        }
    else:
        shown = {}
    notes = "".join(
        f'<p class="msg warn" role="status">{_e(text)}</p>' for text in (checks or {}).values()
    )
    check_button = '<button class="btn g" type="button" data-dj-check>Check</button>'
    name_field = labeled_input_parts(
        "discord_name", "Discord user name", shown.get("discord_name", ""),
        helper="Optional \u00b7 the unique @name, not the server nickname",
        maxlength=33, clear=True, extra=' spellcheck="false" autocapitalize="off"',
    )
    if row is not None:
        dj_id = int(row["discord_user_id"])
        id_field = labeled_input_parts(
            "discord_id", "Discord user ID", str(dj_id) if dj_id > 0 else "",
            helper="Cannot be changed." + ("" if dj_id > 0 else " Guest: no Discord user ID."),
            maxlength=25,
            extra=' readonly data-dj-id inputmode="numeric"',
        )
        # Only a guest has a Discord user name (until the member joins the server).
        discord = (
            id_row([id_field, name_field], check_button) if dj_id < 0 else id_row([id_field], "")
        )
        hidden = f'<input type="hidden" name="id" value="{_e(dj_id)}">'
        intro = ""
        logo_note = (
            '<p class="muted">A logo is saved. Choose a file to replace it.</p>'
            if row["has_logo"] else ""
        )
        title, action, submit = "Edit a DJ", "/djs/edit", "Save"
    else:
        id_field = labeled_input_parts(
            "discord_id", "Discord user ID", shown.get("discord_id", ""),
            helper="Empty = guest. In Discord: right-click the user \u2192 Copy User ID "
            "(developer mode).",
            maxlength=25, kind="text", check="digits:17-20", clear=True,
            extra=' inputmode="numeric"',
        )
        discord = id_row([id_field, name_field], check_button)
        hidden = logo_note = ""
        intro = (
            '<p class="muted">DJs with a Discord user ID get booking messages from the bot. '
            "Enter the ID or the Discord user name, not both. A DJ without either is a "
            "guest: the bot books them but never sends them messages. A guest with a name "
            "is linked automatically when that member joins the server.</p>"
        )
        title, action, submit = "Add a DJ", "/djs/add", "Add DJ"
    return _page(
        f'{_sub_head(csrf, "/djs", "Back to the DJ list")}'
        f"{_message(message)}{notes}"
        f'<section class="card"><h3>{title}</h3>{intro}'
        f'<form method="post" action="{action}" enctype="multipart/form-data">'
        f"{_csrf_field(csrf)}{hidden}{_dj_fields(shown)}"
        f"{discord}"
        '<div class="chk" data-dj-result role="status" aria-live="polite"></div>'
        f"{_logo_field()}{logo_note}"
        f'<div class="actions"><button class="btn" type="submit">{submit}</button>'
        '<a class="btn g cancel" href="/djs">Cancel</a></div></form></section>'
        '<div class="previews">'
        '<section class="card"><h3>Poster lineup preview</h3>'
        '<img data-dj-poster alt="Poster lineup preview" hidden>'
        '<p class="muted">Drawn by the poster renderer with the current template.</p></section>'
        '<section class="card"><h3>Discord lineup preview</h3>'
        f'<div data-dj-discord{_sample_attrs()}></div>'
        '<p class="muted">A mock of the public lineup message, not sent anywhere.</p></section>'
        '</div><script src="/static/dj-form.js" defer></script>'
    )


def render_confirm_delete_dj(row: dict, bookings: list[tuple[str, str]], csrf: str) -> str:
    if bookings:
        items = "".join(f"<li>{_e(event)}, {_e(slot)}</li>" for event, slot in bookings)
        extra = f"<p>These upcoming bookings are cancelled:</p><ul>{items}</ul>"
    else:
        extra = '<p class="muted">The DJ has no upcoming bookings.</p>'
    return _page(
        f"{_TOP}"
        '<section class="card"><h3>Delete a DJ</h3>'
        f"{_dj_row(row, actions=False)}"
        f"<p>Delete {_e(row['dj_name'])}?</p>{extra}"
        '<div class="actions"><form method="post" action="/djs/delete">'
        f'{_csrf_field(csrf)}<input type="hidden" name="id" value="{_e(row["discord_user_id"])}">'
        '<button class="btn red" type="submit">Delete</button></form>'
        '<a class="btn g cancel" href="/djs">Cancel</a></div></section>'
    )


_FIELD_CHOICES = (("genre", "Genre"), ("location", "Location"))
_NOTE_EXCERPT = 60


def _text_field(name: str, label: str, value: str, maxlen: int, hint: str) -> str:
    """An optional text value (genre, location) with its length check and an x button."""
    helper = f"{hint or 'Optional'} \u00b7 max. {maxlen} characters"
    return labeled_input(
        name, label, value, helper=helper, maxlength=maxlen, check="maxlen", clear=True
    )


def _defaults_row(name: str, genre: str, location: str) -> str:
    """The default name, below it genre and location side by side with Save at the right."""
    name_field = labeled_input(
        "name", "Event name", name, helper="Empty: Rave Night \u00b7 max. 60 characters",
        maxlength=60, check="maxlen", clear=True,
    )
    parts = [
        labeled_input_parts(
            "genre", "Default genre", genre, helper="Optional \u00b7 max. 40 characters",
            maxlength=40, check="maxlen", clear=True,
        ),
        labeled_input_parts(
            "location", "Default location", location,
            helper="Optional \u00b7 max. 80 characters",
            maxlength=80, check="maxlen", clear=True,
        ),
    ]
    return name_field + id_row(parts, '<button class="btn" type="submit">Save</button>', end=True)


def _rule_inputs(
    values: dict[str, str],
    anchor_options: list[tuple[str, str]],
    field_select: str = "",
) -> str:
    """Value, interval and first event of a rule, each with a label and a hint."""
    return (
        field_select
        + _text_field(
            "value", "Value", values.get("value", ""), 80,
            "The genre or location the matching events get, e.g. Techno or Warehouse 9",
        )
        + labeled_input(
            "every", "Every how many events", values.get("every", "1"),
            helper="1 = every event, 2 = every second event, 3 = every third (1 to 52).",
            required=True, kind="number", check="int:1-52", extra=' min="1" max="52"',
        )
        + _labeled(
            "Starting with",
            "f-start",
            _anchor_select(anchor_options, values.get("start")),
            "The first scheduled event the rule applies to.",
        )
    )


def _anchor_select(options: list[tuple[str, str]], selected: str | None = None) -> str:
    items = "".join(
        f'<option value="{_e(iso)}"{" selected" if iso == selected else ""}>{_e(label)}</option>'
        for label, iso in options
    )
    return (
        f'<select class="in" id="f-start" name="start" aria-describedby="f-start-h">{items}'
        "</select>"
    )


def _count_label(count: int) -> str:
    return f"{count} rule{'' if count == 1 else 's'}"


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _every_text(every: int) -> str:
    return "every event" if every == 1 else f"every {_ordinal(every)} event"


def _rule_item(number: int, main: str, second: str, edit: str, remove: str) -> str:
    return (
        f'<li><span class="num">{number}</span>'
        f'<span class="rmain"><b>{_e(main)}</b><small>{_e(second)}</small></span>'
        f'<span class="racts"><a class="btn g sm" href="{_e(edit)}">Edit</a>'
        f'<a class="btn red sm" href="{_e(remove)}">Remove</a></span></li>'
    )


def _rules_card(
    title: str,
    items: list[str],
    empty: str,
    add_help: str,
    action: str,
    csrf: str,
    fields: str,
) -> str:
    """A rules card: heading with the count, one framed numbered list (or the empty
    state) and the add form in its own box with a footer bar."""
    listing = (
        f'<ol class="rlist">{"".join(items)}</ol>' if items else f'<div class="empty">{empty}</div>'
    )
    return (
        f'<section class="card"><h3>{title} <span class="rcount">{_count_label(len(items))}'
        f"</span></h3>{listing}"
        '<div class="addbox"><div class="ah"><h4>Add a rule</h4>'
        f'<p class="muted">{add_help}</p></div>'
        f'<form method="post" action="{action}">{_csrf_field(csrf)}'
        f'<div class="ab">{fields}</div>'
        '<div class="af"><button class="btn" type="submit">Add rule</button></div>'
        "</form></div></section>"
    )


def _rule_row(view: RuleView, number: int) -> str:
    rule = view.rule
    return _rule_item(
        number,
        f"{texts.field_name(rule.field)} \u2192 {rule.value}",
        f"{_every_text(rule.every)} \u00b7 starting with {view.label}",
        f"/schedule/rules/{rule.id}/edit",
        f"/schedule/rules/{rule.id}/remove",
    )


def _event_row(item) -> str:
    event = item.event
    if event is None:
        return (
            f'<div class="row"><div class="who"><b>{_e(item.label)}</b>'
            '<small>Not created yet</small></div></div>'
        )
    parts = ['<span class="tag">own name</span>'] if event.name_by_hand else []
    for field in ("genre", "location"):
        value = getattr(event, field)
        if value:
            by_hand = getattr(event, f"{field}_by_hand")
            hand = ' <span class="tag">set by hand</span>' if by_hand else ""
            parts.append(f"{_e(texts.field_name(field))}: {_e(value)}{hand}")
    if event.notes:
        note = event.notes.replace("\n", " ")
        if len(note) > _NOTE_EXCERPT:
            note = note[: _NOTE_EXCERPT - 1] + "\u2026"
        parts.append(f"Note: {_e(note)}")
    detail = " &middot; ".join(parts) or "nothing set"
    return (
        f'<div class="row"><div class="who"><b>{_e(item.label)}</b><small>{detail}</small></div>'
        f'<a class="btn g" href="/schedule/events/{_e(quote(event.page_id, safe=""))}">Edit</a>'
        "</div>"
    )


def _first_date_field(overview: ScheduleOverview, typed: str) -> str:
    """The first date input, or the next scheduled event once one is upcoming: new events
    are then counted from the latest scheduled event and a first date has no effect."""
    upcoming = next((d for d in overview.dates if d.event is not None), None)
    if upcoming is None:
        return labeled_input(
            "first_date", "First date", typed, kind="date", clear=True,
            helper="The date of the first scheduled event. Empty: as soon as the interval "
            "allows.",
        )
    days = overview.interval_days
    every = "every day" if days == 1 else f"every {days} days"
    follow = (
        f"New events follow {every} after the latest one."
        if overview.enabled else "Scheduled events are off: no new ones are added."
    )
    # The stored value goes along unchanged, so saving the tile never changes it
    return (
        f'<input type="hidden" name="first_date" value="{_e(overview.first_date or "")}">'
        f'<p>Next scheduled event: <b>{upcoming.date:%a %d.%m.%Y}</b>. {follow}</p>'
        '<p class="muted">A first date can be set here when no scheduled event is upcoming.</p>'
    )


def _schedule_tile(
    overview: ScheduleOverview, csrf: str, settings: dict[str, str] | None
) -> str:
    """The Schedule tile: the switch in the header row, the three grid values and Save.
    ``settings`` are the typed values after a refused save (the switch is on when its
    key is present)."""
    if settings is None:
        on = overview.enabled
        interval, lookahead = str(overview.interval_days), str(overview.lookahead)
        first = overview.first_date or ""
    else:
        on = "enabled" in settings
        interval, lookahead = settings.get("interval", ""), settings.get("lookahead", "")
        first = settings.get("first_date", "")

    def number(name: str, label: str, value: str, high: int) -> str:
        return labeled_input(
            name, label, value, helper=f"A whole number from 1 to {high}.",
            kind="number", check=f"int:1-{high}",
            extra=f' min="1" max="{high}" step="1" inputmode="numeric"',
        )

    return (
        '<section class="card">'
        f'<form method="post" action="/schedule/settings">{_csrf_field(csrf)}'
        '<div class="cardhead"><h3>Schedule</h3><span class="hsw">'
        '<span class="muted" aria-hidden="true">Scheduled events</span>'
        + toggle("enabled", "Scheduled events", on)
        + "</span></div>"
        + number("interval", "One event every (days)", interval, MAX_INTERVAL_DAYS)
        + _first_date_field(overview, first)
        + id_row(
            [labeled_input_parts(
                "lookahead", "Future events kept ready", lookahead,
                helper=f"A whole number from 1 to {MAX_LOOKAHEAD}.", kind="number",
                check=f"int:1-{MAX_LOOKAHEAD}",
                extra=f' min="1" max="{MAX_LOOKAHEAD}" step="1" inputmode="numeric"',
            )],
            '<button class="btn" type="submit">Save</button>',
            end=True,
        )
        + "</form>"
        '<p class="muted">Turning the schedule on or off or changing the number of future '
        "events saves right away. A new interval or first date moves the rules; you see "
        "the effects and confirm them first.</p></section>"
    )


# Shown by admin-forms.js before the switch is turned on; turning it off never asks.
CLEAN_CONFIRM_TITLE = "Delete old lineup updates?"
CLEAN_CONFIRM_TEXT = (
    "The bot will delete all its older lineup updates in the DJ channel now and after every "
    "new one. Only the newest stays. Deleted messages cannot be restored."
)


def _lineup_tile(overview: ScheduleOverview, csrf: str) -> str:
    return (
        '<section class="card">'
        f'<form method="post" action="/schedule/lineup" data-autosave>{_csrf_field(csrf)}'
        + _switch_head(
            "Lineup updates", "clean_old", "Clean old messages in the DJ channel",
            overview.clean_old,
            f'autocomplete="off" data-confirm-title="{_e(CLEAN_CONFIRM_TITLE)}" '
            f'data-confirm-text="{_e(CLEAN_CONFIRM_TEXT)}" data-confirm-ok="Delete and turn on"',
        )
        + '<p class="muted">On: only the newest lineup update stays. The bot deletes all its '
        "older ones, also when people wrote in between; other messages are never deleted. Off: "
        "old lineup updates stay, and the latest one of each upcoming event is kept current. "
        "To find old posts it has no record of, the bot needs Read Message History in the DJ "
        "channel.</p>"
        '<p role="status" data-autosave-status></p>'
        '<noscript><div class="actions"><button class="btn" type="submit">Save</button></div>'
        "</noscript>"
        "</form></section>"
    )


def render_schedule(
    overview: ScheduleOverview,
    anchor_options: list[tuple[str, str]],
    csrf: str,
    message: ActionResult | None = None,
    values: dict[str, str] | None = None,
    settings: dict[str, str] | None = None,
) -> str:
    values = values or {}
    shown_defaults = {
        f: values.get(f, overview.defaults.get(f, "")) for f in ("name", "genre", "location")
    }
    banner = ""
    if overview.pending:
        banner = (
            f'<p class="msg err" role="status">{overview.pending} upcoming '
            f'event{"s" if overview.pending != 1 else ""} differ from the rules. '
            '<a href="/schedule/apply">Review the changes</a></p>'
        )
    summary = _schedule_tile(overview, csrf, settings)
    defaults = (
        '<section class="card"><h3>Defaults</h3>'
        f'<form method="post" action="/schedule/defaults">{_csrf_field(csrf)}'
        + _defaults_row(
            shown_defaults["name"], shown_defaults["genre"], shown_defaults["location"]
        )
        + "</form>"
        '<p class="muted">Used by scheduled events when no rule sets the value. '
        "An empty genre or location means none. Events without their own name carry the event "
        "name; give a single event its own name with Edit below.</p></section>"
    )
    items = [_rule_row(v, i) for i, v in enumerate(overview.rules, 1)]
    field_options = "".join(
        f'<option value="{k}"{" selected" if values.get("field") == k else ""}>{_e(v)}</option>'
        for k, v in _FIELD_CHOICES
    )
    field_select = _labeled(
        "Sets",
        "f-field",
        '<select class="in" id="f-field" name="field" aria-describedby="f-field-h">'
        f"{field_options}</select>",
        "Whether the rule sets the genre or the location.",
    )
    rules = _rules_card(
        "Rules",
        items,
        "No rules yet. Events keep the defaults. Add one below.",
        "A rule sets the genre or location of every n-th scheduled event, "
        "counted from the event you pick. A value set by hand always wins.",
        "/schedule/rules/add",
        csrf,
        _rule_inputs(values, anchor_options, field_select),
    )
    events = "".join(_event_row(d) for d in overview.dates) or '<p class="muted">None.</p>'
    return _page(
        f"{_sub_head(csrf)}"
        f"{_message(message)}{banner}{summary}{_lineup_tile(overview, csrf)}{defaults}{rules}"
        f'<section class="card"><h3>Next events</h3>{events}</section>'
    )


def _switch_row(name: str, label: str, checked: bool) -> str:
    fid = f"sw-{_e(name)}"
    switch = toggle(name, label, checked, attrs=f'id="{fid}"')
    return (
        f'<div class="row">{switch}'
        f'<label class="who" for="{fid}">{_e(label)}</label></div>'
    )


def _switch_head(title: str, name: str, label: str, checked: bool, attrs: str = "") -> str:
    """Tile heading with its on/off switch at the top right, the switch's meaning below."""
    fid = f"sw-{_e(name)}"
    switch = toggle(name, label, checked, attrs=f'id="{fid}" {attrs}'.rstrip())
    return (
        f'<div class="cardhead"><h3>{_e(title)}</h3><span class="hsw">{switch}</span></div>'
        f'<p class="muted"><label class="who" for="{fid}">{_e(label)}</label></p>'
    )


def _checkbox(name: str, label: str, checked: bool) -> str:
    return (
        f'<label class="row"><input type="checkbox" name="{name}" value="on" '
        f'aria-label="{_e(label)}"{" checked" if checked else ""}> '
        f'<span class="who">{_e(label)}</span></label>'
    )


def _number_input(name: str, label: str, value: str, low: int, high: int, hint: str) -> str:
    return labeled_input(
        name, label, value, helper=f"A whole number from {low} to {high}. {hint}",
        maxlength=len(str(high)) + 2, check=f"int:{low}-{high}", extra=' inputmode="numeric"',
        wide=True,
    )


def render_booking_rules(
    rules: BookingRules,
    csrf: str,
    message: ActionResult | None = None,
    values: dict[str, str] | None = None,
) -> str:
    """The Booking rules form. ``values`` are the typed form values after a refused save
    (a checkbox is on when its key is present); nothing typed is echoed unescaped."""
    if values is None:
        on_limit, on_cutoff = rules.slot_limit_enabled, rules.cancel_cutoff_enabled
        limit, cutoff = str(rules.slot_limit_max), str(rules.cancel_cutoff_minutes)
    else:
        on_limit, on_cutoff = "slot_limit_enabled" in values, "cancel_cutoff_enabled" in values
        limit, cutoff = values.get("slot_limit_max", ""), values.get("cancel_cutoff_minutes", "")
    slot_card = (
        '<section class="card">'
        + _switch_head(
            "Slot limit", "slot_limit_enabled",
            "Limit how many slots one DJ can book in the same event", on_limit,
        )
        + _number_input(
            "slot_limit_max", "At most N slots per DJ and event", limit,
            MIN_SLOT_LIMIT, MAX_SLOT_LIMIT,
            "Existing bookings are kept. Only new bookings are refused. "
            "Applies to DJ buttons and invites. Admins can always book a DJ by hand.",
        )
        + "</section>"
    )
    cutoff_card = (
        '<section class="card">'
        + _switch_head(
            "Cancellation cutoff", "cancel_cutoff_enabled",
            "DJs cannot cancel in the bot shortly before the event", on_cutoff,
        )
        + _number_input(
            "cancel_cutoff_minutes", "Minutes before the event starts", cutoff,
            0, MAX_CUTOFF_MINUTES,
            "0 means DJs can cancel until the event starts. Admins can always cancel.",
        )
        + "</section>"
    )
    return _page(
        f"{_sub_head(csrf)}"
        f"{_message(message)}"
        f'<form method="post" action="/booking-rules">{_csrf_field(csrf)}'
        f"{slot_card}{cutoff_card}"
        '<div class="actions"><button class="btn" type="submit" data-save-on-change>'
        "Save booking rules</button></div></form>"
    )


def render_edit_rule(
    view: RuleView,
    options: list[tuple[str, str]],
    csrf: str,
    message: ActionResult | None = None,
    values: dict[str, str] | None = None,
) -> str:
    rule = view.rule
    values = values or {}
    return _page(
        f"{_TOP}{_message(message)}"
        f'<section class="card"><h3>Edit rule #{_e(rule.id)} '
        f"({_e(texts.field_name(rule.field))})</h3>"
        f'<form method="post" action="/schedule/rules/{_e(rule.id)}/edit">{_csrf_field(csrf)}'
        f'<input type="hidden" name="field" value="{_e(rule.field)}">'
        + _rule_inputs(
            {
                "value": values.get("value", rule.value),
                "every": values.get("every", str(rule.every)),
                "start": values.get("start", rule.anchor.isoformat()),
            },
            options,
        )
        + '<div class="actions"><button class="btn" type="submit">Save</button>'
        '<a class="btn g cancel" href="/schedule">Cancel</a></div></form></section>'
    )


def render_confirm_remove_rule(view: RuleView, csrf: str) -> str:
    rule = view.rule
    return _page(
        f"{_TOP}"
        '<section class="card"><h3>Remove a rule</h3>'
        f"<p>Remove rule #{_e(rule.id)} ({_e(texts.field_name(rule.field))} "
        f'"{_e(rule.value)}", every {_e(rule.every)}, from {_e(view.label)})?</p>'
        '<p class="muted">Events keep their values until you apply the changes.</p>'
        f'<div class="actions"><form method="post" action="/schedule/rules/{_e(rule.id)}/remove">'
        f'{_csrf_field(csrf)}<button class="btn red" type="submit">Remove</button></form>'
        '<a class="btn g cancel" href="/schedule">Cancel</a></div></section>'
    )


def render_edit_event(
    event,
    csrf: str,
    message: ActionResult | None = None,
    values: dict[str, str] | None = None,
    original: dict[str, str] | None = None,
) -> str:
    """The event form. ``original`` holds the values the form first showed (hidden
    fields), so a save only touches the fields the admin changed."""
    stored = {
        "name": texts.event_name(event),
        "genre": event.genre or "",
        "location": event.location or "",
        "note": event.notes or "",
    }
    shown = values or stored
    first = original or stored
    hidden = "".join(
        f'<input type="hidden" name="orig_{name}" value="{_e(first[name])}">'
        for name in ("name", "genre", "location", "note")
    )
    return _page(
        f"{_TOP}{_message(message)}"
        f'<section class="card"><h3>{_e(texts.event_name(event))} &middot; '
        f"{_e(event.date.strftime('%d.%m.%Y'))}</h3>"
        f'<form method="post" action="/schedule/events/{_e(quote(event.page_id, safe=""))}">'
        f"{_csrf_field(csrf)}{hidden}"
        + _text_field("name", "Name", shown["name"], 60, "Empty: the default event name")
        + _text_field("genre", "Genre", shown["genre"], 40, "")
        + _text_field("location", "Location", shown["location"], 80, "")
        + labeled_textarea(
            "note", "Note", shown["note"], maxlength=300,
            helper="Optional \u00b7 max. 300 characters",
        )
        + '<p class="muted">An empty genre or location goes back to the rules (or stays empty '
        "on a manual event). A value you enter is kept even when rules or the default name change. "
        "If the event has a poster, a new name can make a new one that needs a review.</p>"
        '<div class="actions"><button class="btn" type="submit">Save</button>'
        '<a class="btn g cancel" href="/schedule">Cancel</a></div></form></section>'
    )


def _day(day: datetime.date | None) -> str:
    return day.strftime("%d.%m.%Y") if day else "as soon as the interval allows"


def _grid_line(old: GridSettings, new: GridSettings) -> str:
    parts = []
    if old.interval_days != new.interval_days:
        parts.append(f"One event every {old.interval_days} days \u2192 {new.interval_days} days.")
    if old.first_date != new.first_date:
        parts.append(f"First date: {_day(old.first_date)} \u2192 {_day(new.first_date)}.")
    if old.enabled != new.enabled:
        parts.append(f"Scheduled events: {'on' if new.enabled else 'off'}.")
    if old.lookahead != new.lookahead:
        parts.append(f"Future events kept ready: {old.lookahead} \u2192 {new.lookahead}.")
    return " ".join(parts) or "No setting changes."


def _numbered(rule: Rule, numbers: dict[int, int]) -> str:
    number = numbers.get(rule.id, 0) if rule.id is not None else 0
    return f"Rule {number}" if number else "A rule"


def _rule_text(rule: Rule) -> str:
    return f"{texts.field_name(rule.field)} \u2192 {rule.value} \u00b7 {_every_text(rule.every)}"


def _conflict_box(
    index: int, a: Rule, b: Rule, numbers: dict[int, int], choice: str | None
) -> str:
    name_a, name_b = _numbered(a, numbers), _numbered(b, numbers)

    def radio(value: str, keep: str, drop: str) -> str:
        checked = " checked" if choice == value else ""
        return (
            f'<label><input type="radio" name="keep_{index}" value="{value}"{checked}> '
            f"Keep {_e(keep.lower())} (remove {_e(drop.lower())})</label>"
        )

    return (
        f'<fieldset class="conflict"><legend><b>Conflict: two rules hit the same event'
        "</b></legend>"
        f"<p>{_e(name_a)} \u00b7 {_e(_rule_text(a))}<br>{_e(name_b)} \u00b7 {_e(_rule_text(b))}</p>"
        + radio("a", name_a, name_b)
        + radio("b", name_b, name_a)
        + "</fieldset>"
    )


def render_schedule_confirm(
    old: GridSettings,
    new: GridSettings,
    plan: SchedulePlan,
    numbers: dict[int, int],
    digest: str,
    csrf: str,
    choices: dict[int, str] | None = None,
    message: ActionResult | None = None,
) -> str:
    """The confirmation step of a schedule change: its effects and, per conflict, which
    rule to keep. Everything the next step needs travels in hidden fields."""
    choices = choices or {}
    hidden = "".join(
        f'<input type="hidden" name="{name}" value="{_e(value)}">'
        for name, value in (
            ("interval", str(new.interval_days)),
            ("first_date", new.first_date.isoformat() if new.first_date else ""),
            ("lookahead", str(new.lookahead)),
            ("digest", digest),
        )
    )
    if new.enabled:
        hidden = '<input type="hidden" name="enabled" value="on">' + hidden
    effects = [
        f"{_numbered(old_rule, numbers)} ({_rule_text(old_rule)}) moves: "
        f"{_day(old_rule.anchor)} \u2192 {_day(moved.anchor)}"
        for old_rule, moved in plan.moves
    ] or ["No rule moves."]
    count = plan.new_events
    effects.append(
        f"{count} new event{'s' if count != 1 else ''} will be created."
        if count
        else "No new events will be created."
    )
    if plan.off_grid_events:
        effects.append(
            "These upcoming events are not on the new grid; they stay as they are: "
            + ", ".join(d.label for d in plan.off_grid_events)
            + "."
        )
    listing = "".join(f"<li>{_e(line)}</li>" for line in effects)
    conflicts = "".join(
        _conflict_box(i, a, b, numbers, choices.get(i)) for i, (a, b) in enumerate(plan.conflicts)
    )
    resolve = ""
    if plan.conflicts:
        conflicts = (
            '<p class="muted">Two rules would set a value for the same event. Choose which '
            "rule to keep for every conflict; the other one is removed.</p>" + conflicts
        )
        resolve = (
            '<p><button class="btn g" type="submit" name="resolve_all" value="1">'
            "Resolve all: keep the earlier rule</button></p>"
        )
    return _page(
        f"{_TOP}{_message(message)}"
        '<section class="card"><h3>Confirm schedule change</h3>'
        f"<p>{_e(_grid_line(old, new))}</p><ul>{listing}</ul>"
        '<p class="muted">Upcoming events whose values change are listed after you apply.</p>'
        f'<form method="post" action="/schedule/settings/confirm">{_csrf_field(csrf)}{hidden}'
        f"{conflicts}{resolve}"
        '<div class="actions">'
        '<button class="btn" type="submit">Apply changes</button>'
        '<a class="btn g cancel" href="/schedule">Cancel</a></div></form></section>'
    )


def _review_hint(changes: list[PendingView]) -> str:
    count = len({c.uid for c in changes if c.new_review})
    if not count:
        return ""
    events = "1 of the renamed events has a poster" if count == 1 else (
        f"{count} of the renamed events have a poster"
    )
    return (
        f'<p class="msg err" role="status">{events}. A new name can make a new poster, which '
        "needs a new review.</p>"
    )


def render_apply(
    changes: list[PendingView], csrf: str, message: ActionResult | None = None
) -> str:
    if not changes:
        body = (
            '<p class="muted">No upcoming event changes.</p>'
            '<a class="btn g" href="/schedule">Back</a>'
        )
    else:
        items = "".join(
            f'<label class="row"><input type="checkbox" name="pick" '
            f'value="{_e(pick_key(c.uid, c.field))}"> <span class="who">{_e(c.text)}</span></label>'
            f'<input type="hidden" name="shown" value="{_e(pick_key(c.uid, c.field))}">'
            for c in changes
        )
        body = (
            f'<p>{_e(texts.APPLY_HEADING)}</p>{_review_hint(changes)}'
            f'<form method="post" action="/schedule/apply">{_csrf_field(csrf)}{items}'
            '<div class="actions">'
            '<button class="btn" type="submit" name="choice" value="all">'
            f"{_e(texts.APPLY_ALL)}</button>"
            f'<button class="btn" type="submit" name="choice" value="selected">'
            f"{_e(texts.APPLY_SELECTED)}</button>"
            f'<button class="btn g" type="submit" name="choice" value="keep">'
            f"{_e(texts.APPLY_KEEP)}</button></div></form>"
        )
    return _page(f"{_TOP}{_message(message)}"
                 f'<section class="card"><h3>Changes to apply</h3>{body}</section>')


def render_notice(message: str) -> str:
    return _page(
        f'<div class="top"><div class="brand">{_BRAND}</div></div>'
        f'<section class="card"><p>{_e(message)}</p>'
        '<a class="btn g" href="/">Back to the admin page</a></section>'
    )


# --- event announcements ---

TEMPLATE_MAXLENGTH = 6000
_PLACEHOLDER_HELP = {
    "title": "the event name",
    "date": "start date and time, shown in each reader's time zone",
    "countdown": "time until the start, for example \"in 3 days\"",
    "description": "the event's notes",
    "notes": "the event's notes (same as {description})",
    "location": "the location (empty when none)",
    "genre": "the genre (empty when none)",
    "lineup": "one line per slot: start time and DJ, or open slot",
    "slots": "number of slots",
    "booked": "number of booked slots",
    "now_playing": "the DJ playing now (empty before the start)",
    "next_up": "the next DJ (empty after the last slot)",
    "status": "a short line: starting soon, live now or ended",
}
_KIND_TITLE = {GENERAL: "General announcement", START: "Start announcement"}
_KIND_HELP = {
    GENERAL: "Posted before the event by the rules above.",
    START: "Posted when the event starts and edited as the slots change.",
}


def _hhmm(value: datetime.time) -> str:
    return f"{value.hour:02d}:{value.minute:02d}"


def _ann_rule_text(rule: AnnouncementRule) -> str:
    return texts.announce_rule_line(rule.id, rule.days_before, _hhmm(rule.post_time))


def _ann_rule_inputs(values: dict[str, str]) -> str:
    return labeled_input(
        "days", "Days before the event", values.get("days", ""),
        helper="0 to 365. 0 means on the day of the event.", maxlength=5,
        check="int:0-365", extra=' inputmode="numeric"',
    ) + labeled_input(
        "time", "Time of day", values.get("time", ""),
        helper="Use HH:MM, e.g. 18:00 (the bot's time zone).", maxlength=10, check="hhmm",
    )


def _ann_rule_row(rule: AnnouncementRule, number: int, event) -> str:
    days = rule.days_before
    when = "On the day" if days == 0 else f"{days} day{'' if days == 1 else 's'} before"
    if event is None:
        second = "No upcoming event"
    else:
        post = rule_post_time(event, rule)
        second = (
            f"{event.event_id} {event.date.strftime('%d.%m.')} \u2192 "
            f"posted {post.strftime('%a %d.%m. %H:%M')}"
        )
    return _rule_item(
        number,
        f"{when} \u00b7 {_hhmm(rule.post_time)}",
        second,
        f"/announcements/rules/{rule.id}/edit",
        f"/announcements/rules/{rule.id}/remove",
    )


def _ann_settings_card(
    data: AnnouncementPageData, csrf: str, values: dict[str, str] | None
) -> str:
    stored = data.settings
    if values is None:
        channel = str(stored.channel_id) if stored.channel_id else ""
        general_on, start_on = stored.general_enabled, stored.start_enabled
        publish_on = stored.publish
    else:
        channel = values.get("channel", "")
        general_on, start_on = GENERAL in values, START in values
        publish_on = "publish" in values
    if stored.channel_id is None:
        current = "No channel is set."
    elif data.channel_name:
        current = f"Current channel: #{data.channel_name} ({stored.channel_id})"
    else:
        current = f"Current channel: {stored.channel_id} (not found on the server)"
    warn = ""
    if stored.channel_id is None and (stored.general_enabled or stored.start_enabled):
        warn = '<p class="msg err">No channel is set, so nothing is posted.</p>'
    return (
        '<section class="card"><h3>Announcement settings</h3>'
        f"{warn}"
        f'<form method="post" action="/announcements/settings">{_csrf_field(csrf)}'
        + '<div class="chanrow">'
        + labeled_input(
            "channel", "Channel ID", channel,
            helper="Only digits. A text channel the bot can post in. Empty clears the channel.",
            maxlength=25, check="digits", clear=True, extra=' inputmode="numeric"',
        )
        + f'<p class="kv">{_e(current)}</p></div>'
        + _switch_row(GENERAL, "General announcement (before the event, by the rules)", general_on)
        + _switch_row(START, "Start announcement (when the event starts)", start_on)
        + _switch_row(
            "publish",
            "Publish new announcements to following servers (announcement channels only)",
            publish_on,
        )
        + '<div class="actions"><button class="btn" type="submit">Save settings</button></div>'
        "</form>"
        '<p class="muted">Turning the general announcement on creates a default rule '
        "(3 days before at 18:00) when there are no rules. An announcement is only posted "
        "when every slot of the event is booked. Without a channel nothing is posted.</p>"
        "</section>"
    )


def _ann_rules_card(
    data: AnnouncementPageData, csrf: str, values: dict[str, str] | None
) -> str:
    items = [_ann_rule_row(r, i, data.event) for i, r in enumerate(data.rules, 1)]
    return _rules_card(
        "Posting rules",
        items,
        "No rules yet. Nothing is posted before events. Add one below.",
        "Each rule posts one message per event: the given number of days "
        "before the event at the given time. 0 days means on the day of the event.",
        "/announcements/rules/add",
        csrf,
        _ann_rule_inputs(values or {"days": "", "time": "18:00"}),
    )


def _ann_check_panel(
    check: TemplateCheck, event, limit: int = MAX_LENGTH, names: Names | None = None
) -> str:
    """The check result and preview. A ``limit`` below the message limit is one Discord
    shortens to (the event description), so going over it is a note, not an error."""
    if check.ok:
        verdict = '<p class="msg ok" role="status">The template is valid and can be posted.</p>'
    else:
        items = "".join(f"<li>{_e(p)}</li>" for p in check.problems)
        verdict = (
            '<div class="msg err" role="status">The template cannot be posted.'
            f"<ul>{items}</ul></div>"
        )
    warnings = ""
    if check.warnings:
        warnings = '<ul class="kv">' + "".join(f"<li>{_e(w)}</li>" for w in check.warnings)
        warnings += "</ul>"
    left = limit - check.length
    if left >= 0:
        rest = f"{left} left"
    elif limit < MAX_LENGTH and check.length <= MAX_LENGTH:  # above it, refused instead
        rest = f"{-left} over, will be shortened"
    else:
        rest = f"{-left} over"
    if event is None:
        source = "the sample event (there is no upcoming event)"
    else:
        source = f"the next event: {event.event_id} on {event.date.strftime('%d.%m.%Y')}"
    return (
        f'<div class="sub"><h4>Check</h4>{verdict}{warnings}'
        f'<p class="muted">{check.length} / {limit} characters ({rest})</p>'
        f'<p class="muted">Preview filled with {_e(source)}. Times are shown in '
        f"{_e(get_timezone().key)}; Discord shows them in each reader's time zone. Point at a "
        "spoiler to see its text.</p>"
        f'<div class="dc">{render_markdown(check.preview, names)}</div>'
        '<details class="raw"><summary>Show the text that is sent</summary>'
        f'<pre class="pv">{_e(check.preview)}</pre></details></div>'
    )


def _ann_template_card(
    kind: str,
    data: AnnouncementPageData,
    csrf: str,
    draft: str | None,
    check: TemplateCheck | None,
) -> str:
    stored = data.settings.general_template if kind == GENERAL else data.settings.start_template
    text = stored if draft is None else draft
    state = "the default template" if stored == DEFAULT_TEMPLATES[kind] else "a custom template"
    save = f"/announcements/templates/{kind}/save"
    names = "".join(
        f"<dt>{_e('{' + name + '}')}</dt><dd>{_e(_PLACEHOLDER_HELP.get(name, ''))}</dd>"
        for name in PLACEHOLDERS[kind]
    )
    panel = _ann_check_panel(check, data.event, names=data.names) if check is not None else ""
    return (
        f'<section class="card"><h3>{_e(_KIND_TITLE[kind])} template</h3>'
        f'<p class="muted">{_e(_KIND_HELP[kind])} The stored text is {state}. '
        "Discord markdown and role mentions (&lt;@&amp;role id&gt;) work; @everyone and "
        "@here never ping.</p>"
        f'<form method="post" action="{save}">{_csrf_field(csrf)}'
        + labeled_textarea(
            "text", f"{_KIND_TITLE[kind]} template", text, maxlength=TEMPLATE_MAXLENGTH,
            rows=12, field_id=f"f-text-{kind}", css="in ta",
            helper=f"Placeholders from the list below \u00b7 max. {TEMPLATE_MAXLENGTH} "
            f"characters (filled in: max. {MAX_LENGTH}).",
            extra=f' data-placeholders="{_e(" ".join(PLACEHOLDERS[kind]))}"',
        )
        + '<div class="actions">'
        f'<button class="btn g" type="submit" formaction="/announcements/templates/{kind}/check">'
        "Check and preview</button>"
        '<button class="btn" type="submit">Save</button></div></form>'
        f"{panel}"
        f'<dl class="ph">{names}</dl>'
        '<p class="muted">Write {{ and }} for a literal brace. Save always runs the check '
        "first and refuses a template that cannot be posted. An empty text means the default "
        "template.</p>"
        f'<form method="post" action="{save}">{_csrf_field(csrf)}'
        '<input type="hidden" name="text" value="">'
        '<button class="btn red" type="submit">Reset to default</button></form>'
        "</section>"
    )


def _ann_tile(href: str, title: str, status: str, on: bool) -> str:
    dot = '<span class="dot"></span>' if on else ""
    return (
        f'<a class="tile" href="{_e(href)}"><div class="t">{_e(title)} <i>\u2192</i></div>'
        f'<div class="s">{dot}{_e(status)}</div></a>'
    )


def render_announcements(
    data: AnnouncementPageData,
    csrf: str,
    message: ActionResult | None = None,
    *,
    settings_values: dict[str, str] | None = None,
) -> str:
    """The Announcements page: the settings and a tile for each kind of announcement."""
    stored = data.settings
    count = len(data.rules)
    general = (
        f"On \u00b7 {count} rule{'' if count == 1 else 's'}" if stored.general_enabled else "Off"
    )
    start = "On" if stored.start_enabled else "Off"
    return _page(
        f"{_sub_head(csrf)}"
        f"{_message(message)}"
        f"{_ann_settings_card(data, csrf, settings_values)}"
        '<div class="tiles stack">'
        + _ann_tile(
            "/announcements/general", _KIND_TITLE[GENERAL], general, stored.general_enabled
        )
        + _ann_tile("/announcements/start", _KIND_TITLE[START], start, stored.start_enabled)
        + "</div>"
    )


def _ann_sub_page(
    kind: str,
    data: AnnouncementPageData,
    csrf: str,
    message: ActionResult | None,
    drafts: dict[str, str] | None,
    checked: tuple[str, TemplateCheck] | None,
    before: str = "",
) -> str:
    draft = (drafts or {}).get(kind)
    check = checked[1] if checked is not None and checked[0] == kind else None
    return _page(
        f"{_sub_head(csrf, '/announcements', 'Back to announcements')}"
        f"{_message(message)}{before}"
        f"{_ann_template_card(kind, data, csrf, draft, check)}"
    )


def render_announcements_general(
    data: AnnouncementPageData,
    csrf: str,
    message: ActionResult | None = None,
    *,
    rule_values: dict[str, str] | None = None,
    drafts: dict[str, str] | None = None,
    checked: tuple[str, TemplateCheck] | None = None,
) -> str:
    """The general announcement: posting rules and the template editor. ``drafts`` keep typed
    text after a check or a refused save; ``checked`` is the check result shown under it."""
    return _ann_sub_page(
        GENERAL, data, csrf, message, drafts, checked,
        before=_ann_rules_card(data, csrf, rule_values),
    )


def render_announcements_start(
    data: AnnouncementPageData,
    csrf: str,
    message: ActionResult | None = None,
    *,
    drafts: dict[str, str] | None = None,
    checked: tuple[str, TemplateCheck] | None = None,
) -> str:
    """The start announcement: the template editor."""
    return _ann_sub_page(START, data, csrf, message, drafts, checked)


def render_edit_announcement_rule(
    rule: AnnouncementRule,
    csrf: str,
    message: ActionResult | None = None,
    values: dict[str, str] | None = None,
) -> str:
    shown = values or {"days": str(rule.days_before), "time": _hhmm(rule.post_time)}
    return _page(
        f"{_TOP}{_message(message)}"
        f'<section class="card"><h3>Edit rule #{_e(rule.id)}</h3>'
        f'<form method="post" action="/announcements/rules/{_e(rule.id)}/edit">'
        f"{_csrf_field(csrf)}"
        + _ann_rule_inputs(shown)
        + '<p class="muted">A change applies to events this rule has not posted for yet.</p>'
        '<div class="actions"><button class="btn" type="submit">Save</button>'
        '<a class="btn g cancel" href="/announcements/general">Cancel</a></div></form></section>'
    )


def render_confirm_remove_announcement_rule(rule: AnnouncementRule, csrf: str) -> str:
    return _page(
        f"{_TOP}"
        '<section class="card"><h3>Remove a rule</h3>'
        f"<p>Remove rule {_e(_ann_rule_text(rule))}?</p>"
        '<p class="muted">Announcements this rule already posted stay in the channel.</p>'
        f'<div class="actions"><form method="post" '
        f'action="/announcements/rules/{_e(rule.id)}/remove">'
        f'{_csrf_field(csrf)}<button class="btn red" type="submit">Remove</button></form>'
        '<a class="btn g cancel" href="/announcements/general">Cancel</a></div></section>'
    )
