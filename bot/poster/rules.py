"""Pure poster rules: approval, the picture of an announcement, background choice."""
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from bot.db.posters import Background


@dataclass(frozen=True)
class PosterState:
    id: int
    approved: bool
    fresh: bool  # the digest matches the event now
    closed: bool = False  # its review has no buttons: it could not be blocked


def is_approved(votes: Mapping[int, str], is_admin: Callable[[int], bool]) -> bool:
    """At least one accept and no block, counting current admins only."""
    counted = {vote for admin_id, vote in votes.items() if is_admin(admin_id)}
    return "accept" in counted and "block" not in counted


def picture_for_new(latest: PosterState | None) -> int | None:
    """The poster to attach to a new announcement; never one whose review is closed."""
    if latest is not None and latest.approved and latest.fresh and not latest.closed:
        return latest.id
    return None


def picture_for_edit(latest: PosterState | None, shown: PosterState | None) -> int | None:
    """The poster a posted announcement should carry; `shown` is the one it has now."""
    new = picture_for_new(latest)
    if new is not None:
        return new
    if shown is not None and shown.approved:
        return shown.id
    return None


def choose_background(
    backgrounds: Sequence[Background], tried: set[int], assigned: set[int]
) -> Background | None:
    """The next background image, or None if no usable untried one is left.

    Images in `assigned` (on other current posters) are taken only if nothing else
    remains. Never used images come first, newest first; then the least recently used.
    """
    usable = [b for b in backgrounds if b.state == "ok" and b.attachment_id not in tried]
    candidates = [b for b in usable if b.attachment_id not in assigned] or usable
    if not candidates:
        return None
    unused = [b for b in candidates if b.last_used_at is None]
    if unused:
        return max(unused, key=lambda b: b.posted_at)
    used = [(b.last_used_at, b) for b in candidates if b.last_used_at is not None]
    return min(used, key=lambda pair: pair[0])[1]
