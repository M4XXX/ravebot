"""Tests for bot/web/app.py (routes, sessions, CSRF, throttle, headers)."""
import asyncio
import html
import logging
from contextlib import asynccontextmanager

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

import bot.web.app as web_app
from bot.web.app import create_app
from bot.web.auth import COOKIE_NAME, SESSION_LIFETIME_SECONDS, LoginThrottle, SessionManager
from bot.web.service import ActionResult, AdminRow, ServerInfo, UserInfo

SHARED_TAG = '<script src="/static/admin-forms.js" defer></script>'

PASSWORD = "S3cret-Pass-xyz-9071"
OWNER = 111111111111111111
ADDED = 222222222222222222
XSS_SCRIPT = "<script>alert(1)</script>"
XSS_IMG = '"><img src=x onerror=alert(1)>'

HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; connect-src 'self'; "
        "img-src 'self' blob: https://cdn.discordapp.com; style-src 'unsafe-inline'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeService:
    def __init__(self, added_name: str = "Luna") -> None:
        self.calls: list[tuple] = []
        self.owners = {OWNER: "Boss"}
        self.added = {ADDED: added_name}
        self.add_result = ActionResult(True, "Added Nova.")
        self.fail_list = False

    def server_info(self):
        self.calls.append(("server_info",))
        return ServerInfo(999999999999999999, "Rave Galaxy", None)

    def _row(self, uid: int) -> AdminRow:
        owner = uid in self.owners
        name = self.owners[uid] if owner else self.added[uid]
        return AdminRow(UserInfo(uid, name, None, True), owner, uid in (self.rights_custom or {}))

    async def list_admins(self):
        self.calls.append(("list_admins",))
        if self.fail_list:
            raise RuntimeError("boom")
        return [self._row(uid) for uid in [*self.owners, *self.added]]

    async def admin_row(self, raw_id: str):
        self.calls.append(("admin_row", raw_id))
        try:
            uid = int(raw_id.strip())
        except ValueError:
            return None
        if uid in self.owners or uid in self.added:
            return self._row(uid)
        return None

    async def add_admin(self, raw_id: str):
        self.calls.append(("add_admin", raw_id))
        return self.add_result

    async def remove_admin(self, raw_id: str):
        self.calls.append(("remove_admin", raw_id))
        try:
            uid = int(raw_id.strip())
        except ValueError:
            return ActionResult(False, "Please enter a Discord user ID (17 to 20 digits).")
        if uid in self.owners:
            return ActionResult(False, "Owners can only be changed with ADMIN_USER_IDS.")
        if uid not in self.added:
            return ActionResult(False, "This person is not an added admin.")
        name = self.added.pop(uid)
        return ActionResult(True, f"Removed {name}.")

    def mutating_calls(self) -> list[tuple]:
        return [c for c in self.calls if c[0] in ("add_admin", "remove_admin")]

    # --- admin rights (in memory; the real rules are tested in test_admin_rights_routes) ---

    rights_defaults: dict[str, bool] | None = None
    rights_custom: dict[int, dict[str, bool]] | None = None

    def _rights(self) -> tuple[dict[str, bool], dict[int, dict[str, bool]]]:
        from bot.services.admin_rights import RIGHT_KEYS

        if self.rights_defaults is None:
            self.rights_defaults = dict.fromkeys(RIGHT_KEYS, True)
        if self.rights_custom is None:
            self.rights_custom = {}
        return self.rights_defaults, self.rights_custom

    async def default_rights(self):
        return dict(self._rights()[0])

    def custom_rights(self, user_id: int):
        custom = self._rights()[1].get(user_id)
        return None if custom is None else dict(custom)

    def _rights_target(self, raw_id: str, version: str | None) -> int | ActionResult:
        from bot.services.admin_rights import rights_version

        try:
            uid = int(raw_id.strip())
        except ValueError:
            return ActionResult(False, "Please enter a Discord user ID (17 to 20 digits).")
        if version is not None and version != rights_version():
            return ActionResult(False, "The page is out of date, reload it.")
        if uid in self.owners:
            return ActionResult(False, "Owners can only be changed with ADMIN_USER_IDS.")
        if uid not in self.added:
            return ActionResult(False, "That admin was removed.")
        return uid

    async def save_admin_rights(self, raw_id: str, keys: list[str], version: str):
        from bot.web.service import full_rights

        self.calls.append(("save_admin_rights", raw_id))
        target = self._rights_target(raw_id, version)
        if isinstance(target, ActionResult):
            return target
        self._rights()[1][target] = full_rights(keys)
        return ActionResult(True, "Saved.")

    async def use_default_rights(self, raw_id: str):
        self.calls.append(("use_default_rights", raw_id))
        target = self._rights_target(raw_id, None)
        if isinstance(target, ActionResult):
            return target
        self._rights()[1].pop(target, None)
        return ActionResult(True, "Reset.")

    async def save_default_rights(self, keys: list[str], version: str):
        from bot.services.admin_rights import rights_version
        from bot.web.service import full_rights

        self.calls.append(("save_default_rights",))
        if version != rights_version():
            return ActionResult(False, "The page is out of date, reload it.")
        self.rights_defaults = full_rights(keys)
        return ActionResult(True, "Saved.")


@asynccontextmanager
async def make_client(service=None, sessions=None, throttle=None):
    app = create_app(
        service or FakeService(),
        PASSWORD,
        sessions=sessions or SessionManager(secret=b"k" * 32),
        throttle=throttle,
        fail_delay=0,
    )
    client = TestClient(TestServer(app), cookie_jar=aiohttp.DummyCookieJar())
    await client.start_server()
    try:
        yield client
    finally:
        await client.close()


