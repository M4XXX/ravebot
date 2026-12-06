"""Tests for the DJ export and import pages of the admin page (routes and pages)."""
from __future__ import annotations

from typing import Any

import aiohttp
import pytest

from bot.results import Change
from bot.services.dj_transfer import (
    Collision,
    FieldDiff,
    Identical,
    ImportResult,
    Preview,
    PreviewStore,
)
from bot.services.dj_transfer_file import FileDj, FileRefusal, Rejected
from bot.ui import texts
from bot.web.auth import SessionManager
from tests.web.test_app import FakeService, _auth, make_client
from tests.web.test_dj_routes import FakeDjs

MEMBER = 123456789012345678
OTHER = 223456789012345678
PNG = b"\x89PNG\r\n\x1a\nfake-logo"
ZIP = b"PK\x03\x04-a-dj-export"

ROWS = [
    {
        "discord_user_id": -1, "dj_name": "DJ Testa", "vrchat_name": None,
        "stream_url_primary": "https://twitch.tv/testa", "stream_url_backup": None,
        "active_booking": False, "has_logo": True, "discord_name": "testa_dj",
    },
    {
        "discord_user_id": MEMBER, "dj_name": "Mira", "vrchat_name": "Mira VR",
        "stream_url_primary": "https://twitch.tv/mira",
        "stream_url_backup": "https://youtube.com/mira",
        "active_booking": False, "has_logo": False, "discord_name": None,
    },
    {
        "discord_user_id": -2, "dj_name": "Nova", "vrchat_name": None,
        "stream_url_primary": "https://twitch.tv/nova", "stream_url_backup": None,
        "active_booking": False, "has_logo": False, "discord_name": None,
    },
]


def _dj(ref: str, name: str, **kw: Any) -> FileDj:
    values: dict[str, Any] = {
        "vrchat": None, "link": f"https://twitch.tv/{ref}", "alt_link": None,
        "discord_id": None, "discord_name": None, "logo": None,
    }
    values.update(kw)
    return FileDj(ref=ref, name=name, **values)


def _diffs(old_name: str, new_name: str, old_logo: str | None = None) -> list[FieldDiff]:
    return [
        FieldDiff("DJ name", old_name, new_name, old_name != new_name),
        FieldDiff("VRChat name", "Mira VR", None, True),
        FieldDiff("Stream link", "https://twitch.tv/mira", "https://twitch.tv/mira", False),
        FieldDiff("Backup link", None, None, False),
        FieldDiff("Logo", old_logo, "logo", True),
        FieldDiff("Discord identity", f"Discord ID {MEMBER}", f"Discord ID {MEMBER}", False,
                  info=True),
    ]


def _preview(token: str = "tok-1") -> Preview:
    single = Collision(
        ref="2", dj=_dj("2", "Mira New", discord_id=MEMBER, logo=PNG),
        existing=[ROWS[1]], matched_on=("Discord ID",), diffs=_diffs("Mira", "Mira New"),
        can_overwrite=True, fingerprint="f1",
    )
    locked = Collision(
        ref="3", dj=_dj("3", "DJ Testa", discord_id=OTHER),
        existing=[ROWS[0], {**ROWS[2], "dj_name": "Testa Two"}],
        matched_on=("Discord user name", "DJ name"), diffs=_diffs("DJ Testa", "DJ Testa", "logo"),
        can_overwrite=False, fingerprint="f2",
    )
    return Preview(
        token=token,
        new=[_dj("1", "Luna", vrchat="Luna VR", logo=PNG, discord_name="luna_dj")],
        collisions=[single, locked],
        identical=[Identical(_dj("4", "Nova"), "Nova", "guest", "guest")],
        rejected=[Rejected("entry 5", "The stream link is missing.")],
    )


