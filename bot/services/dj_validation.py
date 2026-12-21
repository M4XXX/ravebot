"""Pure validation helpers for the DJ onboarding and profile editing."""
import re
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


# Control characters that count as whitespace: shown as a space.
_SPACE_CONTROL = re.compile(r"[\t-\r\x1c-\x1f\x85\u2028\u2029]")
# Removed: the other control characters (PostgreSQL refuses \x00), invisible and text
# direction characters (they make a name display as another one) and lone surrogates
# (not encodable as UTF-8). The joiners U+200C and U+200D stay: emojis and some
# scripts need them.
_REMOVED = re.compile(
    r"[\x00-\x08\x0e-\x1b\x7f-\x84\x86-\x9f\u00ad\u061c\u200b\u200e\u200f"
    r"\u202a-\u202e\u2060-\u206f\ufeff\ud800-\udfff]"
)
_JOINERS = "\u200c\u200d"


def _strip_control(value: str) -> str:
    return _REMOVED.sub("", _SPACE_CONTROL.sub(" ", value))


def clean_text(value: str) -> str:
    """Remove control and direction characters, strip, collapse whitespace to one space."""
    return " ".join(_strip_control(value).split()).strip(_JOINERS + " ")


def stream_link_ok(link: str) -> bool:
    lowered = link.lower()
    return any(host in lowered for host in _STREAM_HOSTS)


def normalize_link(link: str) -> str:
    """Trim and remove control characters; prepend https:// only when no scheme
    ("://") is typed."""
    stripped = _strip_control(link).strip()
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

    The link is saved as typed (without control characters, and with https:// prepended
    when no scheme is typed).
    """
    if not clean_text(raw):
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
    if not clean_text(raw or ""):
        return LinkCheck(None, None)
    return check_link(raw or "", "backup link")