def _auth(sessions: SessionManager) -> tuple[dict[str, str], str]:
    token, session = sessions.create()
    return {"Cookie": f"{COOKIE_NAME}={token}"}, session.csrf


def _assert_headers(resp: aiohttp.ClientResponse) -> None:
    for name, value in HEADERS.items():
        assert resp.headers.get(name) == value, (name, resp.status)


ROUTES = [
    ("GET", "/"),
    ("GET", "/admins/remove?id=1"),
    ("GET", "/admins/remove"),
    ("GET", "/does-not-exist"),
    ("POST", "/"),
    ("POST", "/admins/add"),
    ("POST", "/admins/remove"),
    ("POST", "/logout"),
    ("PUT", "/admins/add"),
    ("DELETE", "/"),
]


@pytest.mark.parametrize("method,path", ROUTES)
async def test_unauthenticated_matrix_redirects_to_login(method, path) -> None:
    service = FakeService()
    async with make_client(service) as client:
        resp = await client.request(
            method, path, data={"id": str(ADDED), "csrf": "x"}, allow_redirects=False
        )
        assert resp.status == 303
        assert resp.headers["Location"] == "/login"
        _assert_headers(resp)
    assert service.calls == []


@pytest.mark.parametrize("method,path", [("GET", "/"), ("POST", "/admins/remove")])
async def test_tampered_cookie_rejected(method, path) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    token, session = sessions.create()
    forged = SessionManager(secret=b"z" * 32).create()[0]
    service = FakeService()
    async with make_client(service, sessions) as client:
        for bad in (token[:-2] + ("AA" if token[-2:] != "AA" else "BB"), forged, "x.y", ""):
            resp = await client.request(
                method,
                path,
                headers={"Cookie": f"{COOKIE_NAME}={bad}"},
                data={"id": str(ADDED), "csrf": session.csrf},
                allow_redirects=False,
            )
            assert resp.status == 303 and resp.headers["Location"] == "/login"
    assert service.mutating_calls() == []
    assert ADDED in service.added


async def test_expired_cookie_rejected() -> None:
    clock = Clock()
    sessions = SessionManager(secret=b"k" * 32, clock=clock)
    headers, _ = _auth(sessions)
    async with make_client(sessions=sessions) as client:
        assert (await client.get("/", headers=headers, allow_redirects=False)).status == 200
        clock.now += SESSION_LIFETIME_SECONDS + 1
        resp = await client.get("/", headers=headers, allow_redirects=False)
        assert resp.status == 303 and resp.headers["Location"] == "/login"


async def test_login_page() -> None:
    async with make_client() as client:
        resp = await client.get("/login")
        assert resp.status == 200
        assert resp.headers["Content-Type"].startswith("text/html")
        assert 'name="password"' in await resp.text()
        _assert_headers(resp)


async def test_login_page_with_session_goes_to_dashboard() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(sessions=sessions) as client:
        resp = await client.get("/login", headers=headers, allow_redirects=False)
        assert resp.status == 303 and resp.headers["Location"] == "/"


async def test_login_wrong_password() -> None:
    async with make_client() as client:
        resp = await client.post("/login", data={"password": "nope"}, allow_redirects=False)
        assert resp.status == 401
        assert "Wrong password." in await resp.text()
        assert "Set-Cookie" not in resp.headers
        _assert_headers(resp)


async def test_login_correct_password_sets_cookie() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    async with make_client(sessions=sessions) as client:
        resp = await client.post("/login", data={"password": PASSWORD}, allow_redirects=False)
        assert resp.status == 303 and resp.headers["Location"] == "/"
        cookie = resp.headers["Set-Cookie"]
        assert cookie.startswith(f"{COOKIE_NAME}=")
        assert "HttpOnly" in cookie
        assert "SameSite=Strict" in cookie
        assert "Path=/" in cookie
        assert f"Max-Age={SESSION_LIFETIME_SECONDS}" in cookie
        _assert_headers(resp)
        token = resp.cookies[COOKIE_NAME].value
        assert sessions.verify(token) is not None
        ok = await client.get("/", headers={"Cookie": f"{COOKIE_NAME}={token}"})
        assert ok.status == 200


async def test_throttle_blocks_then_correct_password_refused() -> None:
    async with make_client(throttle=LoginThrottle(clock=Clock())) as client:
        for _ in range(5):
            resp = await client.post("/login", data={"password": "bad"})
            assert resp.status == 401
        resp = await client.post("/login", data={"password": PASSWORD}, allow_redirects=False)
        assert resp.status == 429
        assert "Too many attempts. Try again in 5 minutes." in await resp.text()
        assert "Set-Cookie" not in resp.headers
        _assert_headers(resp)


async def test_throttle_ignores_x_forwarded_for() -> None:
    async with make_client(throttle=LoginThrottle(clock=Clock())) as client:
        for i in range(5):
            resp = await client.post(
                "/login", data={"password": "bad"}, headers={"X-Forwarded-For": f"10.0.0.{i}"}
            )
            assert resp.status == 401
        resp = await client.post(
            "/login",
            data={"password": PASSWORD},
            headers={"X-Forwarded-For": "10.9.9.9"},
            allow_redirects=False,
        )
        assert resp.status == 429