class FakeTransfer:
    def __init__(self) -> None:
        self.store = PreviewStore()
        self.exported: list[Any] = []
        self.prepared: list[bytes] = []
        self.applied: list[tuple[str, dict, str]] = []
        self.refusal: str | None = None
        self.preview = _preview()
        self.result = ImportResult(
            True, texts.dj_import_done(1, 1, 2, 1, 1), added=["Luna"],
            overwritten=["Mira New"], skipped=["Nova", "DJ Testa"],
            failed=[("Sol", "The stream link is broken.")], changed=["Vega"],
            change=Change(
                "imported DJs from a file: 1 added, 1 overwritten, 2 skipped", count=2
            ),
            skip_reasons=[("Nova", "identical"), ("DJ Testa", "kept old")],
            notes=["Saved Mira New and linked the guest to @mira_new."],
            linked=["Mira New"],
        )

    async def export(self, ids):
        self.exported.append(None if ids is None else list(ids))
        return ZIP

    async def prepare(self, data: bytes) -> Preview:
        self.prepared.append(data)
        if self.refusal:
            raise FileRefusal(self.refusal)
        self.store.put(self.preview)
        return self.preview

    async def apply(self, token: str, choices, *, admin_name: str) -> ImportResult:
        self.applied.append((token, dict(choices), admin_name))
        if self.store.pop(token) is None:
            return ImportResult(False, texts.DJ_IMPORT_EXPIRED)
        return self.result


class Service(FakeService):
    def __init__(self) -> None:
        super().__init__()
        djs = FakeDjs()
        djs.rows = [dict(r) for r in ROWS]
        self.djs = djs
        self.logos = {-1: PNG}
        self.transfer = FakeTransfer()
        self.paused: str | None = None
        self.history: list[tuple] = []

        async def get_dj_logo(dj_id):
            return self.logos.get(dj_id)

        djs.get_dj_logo = get_dj_logo  # type: ignore[attr-defined]

    def maintenance(self) -> str | None:
        return self.paused

    async def record_history(self, actor, action, summary, **kw) -> None:
        self.history.append((action, summary, kw))


def _sessions() -> SessionManager:
    return SessionManager(secret=b"k" * 32)


def _form(csrf: str, fields: list[tuple[str, Any]]) -> aiohttp.FormData:
    form = aiohttp.FormData()
    form.add_field("csrf", csrf)
    for name, value in fields:
        if isinstance(value, tuple):
            form.add_field(name, value[1], filename=value[0], content_type="application/zip")
        else:
            form.add_field(name, value)
    return form


async def _get(service: Service, path: str) -> tuple[int, str]:
    sessions = _sessions()
    headers, _ = _auth(sessions)
    async with make_client(service, sessions) as client:
        resp = await client.get(path, headers=headers, allow_redirects=False)
        return resp.status, await resp.text()


async def _post(service: Service, path: str, fields: list[tuple[str, Any]]):
    sessions = _sessions()
    headers, csrf = _auth(sessions)
    async with make_client(service, sessions) as client:
        resp = await client.post(
            path, headers=headers, data=_form(csrf, fields), allow_redirects=False
        )
        body = await resp.read()
        return resp, body


ROUTES = [
    ("GET", "/djs/export"),
    ("POST", "/djs/export"),
    ("GET", "/djs/import"),
    ("POST", "/djs/import"),
    ("POST", "/djs/import/apply"),
    ("GET", "/djs/import/logo/tok-1/2"),
    ("GET", "/djs/logo/-1"),
]


@pytest.mark.parametrize(("method", "path"), ROUTES)
async def test_every_route_needs_a_login(method: str, path: str) -> None:
    service = Service()
    async with make_client(service) as client:
        resp = await client.request(method, path, data={"csrf": "x"}, allow_redirects=False)
        assert resp.status == 303 and resp.headers["Location"] == "/login"
    assert service.transfer.exported == service.transfer.prepared == []
    assert service.transfer.applied == []


# --- export ---


async def test_export_page_lists_every_dj_with_a_checkbox() -> None:
    status, text = await _get(Service(), "/djs/export")
    assert status == 200
    assert 'action="/djs/export"' in text and 'method="post"' in text
    for row in ROWS:
        assert f'name="dj" value="{row["discord_user_id"]}"' in text
    assert "DJ Testa" in text and "guest, Discord user name testa_dj" in text
    assert f"member, Discord ID {MEMBER}" in text and "guest @" not in text
    assert "guest" in text.lower() and "https://youtube.com/mira" in text
    assert 'name="scope" value="selected"' in text and 'name="scope" value="all"' in text
    assert "Export selected" in text and "Export all" in text
    assert 'name="csrf"' in text


