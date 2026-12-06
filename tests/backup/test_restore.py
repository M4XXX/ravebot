"""Unit checks of the backup import (no database): decoding and refusals."""
import base64
import datetime
import decimal
import gzip
import json
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.backup import export, restore
from bot.ui import texts


def _file(**override: object) -> bytes:
    doc: dict = {
        "format": "ravebot-backup", "version": 1, "alembic_revision": "0017",
        "created_at": "2026-01-01T00:00:00+00:00", "tables": {}, "sequences": {},
    }
    doc.update(override)
    return gzip.compress(json.dumps(doc).encode())


def _ctx(revision: str = "0017") -> MagicMock:
    ctx = MagicMock()
    ctx.maintenance = None
    ctx.db.fetchval = AsyncMock(return_value=revision)
    ctx.db.acquire = MagicMock(side_effect=AssertionError("a refusal must not touch the pool"))
    return ctx


@pytest.fixture(autouse=True)
def _no_safety_export(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(
        restore, "write_safety_export",
        AsyncMock(side_effect=AssertionError("a refusal must not write a safety export")),
    )


def test_decode_inverts_encode() -> None:
    when = datetime.datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=datetime.UTC)
    naive = datetime.datetime(2026, 1, 2, 3, 4, 5)
    uid = uuid.uuid4()
    cases = [
        (b"\x00\xff", "bytea"), (when, "timestamp with time zone"),
        (naive, "timestamp without time zone"), (datetime.date(2026, 1, 2), "date"),
        (datetime.time(1, 2, 3), "time without time zone"),
        (decimal.Decimal("1.50"), "numeric"), (uid, "uuid"), (7, "bigint"), ("x", "text"),
        (True, "boolean"), ([b"a", b"b"], "bytea[]"), (None, "text"), ([[1, 2], [3]], "bigint[]"),
    ]
    for value, pg_type in cases:
        assert restore._decode(export._encode(value, pg_type), pg_type) == value, pg_type
    assert json.loads(restore._decode(export._encode('{"a": [1]}', "jsonb"), "jsonb")) == {"a": [1]}
    assert restore._decode(base64.b64encode(b"x").decode(), "bytea") == b"x"


async def test_refuses_corrupt_gzip() -> None:
    result = await restore.import_database(_ctx(), b"not gzip")
    assert not result.ok and result.message == texts.IMPORT_UNREADABLE


async def test_refuses_bad_json() -> None:
    result = await restore.import_database(_ctx(), gzip.compress(b"{nope"))
    assert not result.ok and result.message == texts.IMPORT_UNREADABLE


async def test_refuses_wrong_format_and_version() -> None:
    result = await restore.import_database(_ctx(), _file(format="other"))
    assert not result.ok and result.message == texts.IMPORT_NOT_A_BACKUP
    result = await restore.import_database(_ctx(), _file(version=2))
    assert not result.ok and "2" in result.message


async def test_refuses_malformed_table() -> None:
    bad = {"t": {"columns": [{"name": "a", "type": "bigint"}], "rows": [[1, 2]]}}
    result = await restore.import_database(_ctx(), _file(tables=bad))
    assert not result.ok and result.message == texts.IMPORT_UNREADABLE


async def test_refuses_sequence_with_non_boolean_is_called() -> None:
    seqs = {"djs_id_seq": {"last_value": 3, "is_called": "false"}}
    result = await restore.import_database(_ctx(), _file(sequences=seqs))
    assert not result.ok and result.message == texts.IMPORT_UNREADABLE


@pytest.mark.parametrize("file_revision", ["0099", "0021"])  # unknown, and newer than 0017
async def test_refuses_other_revision_naming_both(file_revision: str) -> None:
    ctx = _ctx("0017")
    result = await restore.import_database(ctx, _file(alembic_revision=file_revision))
    assert not result.ok
    assert file_revision in result.message and "0017" in result.message
    assert ctx.maintenance is None


async def test_refuses_while_another_operation_runs() -> None:
    from bot import maintenance

    claim = maintenance.try_claim("rebuild")
    assert claim is not None
    ctx = _ctx()
    with claim:
        result = await restore.import_database(ctx, _file())
    assert not result.ok and result.message == texts.OPERATION_BUSY
    ctx.db.fetchval.assert_not_awaited()
    assert ctx.maintenance is None


async def test_refuses_a_file_that_unpacks_too_large(monkeypatch) -> None:  # noqa: ANN001
    """M1: decompression is bounded; a gzip bomb is refused with a message."""
    monkeypatch.setattr(restore, "MAX_UNPACKED", 1000)
    bomb = _file(created_at="x" * 5000)
    assert len(bomb) < 1000  # small on the wire, large unpacked
    result = await restore.import_database(_ctx(), bomb)
    assert not result.ok and result.message == texts.IMPORT_TOO_LARGE
    # just under the limit still reads
    assert restore._unpack(gzip.compress(b"y" * 1000)) == b"y" * 1000


def test_only_known_older_revisions_count_as_older() -> None:
    from bot.db.pool import revision_order

    order = revision_order()
    assert restore._is_older(order[0], order[-1])
    assert restore._is_older(order[-2], order[-1])
    assert not restore._is_older(order[-1], order[-1])
    assert not restore._is_older(order[-1], order[0])  # newer than the running one
    assert not restore._is_older("9999_future", order[-1])  # unknown


async def test_restore_refuses_a_dj_export_file() -> None:
    """A DJ export (a ZIP) given to the restore is refused before any other work."""
    from bot.services.dj_transfer_file import build_export

    row = {
        "discord_user_id": -1, "dj_name": "DJ Testa", "vrchat_name": None,
        "stream_url_primary": "https://twitch.tv/testa", "stream_url_backup": None,
        "discord_name": None, "has_logo": False,
    }
    ctx = _ctx()
    result = await restore.import_database(ctx, build_export([row], {}))
    assert not result.ok and result.message == texts.IMPORT_IS_DJ_FILE
    assert result.change is None
    ctx.db.fetchval.assert_not_awaited()
    assert ctx.maintenance is None
    assert texts.IMPORT_IS_DJ_FILE == (
        "This is a DJ export, not a database backup. Use Import DJs on the Data and backup "
        "page. Nothing was changed."
    )
