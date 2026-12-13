"""HTTPS for the admin page: the self-signed certificate and its renewal."""
import datetime
import logging
import socket
import ssl
import stat
from types import SimpleNamespace
from unittest.mock import MagicMock

import aiohttp
import pytest
from cryptography import x509

from bot.web import start_admin_page, stop_admin_page, tls

PASSWORD = "s3cret-pw-value"
NOW = datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC)


def _cert(path) -> x509.Certificate:
    return x509.load_pem_x509_certificate(path.read_bytes())


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _ctx(https: str, port: int) -> SimpleNamespace:
    config = SimpleNamespace(
        admin_page_password=PASSWORD, admin_page_port=str(port), admin_page_https=https
    )
    return SimpleNamespace(config=config, admins=MagicMock())


@pytest.fixture(autouse=True)
def backups(tmp_path, monkeypatch):
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    return tmp_path


def test_a_certificate_is_created_once_and_kept_private(backups) -> None:
    path, created = tls.ensure_certificate(backups / "tls", now=NOW)
    assert created and path.parent == backups / "tls"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    cert = _cert(path)
    assert cert.not_valid_after_utc - NOW == datetime.timedelta(days=365)
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(path)  # key matches
    before = path.read_bytes()
    _, created = tls.ensure_certificate(backups / "tls", now=NOW + datetime.timedelta(days=300))
    assert not created and path.read_bytes() == before


def test_it_is_renewed_30_days_before_it_expires(backups) -> None:
    path, _ = tls.ensure_certificate(backups / "tls", now=NOW)
    before = _cert(path).serial_number
    _, created = tls.ensure_certificate(backups / "tls", now=NOW + datetime.timedelta(days=334))
    assert not created
    _, created = tls.ensure_certificate(backups / "tls", now=NOW + datetime.timedelta(days=336))
    assert created and _cert(path).serial_number != before


def test_a_broken_file_is_replaced(backups) -> None:
    path, _ = tls.ensure_certificate(backups / "tls", now=NOW)
    path.write_text("garbage")
    _, created = tls.ensure_certificate(backups / "tls", now=NOW)
    assert created
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(path)


async def test_https_replaces_http_and_the_cookie_is_secure(backups, caplog) -> None:
    port = _free_port()
    with caplog.at_level(logging.INFO):
        runner = await start_admin_page(_ctx("true", port), object())
    assert runner is not None
    try:
        assert "SHA-256" in caplog.text
        trusted = ssl.create_default_context(cafile=str(backups / "tls" / tls.CERT_FILE))
        trusted.check_hostname = False
        async with aiohttp.ClientSession() as http:
            async with http.post(
                f"https://127.0.0.1:{port}/login", data={"password": PASSWORD},
                ssl=trusted, allow_redirects=False,
            ) as resp:
                assert resp.status == 303
                assert "Secure" in resp.headers["Set-Cookie"]
            with pytest.raises(aiohttp.ClientError):
                async with http.get(f"http://127.0.0.1:{port}/login"):
                    pass
    finally:
        await stop_admin_page(runner)


@pytest.mark.parametrize("value", ["", "false", "no", "0", "off"])
async def test_without_the_switch_the_page_stays_plain_http(backups, value) -> None:
    port = _free_port()
    runner = await start_admin_page(_ctx(value, port), object())
    assert runner is not None
    try:
        async with aiohttp.ClientSession() as http:
            async with http.post(
                f"http://127.0.0.1:{port}/login", data={"password": PASSWORD},
                allow_redirects=False,
            ) as resp:
                assert "Secure" not in resp.headers["Set-Cookie"]
        assert not (backups / "tls").exists()
    finally:
        await stop_admin_page(runner)


async def test_an_unclear_value_never_falls_back_to_http(caplog) -> None:
    with caplog.at_level(logging.INFO):
        runner = await start_admin_page(_ctx("ture", _free_port()), object())
    assert runner is None and "ADMIN_PAGE_HTTPS" in caplog.text


async def test_a_certificate_failure_never_falls_back_to_http(monkeypatch, caplog) -> None:
    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(tls, "ensure_certificate", fail)
    port = _free_port()
    with caplog.at_level(logging.INFO):
        runner = await start_admin_page(_ctx("true", port), object())
    assert runner is None and "Admin page could not start" in caplog.text
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) != 0


def test_renewal_reloads_the_running_context(backups, monkeypatch) -> None:
    context = tls.server_context(backups / "tls", now=NOW)
    loaded = MagicMock()
    monkeypatch.setattr(context, "load_cert_chain", loaded, raising=False)
    tls.renew(context, backups / "tls", now=NOW + datetime.timedelta(days=10))
    loaded.assert_not_called()
    tls.renew(context, backups / "tls", now=NOW + datetime.timedelta(days=340))
    loaded.assert_called_once_with(backups / "tls" / tls.CERT_FILE)