async def test_export_selected_returns_a_zip_attachment_with_only_those_djs() -> None:
    service = Service()
    resp, body = await _post(
        service, "/djs/export",
        [("dj", "-1"), ("dj", str(MEMBER)), ("dj", "nope"), ("scope", "selected")],
    )
    assert resp.status == 200 and body == ZIP
    assert resp.content_type == "application/zip"
    disposition = resp.headers["Content-Disposition"]
    assert disposition.startswith('attachment; filename="ravebot-djs-')
    assert disposition.endswith('.zip"')
    assert service.transfer.exported == [[-1, MEMBER]]
    assert service.history == []


async def test_export_all_ignores_checkboxes() -> None:
    service = Service()
    resp, body = await _post(service, "/djs/export", [("dj", "-1"), ("scope", "all")])
    assert resp.status == 200 and body == ZIP
    assert service.transfer.exported == [None]


async def test_export_without_choice_is_400_and_page() -> None:
    service = Service()
    resp, body = await _post(service, "/djs/export", [("scope", "selected")])
    assert resp.status == 400
    text = body.decode()
    assert "Choose at least one DJ" in text and 'name="dj"' in text
    assert service.transfer.exported == []


async def test_export_is_allowed_during_maintenance() -> None:
    service = Service()
    service.paused = "A backup import is running."
    resp, body = await _post(service, "/djs/export", [("scope", "all")])
    assert resp.status == 200 and body == ZIP


# --- import: upload and preview ---


async def test_import_page_has_the_upload_form() -> None:
    status, text = await _get(Service(), "/djs/import")
    assert status == 200
    assert 'action="/djs/import"' in text and 'enctype="multipart/form-data"' in text
    assert 'name="djfile"' in text and 'accept=".zip' in text


async def test_import_upload_shows_the_preview_with_three_groups_and_a_default_keep_old_radio(
) -> None:
    service = Service()
    resp, body = await _post(service, "/djs/import", [("djfile", ("djs.zip", ZIP))])
    text = body.decode()
    assert resp.status == 200
    assert service.transfer.prepared == [ZIP]
    for heading in ("New", "Collisions", "Already identical", "Cannot be imported"):
        assert f">{heading}" in text, heading
    # new DJ with links, Discord identity and logo thumbnail
    assert "Luna" in text and "Luna VR" in text
    assert "guest, Discord user name luna_dj" in text and "guest @" not in text
    # the locked collision lists the bot's DJs with the same identity wording
    assert "DJ Testa (guest, Discord user name testa_dj)" in text
    assert 'src="/djs/import/logo/tok-1/1"' in text
    # collision table, old and new logo, the radio pair with Keep old checked
    assert "Mira New" in text and "matches" in text
    assert "In the bot" in text and "In the file" in text and "(empty)" in text
    assert 'src="/djs/import/logo/tok-1/2"' in text
    assert 'name="choice_2" value="keep" checked' in text
    assert 'name="choice_2" value="use"' in text
    # identical and rejected
    assert "Nova" in text and "guest" in text
    assert "entry 5" in text and "The stream link is missing." in text
    assert 'name="token" value="tok-1"' in text and 'action="/djs/import/apply"' in text
    assert "Nothing is written" in text
    assert service.history == []


async def test_locked_collision_has_no_use_new_option_and_lists_both_existing_djs() -> None:
    service = Service()
    _, body = await _post(service, "/djs/import", [("djfile", ("djs.zip", ZIP))])
    text = body.decode()
    assert 'name="choice_3" value="use"' not in text
    assert 'name="choice_3" value="keep" checked' in text
    locked = text.split('name="choice_3"')[0].rsplit("<section", 1)[-1]
    assert "DJ Testa" in locked and "Testa Two" in locked
    assert "two different" in locked
    # the old logo of the first matched DJ comes from the stored logo route
    assert 'src="/djs/logo/-1"' in text