async def test_success_resets_throttle() -> None:
    async with make_client(throttle=LoginThrottle(clock=Clock())) as client:
        for _ in range(4):
            await client.post("/login", data={"password": "bad"})
        ok = await client.post("/login", data={"password": PASSWORD}, allow_redirects=False)
        assert ok.status == 303
        for _ in range(4):
            assert (await client.post("/login", data={"password": "bad"})).status == 401


@pytest.mark.parametrize(
    "data",
    [None, {"password": "x", "other": "y"}],
)
async def test_login_missing_field_is_400(data) -> None:
    async with make_client() as client:
        body = None if data is None else {k: v for k, v in data.items() if k != "password"}
        resp = await client.post("/login", data=body)
        assert resp.status == 400
        _assert_headers(resp)


async def test_login_wrong_content_types() -> None:
    async with make_client() as client:
        resp = await client.post("/login", json={"password": PASSWORD}, allow_redirects=False)
        assert resp.status == 400
        assert "Set-Cookie" not in resp.headers
        resp = await client.post(
            "/login",
            data=b"--zz\r\nbroken",
            headers={"Content-Type": "multipart/form-data; boundary=zz"},
        )
        assert resp.status == 400
        _assert_headers(resp)


@pytest.mark.parametrize("path", ["/admins/add", "/admins/remove", "/logout"])
@pytest.mark.parametrize("csrf", [None, "wrong", ""])
async def test_csrf_required_on_posts(path, csrf) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = FakeService()
    data = {"id": str(ADDED)}
    if csrf is not None:
        data["csrf"] = csrf
    async with make_client(service, sessions) as client:
        resp = await client.post(path, data=data, headers=headers, allow_redirects=False)
        assert resp.status == 403
        assert "Set-Cookie" not in resp.headers
        _assert_headers(resp)
    assert service.calls == []
    assert ADDED in service.added


async def test_csrf_from_other_session_rejected() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    _, other_csrf = _auth(sessions)
    service = FakeService()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/admins/remove", data={"id": str(ADDED), "csrf": other_csrf}, headers=headers
        )
        assert resp.status == 403
    assert service.mutating_calls() == []


async def test_add_calls_service_once_with_raw_field() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = FakeService()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/admins/add", data={"id": " 333 ", "csrf": csrf}, headers=headers,
            allow_redirects=False,
        )
        assert resp.status == 200
        body = await resp.text()
        assert "Added Nova." in body
        assert service.mutating_calls() == [("add_admin", " 333 ")]
        service.add_result = ActionResult(False, XSS_IMG)
        resp = await client.post("/admins/add", data={"id": "1", "csrf": csrf}, headers=headers)
        assert resp.status == 400
        body = await resp.text()
        assert XSS_IMG not in body and html.escape(XSS_IMG, quote=True) in body


async def test_add_missing_field_is_400_without_service_call() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = FakeService()
    async with make_client(service, sessions) as client:
        resp = await client.post("/admins/add", data={"csrf": csrf}, headers=headers)
        assert resp.status == 400
        resp = await client.post("/admins/remove", data={"csrf": csrf}, headers=headers)
        assert resp.status == 400
    assert service.mutating_calls() == []


async def test_remove_calls_service_once() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = FakeService()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/admins/remove", data={"id": str(ADDED), "csrf": csrf}, headers=headers
        )
        assert resp.status == 200
        body = await resp.text()
        assert "Removed Luna." in body
    assert service.mutating_calls() == [("remove_admin", str(ADDED))]


async def test_crafted_remove_of_owner_refused() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = FakeService()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/admins/remove", data={"id": str(OWNER), "csrf": csrf}, headers=headers
        )
        assert resp.status == 400
        body = await resp.text()
        assert "Owners can only be changed with ADMIN_USER_IDS." in body


async def test_confirm_page_for_added_admin() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = FakeService()
    async with make_client(service, sessions) as client:
        resp = await client.get(f"/admins/remove?id={ADDED}", headers=headers)
        assert resp.status == 200
        body = await resp.text()
        assert "Remove Luna?" in body
        assert f'name="csrf" value="{csrf}"' in body
        assert f'name="id" value="{ADDED}"' in body
        _assert_headers(resp)
    assert service.mutating_calls() == []


@pytest.mark.parametrize(
    "query,message",
    [
        (f"?id={OWNER}", "Owners can only be changed with ADMIN_USER_IDS."),
        ("?id=333333333333333333", "This person is not an added admin."),
        ("?id=abc", "This person is not an added admin."),
        ("", "This person is not an added admin."),
    ],
)
async def test_confirm_page_refuses_owner_and_unknown(query, message) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = FakeService()
    async with make_client(service, sessions) as client:
        resp = await client.get(f"/admins/remove{query}", headers=headers)
        assert resp.status == 400
        body = await resp.text()
        assert message in body
        assert 'action="/admins/remove"' not in body
    assert service.mutating_calls() == []


async def test_confirm_and_dashboard_escape_names() -> None:
    for name in (XSS_SCRIPT, XSS_IMG):
        sessions = SessionManager(secret=b"k" * 32)
        headers, _ = _auth(sessions)
        async with make_client(FakeService(added_name=name), sessions) as client:
            for path in (f"/admins/remove?id={ADDED}",):
                body = await (await client.get(path, headers=headers)).text()
                assert name not in body
                assert html.escape(name, quote=True) in body


