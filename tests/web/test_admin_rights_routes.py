"""Admin page: per-admin rights, the default rights tile and "Use defaults".

The routes run against the real AdminPageService and AdminRegistry; only the database
functions of the registry are replaced by an in-memory store.
"""
import html
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.context import BotContext
from bot.services import admin_registry as registry_mod
from bot.services.admin_registry import AdminRegistry
from bot.services.admin_rights import GROUPS, RIGHT_KEYS, RIGHTS, rights_version
from bot.web.service import AdminPageService
from tests.web.test_app import SHARED_TAG, XSS_IMG, XSS_SCRIPT, _auth, make_client

OWNER = 111111111111111111
ADDED = 222222222222222222
OTHER = 333333333333333333
STALE = "The page is out of date, reload it"
GONE = "That admin was removed"
STATIC = Path(__file__).resolve().parents[2] / "bot" / "web" / "static"
SCRIPTS = {
    "admin-forms.js", "discord-events.js", "dj-form.js", "events.js", "history.js", "login.js",
    "poster-editor.js",
}


class Store:
    """The admin and rights tables in memory, with the registry's database functions."""

    def __init__(self) -> None:
        self.admins = {ADDED}
        self.defaults = dict.fromkeys(RIGHT_KEYS, True)
        self.custom: dict[int, dict[str, bool]] = {}
        self.writes: list[tuple] = []
        self.fail_load = False

    async def list_web_admins(self, db):  # noqa: ANN001, ANN201
        return sorted(self.admins)

    async def load_defaults(self, db):  # noqa: ANN001, ANN201
        if self.fail_load:
            raise RuntimeError("db down")
        return dict(self.defaults)

    async def load_custom(self, db):  # noqa: ANN001, ANN201
        return {u: dict(v) for u, v in self.custom.items()}

    async def save_defaults(self, db, values):  # noqa: ANN001, ANN201
        self.writes.append(("defaults", dict(values)))
        self.defaults = dict(values)

    async def save_custom(self, db, user_id, values):  # noqa: ANN001, ANN201
        if user_id not in self.admins:
            return False
        self.writes.append(("custom", user_id, dict(values)))
        self.custom[user_id] = dict(values)
        return True

    async def remove_web_admin(self, db, user_id):  # noqa: ANN001, ANN201
        self.admins.discard(user_id)
        self.custom.pop(user_id, None)  # the foreign key cascades
        return True

    async def clear_custom(self, db, user_id):  # noqa: ANN001, ANN201
        self.writes.append(("clear", user_id))
        self.custom.pop(user_id, None)


def _bot(names: dict[int, str]):  # noqa: ANN202
    guild = MagicMock()
    guild.id = 1
    guild.get_member = MagicMock(
        side_effect=lambda uid: SimpleNamespace(
            id=uid, display_name=names.get(uid, "Someone"), display_avatar=None
        )
    )
    bot = MagicMock()
    bot.guilds = [guild]
    return bot


class Env:
    def __init__(self, store: Store, name: str = "Luna") -> None:
        self.store = store
        self.registry = AdminRegistry(frozenset({OWNER}), object())
        self.ctx = BotContext(config=MagicMock(), db=object(), admins=self.registry)
        self.log = MagicMock()
        for method in (
            "log_admin_rights_saved", "log_admin_rights_reset", "log_default_rights_saved"
        ):
            setattr(self.log, method, AsyncMock())
        self.ctx.log_service = self.log
        self.service = AdminPageService(self.ctx, _bot({OWNER: "Boss", ADDED: name}))


@pytest.fixture
def store(monkeypatch) -> Store:  # noqa: ANN001
    s = Store()
    for name in (
        "list_web_admins", "load_defaults", "load_custom", "save_defaults", "save_custom",
        "clear_custom", "remove_web_admin",
    ):
        monkeypatch.setattr(registry_mod, name, getattr(s, name))
    return s