async def test_preview_escapes_values() -> None:
    service = Service()
    evil = _dj("1", "<script>alert(1)</script>", link='https://x.y/"><img src=x>',
               vrchat="<b>vr</b>", discord_name="a<b>")
    service.transfer.preview = Preview(
        token="tok-1", new=[evil], collisions=[], identical=[],
        rejected=[Rejected("<i>entry</i>", "<u>bad</u>")],
    )
    _, body = await _post(service, "/djs/import", [("djfile", ("djs.zip", ZIP))])
    text = body.decode()
    assert "<script>alert(1)" not in text and "&lt;script&gt;alert(1)" in text
    assert '"><img src=x>' not in text and "<b>vr</b>" not in text
    assert "<i>entry</i>" not in text and "<u>bad</u>" not in text


async def test_import_refused_during_maintenance_503() -> None:
    service = Service()
    service.paused = "A backup import is running."
    resp, body = await _post(service, "/djs/import", [("djfile", ("djs.zip", ZIP))])
    assert resp.status == 503 and "A backup import is running." in body.decode()
    assert service.transfer.prepared == []


async def test_import_without_file_is_400() -> None:
    service = Service()
    resp, body = await _post(service, "/djs/import", [])
    assert resp.status == 400 and "Choose a DJ export file" in body.decode()
    assert service.transfer.prepared == []


async def test_import_file_refusal_message_is_shown() -> None:
    service = Service()
    service.transfer.refusal = texts.DJ_FILE_IS_BACKUP
    resp, body = await _post(service, "/djs/import", [("djfile", ("b.gz", b"\x1f\x8bxx"))])
    assert resp.status == 400
    assert "This is a database backup, not a DJ export." in body.decode()
    assert 'name="djfile"' in body.decode()


async def test_import_upload_limit_is_the_dj_file_limit() -> None:
    from bot.services.dj_transfer_file import MAX_DJ_FILE
    from bot.web import app as app_module

    assert "/djs/import" in app_module.UPLOAD_PATHS
    assert app_module.MAX_DJ_UPLOAD > MAX_DJ_FILE
    # a logo-sized limit would refuse it: 7 MB is above MAX_UPLOAD
    service = Service()
    resp, _ = await _post(service, "/djs/import", [("djfile", ("djs.zip", ZIP + b"x" * 7_000_000))])
    assert resp.status == 200 and len(service.transfer.prepared[0]) > 7_000_000


# --- apply ---


async def test_apply_passes_choices_and_records_one_history_entry() -> None:
    service = Service()
    service.transfer.store.put(service.transfer.preview)
    resp, body = await _post(
        service, "/djs/import/apply",
        [("token", "tok-1"), ("choice_2", "use"), ("choice_3", "keep"), ("choice_x", "use")],
    )
    text = body.decode()
    assert resp.status == 200
    assert service.transfer.applied == [("tok-1", {"2": "use"}, "The admin page")]
    assert service.history == [(
        "web:POST /djs/import/apply",
        "imported DJs from a file: 1 added, 1 overwritten, 2 skipped",
        {"count": 2},
    )]
    assert texts.dj_import_done(1, 1, 2, 1, 1) in text
    assert "Luna" in text and "Mira New" in text
    assert "identical" in text and "kept old" in text
    assert "Sol" in text and "The stream link is broken." in text
    assert "Vega" in text and "changed since the preview" in text
    assert "linked the guest to @mira_new" in text
    assert LINK_SENTENCE in text


LINK_SENTENCE = "the DJ was linked to that member"


async def test_apply_passes_only_use_choices() -> None:
    service = Service()
    service.transfer.store.put(service.transfer.preview)
    await _post(
        service, "/djs/import/apply",
        [("token", "tok-1"), ("choice_2", "keep"), ("choice_3", "keep"), ("choice_4", "use")],
    )
    assert service.transfer.applied == [("tok-1", {"4": "use"}, "The admin page")]