async def test_logout_clears_cookie() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    async with make_client(sessions=sessions) as client:
        resp = await client.post(
            "/logout", data={"csrf": csrf}, headers=headers, allow_redirects=False
        )
        assert resp.status == 303 and resp.headers["Location"] == "/login"
        cookie = resp.headers["Set-Cookie"]
        assert cookie.startswith(f'{COOKIE_NAME}=""') or cookie.startswith(f"{COOKIE_NAME}=;")
        assert "Max-Age=0" in cookie and "Path=/" in cookie
        _assert_headers(resp)


async def test_unknown_path_404_with_headers() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(sessions=sessions) as client:
        resp = await client.get("/nope", headers=headers)
        assert resp.status == 404
        assert "<script" not in (await resp.text()).replace(SHARED_TAG, "")
        _assert_headers(resp)
        resp = await client.get("/logout", headers=headers)
        assert resp.status == 405
        _assert_headers(resp)


async def test_server_error_has_headers_and_plain_page() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = FakeService()
    service.fail_list = True
    async with make_client(service, sessions) as client:
        resp = await client.get("/", headers=headers)
        assert resp.status == 500
        assert "boom" not in await resp.text()
        _assert_headers(resp)


async def test_oversized_bodies_rejected() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = FakeService()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/admins/add", data={"id": "1" * 5000, "csrf": csrf}, headers=headers
        )
        assert resp.status == 413
        _assert_headers(resp)
        resp = await client.post("/login", data={"password": "x" * 5000})
        assert resp.status == 413
        _assert_headers(resp)
    assert service.calls == []