@pytest.fixture
def active():  # noqa: ANN201
    with patch(
        "bot.services.admin_management.bot_is_active", AsyncMock(return_value=True)
    ) as mock:
        yield mock


async def _env(store: Store, name: str = "Luna") -> Env:
    env = Env(store, name)
    await env.registry.load()
    return env


def _client(env: Env):  # noqa: ANN202
    from bot.web.auth import SessionManager

    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    return make_client(env.service, sessions), headers, csrf


def _form(csrf: str, keys, **extra) -> list[tuple[str, str]]:  # noqa: ANN001
    fields = [("csrf", csrf), ("version", extra.pop("version", rights_version()))]
    fields += [("right", key) for key in keys]
    fields += [(k, v) for k, v in extra.items()]
    return fields


def _switch(page: str, key: str) -> str:
    """The <input> tag of the switch for `key`."""
    found = re.findall(
        r'<input type="checkbox" role="switch" name="right" value="'
        + re.escape(html.escape(key, quote=True))
        + r'"[^>]*>',
        page,
    )
    assert len(found) == 1, (key, found)
    return found[0]


def _row_of(page: str, key: str) -> str:
    """The whole switch row of `key` (from its switch to the end of the row)."""
    tag = _switch(page, key)
    start = page.index(tag)
    return page[start: page.index("</div>", start)]


# --- the admin list --------------------------------------------------------------------


async def test_admin_list_has_an_edit_link_for_added_admins_only(store) -> None:  # noqa: ANN001
    env = await _env(store)
    client_cm, headers, _ = _client(env)
    async with client_cm as client:
        page = await (await client.get("/admins", headers=headers)).text()
    assert f'href="/admins/rights?id={ADDED}"' in page
    assert f"/admins/rights?id={OWNER}" not in page
    assert "Uses defaults" in page
    assert "Admins can use the bot's admin commands switched on for them in Discord" in page
    assert "log in here" not in page
    assert "password gives full control of this page, including changing rights" in page


async def test_admin_list_tags_an_admin_with_custom_rights(store) -> None:  # noqa: ANN001
    store.custom[ADDED] = dict.fromkeys(RIGHT_KEYS, False)
    env = await _env(store)
    client_cm, headers, _ = _client(env)
    async with client_cm as client:
        page = await (await client.get("/admins", headers=headers)).text()
    row = page[page.index(f'href="/admins/rights?id={ADDED}"') - 600:]
    assert ">Custom<" in row
    assert "Uses defaults" not in page.split('id="defaults"')[0]


# --- the edit page ---------------------------------------------------------------------


@pytest.mark.parametrize("right", RIGHTS, ids=[r.key for r in RIGHTS])
async def test_the_edit_page_shows_a_switch_for_every_right(store, right) -> None:  # noqa: ANN001
    values = dict.fromkeys(RIGHT_KEYS, True)
    values[right.key] = False
    store.custom[ADDED] = values
    env = await _env(store)
    client_cm, headers, _ = _client(env)
    async with client_cm as client:
        resp = await client.get(f"/admins/rights?id={ADDED}", headers=headers)
        page = await resp.text()
    assert resp.status == 200
    assert " checked" not in _switch(page, right.key)
    assert html.escape(right.label, quote=True) in page
    other = next(r for r in RIGHTS if r.key != right.key)
    assert " checked" in _switch(page, other.key)


async def test_the_edit_page_follows_the_defaults_without_a_custom_set(store) -> None:  # noqa: ANN001
    store.defaults["dj add"] = False
    env = await _env(store)
    client_cm, headers, _ = _client(env)
    async with client_cm as client:
        page = await (await client.get(f"/admins/rights?id={ADDED}", headers=headers)).text()
    assert " checked" not in _switch(page, "dj add")
    assert " checked" in _switch(page, "dj edit")
    assert "Uses defaults" in page
    assert 'data-tag="custom"' not in page