async def test_result_notes_without_a_link_leave_out_the_link_sentence() -> None:
    service = Service()
    service.transfer.store.put(service.transfer.preview)
    service.transfer.result = ImportResult(
        True, texts.dj_import_done(0, 1, 0, 0, 0), overwritten=["Mira New"],
        notes=["Mira New: The link has no https."],
    )
    resp, body = await _post(service, "/djs/import/apply", [("token", "tok-1")])
    text = body.decode()
    assert resp.status == 200 and "Mira New: The link has no https." in text
    assert LINK_SENTENCE not in text


async def test_result_shows_each_skipped_dj_with_its_own_reason() -> None:
    service = Service()
    service.transfer.store.put(service.transfer.preview)
    service.transfer.result = ImportResult(
        True, texts.DJ_IMPORT_NOTHING, skipped=["Mira", "Mira"],
        skip_reasons=[("Mira", "identical"), ("Mira", "kept old")],
    )
    resp, body = await _post(service, "/djs/import/apply", [("token", "tok-1")])
    text = body.decode()
    assert "skipped: identical" in text and "skipped: kept old" in text


async def test_apply_with_nothing_written_records_nothing() -> None:
    service = Service()
    service.transfer.store.put(service.transfer.preview)
    service.transfer.result = ImportResult(True, texts.DJ_IMPORT_NOTHING, skipped=["Nova"],
                                           skip_reasons=[("Nova", "identical")])
    resp, body = await _post(service, "/djs/import/apply", [("token", "tok-1")])
    assert resp.status == 200 and texts.DJ_IMPORT_NOTHING in body.decode()
    assert service.history == []


async def test_apply_with_expired_token_shows_the_expired_message() -> None:
    service = Service()
    resp, body = await _post(service, "/djs/import/apply", [("token", "gone")])
    assert resp.status == 400 and texts.DJ_IMPORT_EXPIRED in body.decode()
    assert service.history == []


async def test_apply_default_without_choices_is_keep() -> None:
    service = Service()
    service.transfer.store.put(service.transfer.preview)
    await _post(service, "/djs/import/apply", [("token", "tok-1")])
    assert service.transfer.applied == [("tok-1", {}, "The admin page")]


async def test_apply_refused_during_maintenance_503() -> None:
    service = Service()
    service.paused = "A backup import is running."
    service.transfer.store.put(service.transfer.preview)
    resp, body = await _post(service, "/djs/import/apply", [("token", "tok-1")])
    assert resp.status == 503 and "A backup import is running." in body.decode()
    assert service.transfer.applied == [] and service.history == []


# --- logos ---


async def test_logo_routes_return_png_and_404() -> None:
    service = Service()
    service.transfer.store.put(service.transfer.preview)
    sessions = _sessions()
    headers, _ = _auth(sessions)
    async with make_client(service, sessions) as client:
        resp = await client.get("/djs/import/logo/tok-1/2", headers=headers)
        assert resp.status == 200 and resp.content_type == "image/png"
        assert await resp.read() == PNG
        for missing in ("/djs/import/logo/tok-1/3", "/djs/import/logo/tok-1/99",
                        "/djs/import/logo/other/2"):
            assert (await client.get(missing, headers=headers)).status == 404, missing
        resp = await client.get("/djs/logo/-1", headers=headers)
        assert resp.status == 200 and resp.content_type == "image/png"
        assert await resp.read() == PNG
        assert (await client.get(f"/djs/logo/{MEMBER}", headers=headers)).status == 404
        assert (await client.get("/djs/logo/99999999999999999999", headers=headers)).status == 404
    # peeking does not use up the preview
    assert service.transfer.store.peek("tok-1") is not None


# --- data page ---


async def test_data_page_has_the_transfer_card() -> None:
    status, text = await _get(Service(), "/data")
    assert status == 200
    assert "Transfer DJs" in text
    assert 'href="/djs/export"' in text and 'href="/djs/import"' in text
    assert "Export DJs" in text and "Import DJs" in text
    assert "never replaces" in text