async def test_password_never_in_bodies_or_logs(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    bodies: list[str] = []
    throttle = LoginThrottle(clock=Clock())
    async with make_client(throttle=throttle) as client:
        for data in ({"password": PASSWORD + "x"}, {"password": PASSWORD}):
            resp = await client.post("/login", data=data, allow_redirects=False)
            bodies.append(await resp.text())
            bodies.append(str(resp.headers))
        for _ in range(5):
            resp = await client.post("/login", data={"password": PASSWORD[:-1]})
            bodies.append(await resp.text())
        resp = await client.post("/login", data={"password": PASSWORD})
        assert resp.status == 429
        bodies.append(await resp.text())
        resp = await client.post("/login", json={"password": PASSWORD})
        bodies.append(await resp.text())
        bodies.append((await client.get("/login")).headers.get("Set-Cookie", ""))
    for text in bodies:
        assert PASSWORD[:-1] not in text
    assert PASSWORD[:-1] not in caplog.text
    for record in caplog.records:
        assert PASSWORD[:-1] not in record.getMessage()
        assert PASSWORD[:-1] not in str(record.args)


async def _raw_login_headers(host: str, port: int, body: bytes):
    reader, writer = await asyncio.open_connection(host, port)
    writer.write(
        b"POST /login HTTP/1.1\r\nHost: x\r\n"
        b"Content-Type: application/x-www-form-urlencoded\r\n"
        + f"Content-Length: {len(body)}\r\n".encode()
        + b"Connection: close\r\n\r\n"
    )
    await writer.drain()
    return reader, writer


async def _send_body(conn, body: bytes) -> bytes:
    reader, writer = conn
    writer.write(body)
    await writer.drain()
    data = await reader.read()
    writer.close()
    return data


async def test_parallel_logins_cannot_bypass_throttle(monkeypatch) -> None:
    evaluated: list[bool] = []
    real_check = web_app.check_password

    def counting_check(given: str, expected: str) -> bool:
        result = real_check(given, expected)
        evaluated.append(result)
        return result

    monkeypatch.setattr(web_app, "check_password", counting_check)
    wrong = b"password=wrong"
    right = f"password={PASSWORD}".encode()
    async with make_client(throttle=LoginThrottle(clock=Clock())) as client:
        host, port = str(client.host), int(client.port or 0)
        wrong_conns = [await _raw_login_headers(host, port, wrong) for _ in range(30)]
        right_conn = await _raw_login_headers(host, port, right)
        await asyncio.sleep(0.2)  # every handler is now waiting for its body
        answers = await asyncio.gather(*(_send_body(c, wrong) for c in wrong_conns))
        final = await _send_body(right_conn, right)
    statuses = [a.split(b" ", 2)[1] for a in answers]
    assert statuses.count(b"401") == 5
    assert statuses.count(b"429") == 25
    assert final.split(b" ", 2)[1] == b"429"
    assert b"Set-Cookie" not in final and COOKIE_NAME.encode() not in final
    assert evaluated.count(False) <= 5
    assert True not in evaluated


async def test_blocked_login_also_waits(monkeypatch) -> None:
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(web_app.asyncio, "sleep", fake_sleep)
    app = create_app(
        FakeService(), PASSWORD, throttle=LoginThrottle(clock=Clock()), fail_delay=0.25
    )
    async with TestClient(TestServer(app), cookie_jar=aiohttp.DummyCookieJar()) as client:
        for _ in range(5):
            assert (await client.post("/login", data={"password": "bad"})).status == 401
        assert delays == [0.25] * 5
        resp = await client.post("/login", data={"password": PASSWORD})
        assert resp.status == 429
        assert delays == [0.25] * 6


# --- data and backup, Notion sync (Task 17) ---

import datetime  # noqa: E402

from bot.db.issues import IssueRow  # noqa: E402
from bot.db.outbox import OutboxStats  # noqa: E402
from bot.web.service import SyncStatus  # noqa: E402

NOW = datetime.datetime(2026, 11, 20, 12, 0, tzinfo=datetime.UTC)


def _issue(issue_id=7, kind="conflict", summary="Moon changed"):
    return IssueRow(
        id=issue_id, kind=kind, entity="dj", entity_key="42", summary=summary,
        pg_payload={"dj_name": "Moon"}, notion_payload={"dj_name": "Moon2"},
        created_at=NOW, resolved_at=None, resolution=None,
    )


class SyncFakeService(FakeService):
    def __init__(self, enabled: bool = True) -> None:
        super().__init__()
        self.enabled = enabled
        self.issues = [_issue(), _issue(8, "warning", "Event deleted in Notion")]
        self.problem: str | None = None
        self.can_retry = False
        self.uploads: list[bytes] = []

    async def sync_status(self):
        return SyncStatus(
            enabled=self.enabled, last_run=NOW, last_error=None,
            outbox=OutboxStats(3, NOW, None), issues=self.issues if self.enabled else [],
            problem=self.problem, maintenance=None, can_retry=self.can_retry,
        )

    async def export_backup(self) -> bytes:
        self.calls.append(("export_backup",))
        return b"\x1f\x8bbackup"

    async def import_backup(self, data: bytes):
        self.calls.append(("import_backup", len(data)))
        self.uploads.append(data)
        return ActionResult(True, "The backup was restored.")

    async def rebuild_from_notion(self):
        self.calls.append(("rebuild_from_notion",))
        return ActionResult(True, "Rebuilt.")

    async def resync_all(self):
        self.calls.append(("resync_all",))
        return ActionResult(True, "Queued.")

    async def open_issue(self, raw_id: str):
        return next((i for i in self.issues if str(i.id) == raw_id), None)

    async def resolve_issue(self, raw_id: str, choice: str):
        self.calls.append(("resolve_issue", raw_id, choice))
        return ActionResult(True, "Notion's version is applied.")

    async def retry_import(self):
        self.calls.append(("retry_import",))
        return ActionResult(True, "Imported.")


async def test_export_requires_login() -> None:
    service = SyncFakeService()
    async with make_client(service) as client:
        resp = await client.get("/backup/export", allow_redirects=False)
        assert resp.status == 303
        assert resp.headers["Location"] == "/login"
    assert ("export_backup",) not in service.calls


async def test_export_downloads_file() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = SyncFakeService()
    async with make_client(service, sessions) as client:
        resp = await client.get("/backup/export", headers=headers)
        assert resp.status == 200
        assert await resp.read() == b"\x1f\x8bbackup"
        disposition = resp.headers["Content-Disposition"]
        assert disposition.startswith('attachment; filename="ravebot-')
        assert disposition.endswith('.ravebot.json.gz"')
        _assert_headers(resp)


async def test_import_needs_csrf() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = SyncFakeService()
    async with make_client(service, sessions) as client:
        page = await (await client.get("/backup/import", headers=headers)).text()
        assert 'action="/backup/import"' in page and 'enctype="multipart/form-data"' in page
        form = aiohttp.FormData()
        form.add_field("csrf", "wrong")
        form.add_field("backup", b"data", filename="b.ravebot.json.gz")
        resp = await client.post("/backup/import", headers=headers, data=form)
        assert resp.status == 403
        assert service.uploads == []
        form = aiohttp.FormData()
        form.add_field("csrf", csrf)
        form.add_field("backup", b"data", filename="b.ravebot.json.gz")
        resp = await client.post("/backup/import", headers=headers, data=form)
        assert resp.status == 200
        assert "The backup was restored." in await resp.text()
    assert service.uploads == [b"data"]


async def test_import_without_file_is_refused() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = SyncFakeService()
    async with make_client(service, sessions) as client:
        form = aiohttp.FormData()
        form.add_field("csrf", csrf)
        form.add_field("backup", b"", filename="")
        resp = await client.post("/backup/import", headers=headers, data=form)
        assert resp.status == 400
    assert service.uploads == []


async def test_import_large_file_accepted_other_paths_limited() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = SyncFakeService()
    big = b"x" * (web_app.MAX_UPLOAD + 1024 * 1024)
    assert web_app.MAX_BACKUP == 512 * 1024 * 1024
    async with make_client(service, sessions) as client:
        form = aiohttp.FormData()
        form.add_field("csrf", csrf)
        form.add_field("backup", big, filename="b.ravebot.json.gz")
        resp = await client.post("/backup/import", headers=headers, data=form)
        assert resp.status == 200
        for path in ("/djs/add", "/djs/edit"):
            form = aiohttp.FormData()
            form.add_field("csrf", csrf)
            form.add_field("logo", big, filename="logo.png", content_type="image/png")
            resp = await client.post(path, headers=headers, data=form)
            assert resp.status == 413, path
            _assert_headers(resp)
        resp = await client.post(
            "/admins/add", headers=headers,
            data={"id": "1" * 5000, "csrf": csrf},
        )
        assert resp.status == 413
    assert service.uploads == [big]


async def test_chunked_upload_on_logo_path_limited() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = SyncFakeService()

    async def chunks():
        boundary = b"--B\r\n"
        yield boundary + b'Content-Disposition: form-data; name="csrf"\r\n\r\n' + csrf.encode()
        yield b"\r\n" + boundary
        yield b'Content-Disposition: form-data; name="logo"; filename="a.png"\r\n\r\n'
        for _ in range(8):
            yield b"x" * (1024 * 1024)
        yield b"\r\n--B--\r\n"

    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/djs/add", headers={**headers, "Content-Type": "multipart/form-data; boundary=B"},
            data=chunks(),
        )
        assert resp.status == 413