async def test_the_edit_page_marks_differences_sensitive_and_new_rights(store) -> None:  # noqa: ANN001
    del store.defaults["poster show"]
    values = dict.fromkeys(RIGHT_KEYS, True)
    values["dj add"] = False
    store.custom[ADDED] = values
    env = await _env(store)
    client_cm, headers, _ = _client(env)
    async with client_cm as client:
        page = await (await client.get(f"/admins/rights?id={ADDED}", headers=headers)).text()
    assert 'data-tag="custom"' in _row_of(page, "dj add")
    assert 'data-tag="custom"' not in _row_of(page, "dj edit")
    # no stored default: off by default, so an allowed custom value differs too
    assert 'data-tag="new"' in _row_of(page, "poster show")
    assert 'data-tag="new"' not in _row_of(page, "poster enable")
    for right in RIGHTS:
        row = _row_of(page, right.key)
        assert ('data-tag="sensitive"' in row) == right.sensitive, right.key
        if right.includes:
            assert html.escape(right.includes, quote=True) in row
    assert ">Custom<" in page


async def test_the_edit_page_has_group_shortcuts_hidden_until_the_script_runs(store) -> None:  # noqa: ANN001
    env = await _env(store)
    client_cm, headers, _ = _client(env)
    async with client_cm as client:
        page = await (await client.get(f"/admins/rights?id={ADDED}", headers=headers)).text()
    for group, _rights in GROUPS:
        assert f"<legend>{html.escape(group)}</legend>" in page
    on = re.findall(r'<button type="button"[^>]*data-rights-all="on"[^>]*>', page)
    off = re.findall(r'<button type="button"[^>]*data-rights-all="off"[^>]*>', page)
    assert len(on) == len(off) == len(GROUPS)
    assert all(" hidden" in tag for tag in on + off)
    assert 'action="/admins/rights/reset"' in page
    assert f'name="version" value="{rights_version()}"' in page
    script = (STATIC / "admin-forms.js").read_text(encoding="utf-8")
    assert "data-rights-all" in script


@pytest.mark.parametrize(
    "query", [f"id={OTHER}", f"id={OWNER}", "id=abc", "", "id=" + "<script>"]
)
async def test_the_edit_page_refuses_owners_and_unknown_ids(store, query) -> None:  # noqa: ANN001
    env = await _env(store)
    client_cm, headers, _ = _client(env)
    async with client_cm as client:
        resp = await client.get(f"/admins/rights?{query}", headers=headers)
        page = await resp.text()
    assert resp.status == 400
    assert 'name="right"' not in page.split('id="defaults"')[0]
    assert "<script>" not in page.replace(SHARED_TAG, "")
    expected = "Owners can only be changed" if str(OWNER) in query else "not an added admin"
    assert expected in page


async def test_the_edit_page_escapes_the_admin_name(store) -> None:  # noqa: ANN001
    for hostile in (XSS_SCRIPT, XSS_IMG):
        env = await _env(store, hostile)
        client_cm, headers, _ = _client(env)
        async with client_cm as client:
            page = await (
                await client.get(f"/admins/rights?id={ADDED}", headers=headers)
            ).text()
        assert hostile not in page
        assert html.escape(hostile, quote=True) in page


async def test_no_inline_script_and_no_new_script_file(store) -> None:  # noqa: ANN001
    env = await _env(store)
    client_cm, headers, _ = _client(env)
    async with client_cm as client:
        for path in (f"/admins/rights?id={ADDED}", "/admins"):
            page = await (await client.get(path, headers=headers)).text()
            assert re.findall(r"<script[^>]*>", page) == [SHARED_TAG.removesuffix("</script>")]
            assert not re.search(r"\son[a-z]+=", page)
    assert {p.name for p in STATIC.glob("*.js")} == SCRIPTS


# --- saving one admin's rights ---------------------------------------------------------


