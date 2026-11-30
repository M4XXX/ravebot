"""Pure validation helpers for the DJ onboarding and profile editing."""
from dataclasses import dataclass
from typing import Literal

MAX_NAME_LENGTH = 80
MAX_VRCHAT_LENGTH = 80
MAX_LINK_LENGTH = 500
HOST_WARNING = "Not a Twitch, YouTube or VRCDN link. It is saved as typed."
SHAPE_WARNING = (
    "This does not look like a link (spaces or nothing after the scheme). "
    "It is saved as typed."
)
_STREAM_HOSTS = ("twitch", "youtube", "stream.vrcdn")


def clean_text(value: str) -> str:
    """Strip and collapse whitespace runs to one space."""
    return " ".join(value.split())


def stream_link_ok(link: str) -> bool:
    lowered = link.lower()
    return any(host in lowered for host in _STREAM_HOSTS)


def normalize_link(link: str) -> str:
    """Trim; prepend https:// only when no scheme ("://") is typed."""
    stripped = link.strip()
    if "://" in stripped:
        return stripped
    return f"https://{stripped}"


def name_error(name: str) -> Literal["empty", "too_long"] | None:
    cleaned = clean_text(name)
    if not cleaned:
        return "empty"
    if len(cleaned) > MAX_NAME_LENGTH:
        return "too_long"
    return None


def names_equal(a: str, b: str) -> bool:
    return clean_text(a).casefold() == clean_text(b).casefold()


# --- The admin DJ form checks (admin page, /dj commands, DJs added in Notion) ---
# Each returns (clean value, None) or (None, error text for the organizer).


def check_name(raw: str) -> tuple[str | None, str | None]:
    problem = name_error(raw)
    if problem == "empty":
        return None, "The DJ name is required."
    if problem == "too_long":
        return None, f"The DJ name is too long (at most {MAX_NAME_LENGTH} characters)."
    return clean_text(raw), None


def check_vrchat(raw: str | None) -> tuple[str | None, str | None]:
    text = clean_text(raw or "")
    if len(text) > MAX_VRCHAT_LENGTH:
        return None, f"The VRChat name is too long (at most {MAX_VRCHAT_LENGTH} characters)."
    return (text or None), None


@dataclass(frozen=True)
class LinkCheck:
    value: str | None
    error: str | None
    warnings: tuple[str, ...] = ()


def check_link(raw: str, label: str) -> LinkCheck:
    """Required and the length limit refuse; everything else only warns.

    The link is saved as typed (with https:// prepended when no scheme is typed).
    """
    if not raw.strip():
        return LinkCheck(None, f"The {label} is required.")
    link = normalize_link(raw)
    if len(link) > MAX_LINK_LENGTH:
        return LinkCheck(None, f"The {label} is too long.")
    scheme, _, rest = link.partition("://")
    if not scheme.isalpha() or not rest.strip("/") or any(c.isspace() for c in link):
        return LinkCheck(link, None, (SHAPE_WARNING,))
    if not stream_link_ok(link):
        return LinkCheck(link, None, (HOST_WARNING,))
    return LinkCheck(link, None)


def check_optional_link(raw: str | None) -> LinkCheck:
    """The backup link: empty means none."""
    if not (raw or "").strip():
        return LinkCheck(None, None)
    return check_link(raw or "", "backup link")