async def test_notion_card_hidden_when_disabled() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(SyncFakeService(enabled=False), sessions) as client:
        text = await (await client.get("/", headers=headers)).text()
        assert 'href="/data"' in text and 'href="/sync"' not in text
        assert "Notion sync" not in text
    async with make_client(SyncFakeService(enabled=True), sessions) as client:
        text = await (await client.get("/", headers=headers)).text()
        assert 'href="/data"' in text and "Notion sync" in text and 'href="/sync"' in text
        assert 'class="tile"' in text and 'class="msg err"' in text  # open conflict warning


async def test_issue_keep_notion_calls_resolve() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = SyncFakeService()
    async with make_client(service, sessions) as client:
        confirm = await client.get("/sync/issues/7?choice=notion", headers=headers)
        assert confirm.status == 200
        page = await confirm.text()
        assert 'action="/sync/issues/7"' in page and 'value="notion"' in page
        assert "Moon2" in page
        bad = await client.post("/sync/issues/7", headers=headers,
                                data={"csrf": "x", "choice": "notion"})
        assert bad.status == 403
        assert not [c for c in service.calls if c[0] == "resolve_issue"]
        resp = await client.post("/sync/issues/7", headers=headers,
                                 data={"csrf": csrf, "choice": "notion"})
        assert resp.status == 200
        assert "Notion&#x27;s version is applied." in await resp.text()
    assert ("resolve_issue", "7", "notion") in service.calls


async def test_issue_confirm_unknown_or_wrong_choice() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(SyncFakeService(), sessions) as client:
        resp = await client.get("/sync/issues/99?choice=notion", headers=headers)
        assert resp.status == 404
        resp = await client.get("/sync/issues/7?choice=resynced", headers=headers)
        assert resp.status == 400
        resp = await client.get("/sync/issues/7?choice=evil", headers=headers)
        assert resp.status == 400


async def test_rebuild_confirm_page() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = SyncFakeService()
    async with make_client(service, sessions) as client:
        page = await (await client.get("/sync/rebuild", headers=headers)).text()
        assert 'action="/sync/rebuild"' in page and "safety backup" in page
        assert ("rebuild_from_notion",) not in service.calls
        resp = await client.post("/sync/rebuild", headers=headers, data={"csrf": csrf})
        assert resp.status == 200 and "Rebuilt." in await resp.text()
    assert service.calls.count(("rebuild_from_notion",)) == 1


@pytest.mark.parametrize(
    ("path", "call"),
    [("/sync/resync", "resync_all"), ("/sync/retry-import", "retry_import")],
)
async def test_sync_actions_have_confirm_and_need_csrf(path, call) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = SyncFakeService()
    service.problem = "Duplicate title"
    async with make_client(service, sessions) as client:
        page = await (await client.get(path, headers=headers)).text()
        assert f'action="{path}"' in page
        bad = await client.post(path, headers=headers, data={"csrf": "x"})
        assert bad.status == 403
        assert (call,) not in service.calls
        ok = await client.post(path, headers=headers, data={"csrf": csrf})
        assert ok.status == 200
    assert (call,) in service.calls


async def test_sync_pages_hidden_when_notion_disabled() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(SyncFakeService(enabled=False), sessions) as client:
        for path in ("/sync/rebuild", "/sync/resync", "/sync/retry-import",
                     "/sync/issues/7?choice=notion"):
            resp = await client.get(path, headers=headers, allow_redirects=False)
            assert resp.status == 303, path


async def test_retry_button_only_with_sync_problem() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = SyncFakeService()
    async with make_client(service, sessions) as client:
        text = await (await client.get("/", headers=headers)).text()
        assert "Two events named" not in text
        service.problem = "Two events named <b>X</b>"
        service.can_retry = True
        text = await (await client.get("/", headers=headers)).text()
        assert 'class="msg err" href="/sync"' in text and "Two events named" in text
        assert "<b>X</b>" not in text and "&lt;b&gt;X&lt;/b&gt;" in text


async def test_retry_reachable_while_notion_not_connected() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = SyncFakeService(enabled=False)
    service.problem = "The Notion databases are missing"
    async with make_client(service, sessions) as client:
        resp = await client.get("/sync/retry-import", headers=headers, allow_redirects=False)
        assert resp.status == 303
        service.can_retry = True
        text = await (await client.get("/", headers=headers)).text()
        assert 'class="msg err" href="/sync"' in text
        resp = await client.get("/sync/retry-import", headers=headers, allow_redirects=False)
        assert resp.status == 200
        assert "The Notion databases are missing" in await resp.text()
        for path in ("/sync/rebuild", "/sync/resync"):
            resp = await client.get(path, headers=headers, allow_redirects=False)
            assert resp.status == 303, path
        ok = await client.post("/sync/retry-import", headers=headers, data={"csrf": csrf})
        assert ok.status == 200
    assert ("retry_import",) in service.calls


@pytest.mark.parametrize(
    "path", ["/backup/export", "/backup/import", "/sync/rebuild", "/sync/resync",
             "/sync/retry-import", "/sync/issues/7"],
)
async def test_new_routes_redirect_without_login(path) -> None:
    service = SyncFakeService()
    async with make_client(service) as client:
        for method in ("GET", "POST"):
            resp = await client.request(method, path, allow_redirects=False)
            assert resp.status in (303, 405), (method, path)
            if resp.status == 303:
                assert resp.headers["Location"] == "/login"
    assert [c for c in service.calls if c[0] != "server_info"] == []


