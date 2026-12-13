"""HTTPS for the admin page: a self-signed certificate the bot creates and renews itself."""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import logging
import os
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

logger = logging.getLogger(__name__)

# One file holds key and certificate, so a renewal replaces both in one step
CERT_FILE = "admin-page.pem"
LIFETIME = datetime.timedelta(days=365)
RENEW_BEFORE = datetime.timedelta(days=30)
CHECK_EVERY_SECONDS = 24 * 3600


def _usable(path: Path, now: datetime.datetime) -> bool:
    """True when the file loads (key matches) and is not close to its end."""
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(path)
        cert = x509.load_pem_x509_certificate(path.read_bytes())
    except (OSError, ValueError):  # ssl.SSLError is an OSError
        return False
    return cert.not_valid_after_utc - now > RENEW_BEFORE


def _new_pem(now: datetime.datetime) -> bytes:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "RaveBot admin page")])
    names = x509.SubjectAlternativeName(
        [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))  # a browser clock may lag
        .not_valid_after(now + LIFETIME)
        .add_extension(names, critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return key_pem + cert.public_bytes(serialization.Encoding.PEM)


def _fingerprint(path: Path) -> str:
    cert = x509.load_pem_x509_certificate(path.read_bytes())
    return cert.fingerprint(hashes.SHA256()).hex(":").upper()


def ensure_certificate(
    directory: Path, now: datetime.datetime | None = None
) -> tuple[Path, bool]:
    """The certificate file in ``directory`` and whether it was created just now."""
    now = now or datetime.datetime.now(datetime.UTC)
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)
    path = directory / CERT_FILE
    if _usable(path, now):
        return path, False
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(_new_pem(now))
    tmp.chmod(0o600)  # a leftover tmp file keeps its old mode through O_TRUNC
    tmp.replace(path)
    logger.info("Created a new certificate for the admin page: %s", path)
    return path, True


def server_context(directory: Path, now: datetime.datetime | None = None) -> ssl.SSLContext:
    path, _ = ensure_certificate(directory, now)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(path)
    logger.info("Admin page certificate SHA-256 fingerprint: %s", _fingerprint(path))
    return context


def renew(
    context: ssl.SSLContext, directory: Path, now: datetime.datetime | None = None
) -> None:
    """Replace a certificate that is close to its end; new connections use the new one."""
    path, created = ensure_certificate(directory, now)
    if created:
        context.load_cert_chain(path)
        logger.info("Admin page certificate SHA-256 fingerprint: %s", _fingerprint(path))


async def keep_renewed(context: ssl.SSLContext, directory: Path) -> None:
    while True:
        await asyncio.sleep(CHECK_EVERY_SECONDS)
        try:
            renew(context, directory)
        except Exception:
            logger.exception("Could not renew the admin page certificate")