async def test_saving_stores_the_full_explicit_set(store, active) -> None:  # noqa: ANN001
    env = await _env(store)
    keys = ["setup", "dj add", "not a right", "button:poster-review"]
    client_cm, headers, csrf = _client(env)
    async with client_cm as client:
        resp = await client.post(
            "/admins/rights", data=_form(csrf, keys, id=str(ADDED)), headers=headers,
            allow_redirects=False,
        )
        assert resp.status == 303
        assert resp.headers["Location"] == f"/admins/rights?id={ADDED}&done=saved"
        page = await (await client.get(resp.headers["Location"], headers=headers)).text()
    expected = {key: key in {"setup", "dj add", "button:poster-review"} for key in RIGHT_KEYS}
    assert store.custom[ADDED] == expected
    assert set(store.custom[ADDED]) == RIGHT_KEYS
    assert env.registry.custom(ADDED) == expected
    assert env.registry.can(ADDED, "dj add") and not env.registry.can(ADDED, "dj edit")
    assert "The rights are saved." in page
    assert ">Custom<" in page
    env.log.log_admin_rights_saved.assert_awaited_once_with(
        "Luna", ADDED, 3, len(RIGHTS), "the admin page"
    )


async def test_saving_nothing_switches_everything_off(store, active) -> None:  # noqa: ANN001
    env = await _env(store)
    client_cm, headers, csrf = _client(env)
    async with client_cm as client:
        resp = await client.post(
            "/admins/rights", data=_form(csrf, [], id=str(ADDED)), headers=headers,
            allow_redirects=False,
        )
    assert resp.status == 303
    assert store.custom[ADDED] == dict.fromkeys(RIGHT_KEYS, False)


@pytest.mark.parametrize("version", ["", "0000000000000000", rights_version() + "x"])
async def test_a_stale_form_is_refused_and_stores_nothing(store, active, version) -> None:  # noqa: ANN001
    env = await _env(store)
    client_cm, headers, csrf = _client(env)
    async with client_cm as client:
        resp = await client.post(
            "/admins/rights", data=_form(csrf, ["setup"], id=str(ADDED), version=version),
            headers=headers,
        )
        page = await resp.text()
        resp2 = await client.post(
            "/admins/rights/defaults", data=_form(csrf, ["setup"], version=version),
            headers=headers,
        )
        page2 = await resp2.text()
    assert resp.status == resp2.status == 400
    assert STALE in page and STALE in page2
    assert store.writes == []
    assert env.registry.custom(ADDED) is None
    env.log.log_admin_rights_saved.assert_not_awaited()
    env.log.log_default_rights_saved.assert_not_awaited()


async def test_saving_for_an_admin_removed_meanwhile_writes_nothing(store, active) -> None:  # noqa: ANN001
    env = await _env(store)
    client_cm, headers, csrf = _client(env)
    async with client_cm as client:
        # removed in the database (another process) after the page was opened
        store.admins.discard(ADDED)
        resp = await client.post(
            "/admins/rights", data=_form(csrf, ["setup"], id=str(ADDED)), headers=headers
        )
        page = await resp.text()
        assert resp.status == 400 and GONE in page
        # removed through the registry (Discord or another tab)
        store.admins.add(ADDED)
        assert await env.registry.remove(ADDED)
        resp = await client.post(
            "/admins/rights", data=_form(csrf, ["setup"], id=str(ADDED)), headers=headers
        )
        assert resp.status == 400 and GONE in await resp.text()
    assert store.writes == []
    assert ADDED not in store.custom
    env.log.log_admin_rights_saved.assert_not_awaited()


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (str(OWNER), "Owners can only be changed"),
        (str(OTHER), GONE),
        ("abc", "17 to 20 digits"),
        ("", "17 to 20 digits"),
    ],
)
async def test_saving_refuses_owners_and_unknown_ids(store, active, raw, text) -> None:  # noqa: ANN001
    env = await _env(store)
    client_cm, headers, csrf = _client(env)
    async with client_cm as client:
        for path in ("/admins/rights", "/admins/rights/reset"):
            resp = await client.post(path, data=_form(csrf, ["setup"], id=raw), headers=headers)
            assert resp.status == 400
            assert text in await resp.text()
    assert store.writes == []