# --- admins, data and sync pages (admin page reorganisation, Task 3) ---

BACK = '<a class="btn g back" href="/">← Back to the overview</a>'


@pytest.mark.parametrize("path", ["/admins", "/data", "/sync"])
async def test_new_pages_need_a_login(path) -> None:
    async with make_client(SyncFakeService()) as client:
        resp = await client.get(path, allow_redirects=False)
        assert resp.status == 303 and resp.headers["Location"] == "/login"


async def test_admins_page_add_form_before_list() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    async with make_client(SyncFakeService(), sessions) as client:
        resp = await client.get("/admins", headers=headers)
        assert resp.status == 200
        text = await resp.text()
        _assert_headers(resp)
    assert text.count(BACK) == 1
    assert text.index("Add an admin") < text.index('action="/admins/add"')
    assert text.index('action="/admins/add"') < text.index("Admins with bot commands")
    assert "cannot be removed here" in text and "Add admin</button>" in text
    form = text.split('action="/admins/add"')[1].split("</form>")[0]
    # The button shares the row with the ID input (not in its own actions row).
    assert form.index('class="idrow"') < form.index('id="f-id"') < form.index("Add admin</button>")
    assert 'class="actions"' not in form
    assert "Luna" in text and "Boss" in text
    assert f'name="csrf" value="{csrf}"' in text


async def test_admin_actions_show_the_admins_page() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    async with make_client(SyncFakeService(), sessions) as client:
        resp = await client.post("/admins/add", data={"id": "333", "csrf": csrf}, headers=headers)
        text = await resp.text()
        assert "Added Nova." in text and "Admins with bot commands" in text and BACK in text
        resp = await client.post(
            "/admins/remove", data={"id": str(ADDED), "csrf": csrf}, headers=headers
        )
        text = await resp.text()
        assert "Removed Luna." in text and "Admins with bot commands" in text
        resp = await client.get("/admins/remove?id=abc", headers=headers)
        assert resp.status == 400 and "Admins with bot commands" in await resp.text()
        confirm = await (await client.get(f"/admins/remove?id={ADDED + 1}", headers=headers)).text()
        assert "Admins with bot commands" in confirm


async def test_remove_confirm_cancel_goes_to_admins() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(SyncFakeService(), sessions) as client:
        text = await (await client.get(f"/admins/remove?id={ADDED}", headers=headers)).text()
    assert 'class="btn g cancel" href="/admins"' in text


async def test_data_page_cards_and_cancel_links() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    async with make_client(SyncFakeService(enabled=False), sessions) as client:
        resp = await client.get("/data", headers=headers)
        assert resp.status == 200
        text = await resp.text()
        _assert_headers(resp)
        assert text.count(BACK) == 1
        assert 'href="/backup/export"' in text and 'href="/backup/import"' in text
        assert "What a backup holds" in text and "Not in the file" in text
        assert "Restore a backup\u2026" in text
        assert text.index("What a backup holds") < text.index("Download a backup")
        assert text.index("Download a backup") < text.index("Restore a backup")
        restore = await (await client.get("/backup/import", headers=headers)).text()
        assert 'class="btn g cancel" href="/data"' in restore
        form = aiohttp.FormData()
        form.add_field("csrf", csrf)
        form.add_field("backup", b"data", filename="b.ravebot.json.gz")
        done = await (await client.post("/backup/import", headers=headers, data=form)).text()
        assert "The backup was restored." in done and "What a backup holds" in done
        bad = aiohttp.FormData()
        bad.add_field("csrf", csrf)
        bad.add_field("backup", b"", filename="")
        resp = await client.post("/backup/import", headers=headers, data=bad)
        assert resp.status == 400 and "What a backup holds" in await resp.text()


async def test_sync_page_explanation_first_then_card() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    async with make_client(SyncFakeService(), sessions) as client:
        resp = await client.get("/sync", headers=headers)
        assert resp.status == 200
        text = await resp.text()
        _assert_headers(resp)
    assert text.count(BACK) == 1
    assert "What the sync does" in text and "written to Notion in the background" in text
    assert text.index("What the sync does") < text.index("Notion sync</h3>")
    assert 'href="/sync/issues/7?choice=notion"' in text and 'href="/sync/resync"' in text


async def test_sync_actions_land_on_the_sync_page() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = SyncFakeService()
    async with make_client(service, sessions) as client:
        for path, data in (
            ("/sync/issues/7", {"csrf": csrf, "choice": "notion"}),
            ("/sync/resync", {"csrf": csrf}),
            ("/sync/rebuild", {"csrf": csrf}),
            ("/sync/retry-import", {"csrf": csrf}),
        ):
            text = await (await client.post(path, headers=headers, data=data)).text()
            assert "What the sync does" in text, path
        bad = await client.get("/sync/issues/99?choice=notion", headers=headers)
        assert bad.status == 404 and "What the sync does" in await bad.text()
        for path in ("/sync/rebuild", "/sync/resync", "/sync/issues/7?choice=notion"):
            confirm = await (await client.get(path, headers=headers)).text()
            assert 'class="btn g cancel" href="/sync"' in confirm, path
        service.problem = "x"
        service.can_retry = True
        confirm = await (await client.get("/sync/retry-import", headers=headers)).text()
        assert 'class="btn g cancel" href="/sync"' in confirm
    async with make_client(SyncFakeService(enabled=False), sessions) as client:
        for path in ("/sync/rebuild", "/sync/resync", "/sync/retry-import"):
            resp = await client.get(path, headers=headers, allow_redirects=False)
            assert resp.status == 303 and resp.headers["Location"] == "/sync", path


