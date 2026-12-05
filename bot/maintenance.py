"""One data-replacing operation at a time (Ruling R20).

The upgrade import, the rebuild from Notion and the backup import each replace data
in Postgres. ``try_claim`` never waits: it returns None while another of them runs
(the caller refuses with ``texts.OPERATION_BUSY``), else a context manager that holds
the claim until it exits. Check and set happen without an await in between, so a
plain module flag is enough for the single event loop (and process) the bot runs.
"""
import contextlib
import logging
from collections.abc import Iterator

__all__ = ["resync_dj_applications", "running", "try_claim"]

_running: str | None = None

logger = logging.getLogger(__name__)


def running() -> str | None:
    """Name of the operation that holds the claim, or None."""
    return _running


def try_claim(name: str) -> "contextlib.AbstractContextManager[None] | None":
    """Claim at once for ``name``; None when another operation already runs."""
    global _running
    if _running is not None:
        return None
    _running = name
    return _release()


@contextlib.contextmanager
def _release() -> Iterator[None]:
    global _running
    try:
        yield
    finally:
        _running = None


async def resync_dj_applications(ctx: object) -> None:
    """After maintenance lifts: refresh the Apply message and the reviews (best effort)."""
    service = getattr(ctx, "dj_application_service", None)
    if service is None:
        return
    for step in (service.sync_apply_message, service.reconcile):
        try:
            await step()
        except Exception:
            logger.exception("DJ applications: %s failed after maintenance", step.__name__)