# --- "Use defaults" ----------------------------------------------------------------------


async def test_use_defaults_clears_the_custom_set(store, active) -> None:  # noqa: ANN001
    store.custom[ADDED] = dict.fromkeys(RIGHT_KEYS, False)
    env = await _env(store)
    assert not env.registry.can(ADDED, "setup")
    client_cm, headers, csrf = _client(env)
    async with client_cm as client:
        resp = await client.post(
            "/admins/rights/reset", data={"csrf": csrf, "id": str(ADDED)}, headers=headers,
            allow_redirects=False,
        )
        assert resp.status == 303
        assert resp.headers["Location"] == f"/admins/rights?id={ADDED}&done=reset"
        page = await (await client.get(resp.headers["Location"], headers=headers)).text()
    assert ADDED not in store.custom
    assert env.registry.custom(ADDED) is None
    assert env.registry.can(ADDED, "setup")
    assert "Uses defaults" in page
    assert "uses the default rights again" in page
    env.log.log_admin_rights_reset.assert_awaited_once_with("Luna", ADDED, "the admin page")


# --- the defaults tile -----------------------------------------------------------------


async def test_the_defaults_tile_is_at_the_bottom_with_every_right(store) -> None:  # noqa: ANN001
    store.defaults["dj add"] = False
    del store.defaults["poster show"]
    env = await _env(store)
    client_cm, headers, _ = _client(env)
    async with client_cm as client:
        page = await (await client.get("/admins", headers=headers)).text()
    tile = page[page.index('id="defaults"'):]
    assert page.index("Add an admin") < page.index('id="defaults"')
    assert page.index(f"/admins/rights?id={ADDED}") < page.index('id="defaults"')
    assert 'action="/admins/rights/defaults"' in tile
    assert f'name="version" value="{rights_version()}"' in tile
    for right in RIGHTS:
        _switch(tile, right.key)
    assert " checked" not in _switch(tile, "dj add")
    assert " checked" in _switch(tile, "dj edit")
    assert 'data-tag="new"' in _row_of(tile, "poster show")
    assert 'data-tag="custom"' not in tile
    assert len(re.findall(r'data-rights-all="on"', tile)) == len(GROUPS)


async def test_saving_the_defaults_reaches_admins_without_a_custom_set(store, active) -> None:  # noqa: ANN001
    env = await _env(store)
    keys = [k for k in RIGHT_KEYS if k != "cancel event"] + ["bogus"]
    client_cm, headers, csrf = _client(env)
    async with client_cm as client:
        resp = await client.post(
            "/admins/rights/defaults", data=_form(csrf, keys), headers=headers,
            allow_redirects=False,
        )
        assert resp.status == 303
        assert resp.headers["Location"] == "/admins?done=defaults-saved#defaults"
        page = await (await client.get("/admins?done=defaults-saved", headers=headers)).text()
        edit = await (await client.get(f"/admins/rights?id={ADDED}", headers=headers)).text()
    expected = {key: key != "cancel event" for key in RIGHT_KEYS}
    assert store.defaults == expected
    assert not env.registry.can(ADDED, "cancel event") and env.registry.can(ADDED, "dj add")
    assert "The default rights are saved." in page
    assert " checked" not in _switch(edit, "cancel event")
    env.log.log_default_rights_saved.assert_awaited_once_with(
        len(RIGHTS) - 1, len(RIGHTS), "the admin page"
    )


async def test_rights_changes_while_idle_go_to_the_process_log_only(  # noqa: ANN001
    store, caplog
) -> None:
    env = await _env(store)
    client_cm, headers, csrf = _client(env)
    with patch(
        "bot.services.admin_management.bot_is_active", AsyncMock(return_value=False)
    ), caplog.at_level(logging.INFO, logger="bot.services.admin_management"):
        async with client_cm as client:
            await client.post(
                "/admins/rights", data=_form(csrf, ["setup"], id=str(ADDED)), headers=headers
            )
            await client.post("/admins/rights/defaults", data=_form(csrf, []), headers=headers)
    assert store.custom[ADDED]["setup"] is True
    env.log.log_admin_rights_saved.assert_not_awaited()
    env.log.log_default_rights_saved.assert_not_awaited()
    text = caplog.text
    assert "log_admin_rights_saved" in text and "log_default_rights_saved" in text