async def test_sync_page_renders_without_notion_and_offers_retry() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = SyncFakeService(enabled=False)
    async with make_client(service, sessions) as client:
        resp = await client.get("/sync", headers=headers, allow_redirects=False)
        assert resp.status == 200
        text = await resp.text()
        assert "What the sync does" in text and "not set up" in text
        assert "/sync/retry-import" not in text and "/sync/resync" not in text
        service.problem = "The Notion databases are missing"
        service.can_retry = True
        text = await (await client.get("/sync", headers=headers)).text()
        assert 'href="/sync/retry-import"' in text and "The Notion databases are missing" in text
        assert 'href="/sync/resync"' not in text


async def test_notion_recreate_lands_on_sync() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)

    class Recreate(SyncFakeService):
        async def recreate_notion(self):
            return ActionResult(True, "Created.")

        def notion_problem(self):
            return "missing"

    async with make_client(Recreate(), sessions) as client:
        page = await (await client.get("/notion/recreate", headers=headers)).text()
        assert 'class="btn g cancel" href="/sync"' in page
        text = await (await client.post("/notion/recreate", headers=headers,
                                        data={"csrf": csrf})).text()
        assert "Created." in text and "What the sync does" in text
    async with make_client(SyncFakeService(), sessions) as client:
        resp = await client.get("/notion/recreate", headers=headers, allow_redirects=False)
        assert resp.status == 303 and resp.headers["Location"] == "/sync"


# --- the shared page script (Task 6) -----------------------------------------------------


async def test_forms_script_needs_a_login_and_is_javascript() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(sessions=sessions) as client:
        anon = await client.get("/static/admin-forms.js", allow_redirects=False)
        resp = await client.get("/static/admin-forms.js", headers=headers)
        text = await resp.text()
        admins = await (await client.get("/admins", headers=headers)).text()
    assert anon.status == 303 and anon.headers["Location"] == "/login"
    assert resp.status == 200 and resp.content_type == "text/javascript"
    _assert_headers(resp)
    assert "data-check" in text or "dataset.check" in text
    assert '<script src="/static/admin-forms.js" defer></script>' in admins


async def test_login_script_is_public_and_only_the_password_toggle() -> None:
    async with make_client() as client:
        resp = await client.get("/static/login.js", allow_redirects=False)
        text = await resp.text()
        page = await (await client.get("/login")).text()
        post = await client.post("/static/login.js", allow_redirects=False)
    assert resp.status == 200 and resp.content_type == "text/javascript"
    _assert_headers(resp)
    assert "data-reveal" in text or "dataset.reveal" in text
    assert "fetch(" not in text
    assert '<script src="/static/login.js" defer></script>' in page
    assert post.status in (303, 405)


async def test_tab_icon_is_the_placeholder_without_a_server_icon() -> None:
    async with make_client() as client:
        resp = await client.get("/icon", allow_redirects=False)
        body = await resp.read()
        page = await (await client.get("/login")).text()
    assert resp.status == 200 and resp.content_type == "image/png"
    assert body.startswith(b"\x89PNG")
    assert '<link rel="icon" href="/icon">' in page


async def test_tab_icon_redirects_to_the_server_icon() -> None:
    service = FakeService()
    service.server_info = lambda: ServerInfo(
        1, "Rave Galaxy", "https://cdn.discordapp.com/icons/1/abc.png?size=1024"
    )
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(service=service, sessions=sessions) as client:
        resp = await client.get("/icon", headers=headers, allow_redirects=False)
        anon = await client.get("/icon", allow_redirects=False)
    assert resp.status == 302
    assert resp.headers["Location"] == "https://cdn.discordapp.com/icons/1/abc.png?size=64"
    # Not logged in: only the placeholder, no CDN URL (it holds the server ID).
    assert anon.status == 200 and anon.content_type == "image/png"


async def test_tab_icon_ignores_a_server_icon_outside_the_discord_cdn() -> None:
    service = FakeService()
    service.server_info = lambda: ServerInfo(
        1, "Rave Galaxy", "https://cdn.discordapp.com.evil.example/icons/1/abc.png"
    )
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(service=service, sessions=sessions) as client:
        resp = await client.get("/icon", headers=headers, allow_redirects=False)
    assert resp.status == 200 and resp.content_type == "image/png"


async def test_every_sub_page_has_the_top_bar_and_back_link() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(SyncFakeService(), sessions) as client:
        for path in ("/admins", "/data", "/sync", "/schedule", "/booking-rules",
                     "/announcements", "/poster", "/djs"):
            resp = await client.get(path, headers=headers)
            if resp.status != 200:  # the fake service has no schedule/poster data
                continue
            text = await resp.text()
            assert BACK in text and 'action="/logout"' in text, path
            assert '<a class="btn g" href="/">Back</a>' not in text, path
            # The bottom Back button goes where the top link goes, as the last thing.
            bottom = '<div class="backbar"><a class="btn g" href="/">\u2190 Back</a></div>'
            assert text.endswith(bottom + "</main></body></html>"), path


async def test_sync_page_says_when_the_status_cannot_be_read() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)

    class Broken(SyncFakeService):
        async def sync_status(self):
            raise RuntimeError("boom")

    async with make_client(Broken(), sessions) as client:
        text = await (await client.get("/sync", headers=headers)).text()
    assert "could not be read" in text and "not set up" not in text