# --- refusals --------------------------------------------------------------------------

POSTS = ("/admins/rights", "/admins/rights/reset", "/admins/rights/defaults")


@pytest.mark.parametrize("path", POSTS)
async def test_posts_need_a_login_and_the_csrf_token(store, active, path) -> None:  # noqa: ANN001
    store.custom[ADDED] = dict.fromkeys(RIGHT_KEYS, False)
    env = await _env(store)
    client_cm, headers, csrf = _client(env)
    async with client_cm as client:
        resp = await client.post(
            path, data=_form(csrf, ["setup"], id=str(ADDED)), allow_redirects=False
        )
        assert resp.status == 303 and resp.headers["Location"] == "/login"
        for bad in ("", "x" * 43, csrf[:-1]):
            resp = await client.post(
                path, data=_form(bad, ["setup"], id=str(ADDED)), headers=headers,
                allow_redirects=False,
            )
            assert resp.status == 403
        resp = await client.get(f"/admins/rights?id={ADDED}", allow_redirects=False)
        assert resp.status == 303 and resp.headers["Location"] == "/login"
    assert store.writes == []


@pytest.mark.parametrize("path", POSTS)
async def test_posts_are_refused_during_maintenance(store, active, path) -> None:  # noqa: ANN001
    store.custom[ADDED] = dict.fromkeys(RIGHT_KEYS, False)
    env = await _env(store)
    env.ctx.maintenance = "A backup import is running. Changes are paused."
    client_cm, headers, csrf = _client(env)
    async with client_cm as client:
        resp = await client.post(
            path, data=_form(csrf, ["setup"], id=str(ADDED)), headers=headers
        )
        assert resp.status == 503
        assert "A backup import is running" in await resp.text()
    assert store.writes == []


@pytest.mark.parametrize("path", POSTS)
async def test_posts_are_refused_while_the_rights_cannot_be_read(store, active, path) -> None:  # noqa: ANN001
    store.fail_load = True
    env = await _env(store)
    assert not env.registry.rights_loaded
    client_cm, headers, csrf = _client(env)
    async with client_cm as client:
        resp = await client.post(
            path, data=_form(csrf, ["setup"], id=str(ADDED)), headers=headers
        )
        assert resp.status in (400, 503)
        assert "could not be read" in await resp.text()
        page = await (await client.get("/admins", headers=headers)).text()
        assert "could not be read" in page
        assert 'action="/admins/rights/defaults"' not in page
        resp = await client.get(f"/admins/rights?id={ADDED}", headers=headers)
        assert resp.status == 503
    assert store.writes == []


async def test_the_page_fake_supports_the_rights_routes() -> None:
    """The shared FakeService (also behind the mock admin page) serves the rights pages."""
    from bot.web.auth import SessionManager
    from tests.web.test_app import ADDED as FAKE_ADDED
    from tests.web.test_app import FakeService

    service = FakeService()
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    async with make_client(service, sessions) as client:
        page = await (await client.get("/admins", headers=headers)).text()
        assert 'id="defaults"' in page and f"/admins/rights?id={FAKE_ADDED}" in page
        resp = await client.post(
            "/admins/rights", data=_form(csrf, ["setup"], id=str(FAKE_ADDED)), headers=headers,
            allow_redirects=False,
        )
        assert resp.status == 303
        page = await (await client.get(resp.headers["Location"], headers=headers)).text()
        assert " checked" in _switch(page, "setup")
        assert " checked" not in _switch(page, "dj add")
    assert service.custom_rights(FAKE_ADDED) is not None
