"""Discord message markdown as safe HTML, for the previews on the admin page. Pure.

Covers what Discord renders in a message: headings, subtext, quotes, lists, code, bold,
italic, underline, strikethrough, spoilers, links, timestamps, mentions and custom emojis.
Every piece of text is HTML-escaped and only http(s) links become links.
"""
import datetime
import re
from collections.abc import Callable
from html import escape
from typing import Protocol

from bot.timezone import get_timezone

# A longer text cannot be posted anyway (the limit is 2000); it is shown unformatted, so
# a huge filled template cannot keep the server busy.
MAX_FORMATTED = 4000
_MAX_DEPTH = 8


class Names(Protocol):
    """Looks up what mentions show; None for an unknown id."""

    def role(self, role_id: int) -> tuple[str, str | None] | None: ...  # name, #RRGGBB
    def channel(self, channel_id: int) -> str | None: ...
    def user(self, user_id: int) -> str | None: ...


def _e(value: object) -> str:
    return escape(str(value), quote=True)


# --- timestamps ---


def _relative(seconds: float) -> str:
    size = abs(seconds)
    for unit, length, below in (
        ("second", 1, 60), ("minute", 60, 3600), ("hour", 3600, 86400),
        ("day", 86400, 30 * 86400), ("month", 30 * 86400, 365 * 86400),
        ("year", 365 * 86400, float("inf")),
    ):
        # Rounded first, so 59 min 40 s is "1 hour" and not "60 minutes".
        if round(size / length) * length < below:
            break
    count = round(size / length)
    text = f"{count} {unit}{'' if count == 1 else 's'}"
    return f"in {text}" if seconds >= 0 else f"{text} ago"


def _timestamp(raw: str, style: str, now: datetime.datetime) -> str | None:
    """The time in the bot's time zone, or None when it is out of range."""
    try:
        moment = datetime.datetime.fromtimestamp(int(raw), get_timezone())
    except (ValueError, OverflowError, OSError):
        return None
    if style == "R":
        return _relative((moment - now).total_seconds())
    day = f"{moment.day} {moment:%B} {moment.year}"
    return {
        "t": f"{moment:%H:%M}",
        "T": f"{moment:%H:%M:%S}",
        "d": f"{moment:%d/%m}/{moment.year}",
        "D": day,
        "f": f"{day} {moment:%H:%M}",
        "F": f"{moment:%A}, {day} {moment:%H:%M}",
        "s": f"{moment:%d/%m}/{moment.year}, {moment:%H:%M}",
        "S": f"{moment:%d/%m}/{moment.year}, {moment:%H:%M:%S}",
    }[style]


# --- inline text ---

_BODY = r"(?:\\.|[^\\])+?"  # an escaped character never closes a style
_INLINE = re.compile(
    r"\\(?P<escaped>[^\w\s]|_)"
    r"|(?P<ticks>`{1,2})(?P<code>[^`]+)(?P=ticks)(?!`)"
    rf"|\|\|(?P<spoiler>{_BODY})\|\|"
    rf"|\*\*(?P<bold>{_BODY})\*\*(?!\*)"
    rf"|__(?P<underline>{_BODY})__(?!_)"
    rf"|~~(?P<strike>{_BODY})~~"
    r"|\*(?=[^\s])(?P<star>(?:\*\*|\\.|[^\\*])+?)(?<!\s)\*(?!\*)"
    r"|(?<!\w)_(?=[^\s])(?P<under>(?:__|\\.|[^\\_]|_(?=[^\W_]))+?)_(?!\w)"
    r"|\[(?P<label>(?:\\.|[^\\\]\n]){1,500})\]"
    r"\((?:<(?P<href1>https?://[^\s<>]+)>|(?P<href2>https?://[^\s<>()]+(?:\([^\s<>()]*\)"
    r"[^\s<>()]*)*))(?:\s+\"[^\"\n]*\")?\)"
    r"|<(?P<angle>https?://[^\s<>]+)>"
    r"|(?P<bare>https?://[^\s<>]+)"
    r"|<t:(?P<time>-?\d{1,13})(?::(?P<style>[tTdDfFRsS]))?>"
    r"|<@&(?P<role>\d{1,20})>|<@!?(?P<user>\d{1,20})>|<#(?P<channel>\d{1,20})>"
    r"|<(?P<animated>a?):(?P<emoji>\w{2,32}):(?P<emoji_id>\d{1,20})>",
    re.DOTALL,
)
_TAGS = {
    "bold": "strong", "underline": "u", "strike": "s", "star": "em", "under": "em",
}


class _Renderer:
    def __init__(self, names: Names | None, now: datetime.datetime) -> None:
        self._names = names
        self._now = now

    def inline(self, text: str, depth: int = 0, links: bool = True) -> str:
        if depth > _MAX_DEPTH:
            return _e(text)
        out: list[str] = []
        end = 0
        for match in _INLINE.finditer(text):
            out.append(_e(text[end:match.start()]))
            out.append(self._token(match, depth, links))
            end = match.end()
        out.append(_e(text[end:]))
        return "".join(out)

    def _token(self, match: re.Match[str], depth: int, links: bool) -> str:
        part = match.groupdict()
        if part["escaped"] is not None:
            return _e(part["escaped"])
        if part["code"] is not None:
            return f"<code>{_e(part['code'])}</code>"
        if part["spoiler"] is not None:
            inner = self.inline(part["spoiler"], depth + 1, links)
            return (
                '<span class="dc-sp" tabindex="0" title="Spoiler: hidden until clicked in '
                f'Discord"><span>{inner}</span></span>'
            )
        for name, tag in _TAGS.items():
            if part[name] is not None:
                return f"<{tag}>{self.inline(part[name], depth + 1, links)}</{tag}>"
        if part["label"] is not None:
            label = self.inline(part["label"], depth + 1, False)
            return self._link(part["href1"] or part["href2"], label, links)
        if part["angle"] is not None:
            return self._link(part["angle"], _e(part["angle"]), links)
        if part["bare"] is not None:
            url = part["bare"].rstrip(".,:;\"'!?*_~|")
            if url.endswith(")") and url.count(")") > url.count("("):
                url = url[:-1]
            rest = part["bare"][len(url):]
            return self._link(url, _e(url), links) + _e(rest)
        if part["time"] is not None:
            shown = _timestamp(part["time"], part["style"] or "f", self._now)
            if shown is None:
                return _e(match.group(0))
            return f'<span class="dc-t">{_e(shown)}</span>'
        if part["emoji"] is not None:
            kind = "gif" if part["animated"] else "webp"
            name = _e(f":{part['emoji']}:")
            return (
                f'<img class="dc-e" src="https://cdn.discordapp.com/emojis/{part["emoji_id"]}'
                f'.{kind}?size=48" alt="{name}" title="{name}">'
            )
        return self._mention(part)

    @staticmethod
    def _link(url: str, label: str, links: bool) -> str:
        if not links:
            return label
        return (
            f'<a href="{_e(url)}" title="{_e(url)}" target="_blank" '
            f'rel="noopener noreferrer">{label}</a>'
        )

    def _mention(self, part: dict[str, str | None]) -> str:
        names = self._names
        style = ""
        if part["role"] is not None:
            role = names.role(int(part["role"])) if names else None
            shown = f"@{role[0]}" if role else "@unknown-role"
            if role and role[1]:
                style = f' style="color:{_e(role[1])};background:{_e(role[1])}26"'
        elif part["user"] is not None:
            shown = "@" + ((names.user(int(part["user"])) if names else None) or "unknown-user")
        else:
            channel = names.channel(int(part["channel"] or 0)) if names else None
            shown = "#" + (channel or "unknown")
        return f'<span class="dc-m"{style}>{_e(shown)}</span>'

    # --- blocks ---

    def blocks(self, text: str, quoted: bool = False) -> str:
        out: list[str] = []
        end = 0
        for match in _FENCE.finditer(text):
            before = text[end:match.start()]
            if before:
                out.append(self._lines(before.removesuffix("\n"), quoted))
            out.append(f'<pre class="dc-c">{_e(match.group(1))}</pre>')
            end = match.end()
        rest = text[end:]
        if rest or not end:
            out.append(self._lines(rest, quoted))
        return "".join(out)

    def _lines(self, text: str, quoted: bool) -> str:
        out: list[str] = []
        plain: list[str] = []
        lines = text.split("\n")

        def flush() -> None:
            if plain:
                # The browser drops the last line break of a block: keep an empty last line.
                body = "\n".join(plain) + ("" if plain[-1] else "\n")
                out.append(f"<div>{self.inline(body)}</div>")
                plain.clear()

        index = 0
        while index < len(lines):
            line = lines[index]
            index += 1
            if not quoted and line.startswith(">>> "):
                flush()
                rest = "\n".join([line[4:], *lines[index:]])
                out.append(f"<blockquote>{self.blocks(rest, True)}</blockquote>")
                break
            if not quoted and line.startswith("> "):
                flush()
                quote = [line[2:]]
                while index < len(lines) and lines[index].startswith("> "):
                    quote.append(lines[index][2:])
                    index += 1
                out.append(f"<blockquote>{self.blocks(chr(10).join(quote), True)}</blockquote>")
                continue
            for pattern, render in _LINE_KINDS:
                if match := pattern.fullmatch(line):
                    flush()
                    out.append(render(self, match))
                    break
            else:
                plain.append(line)
        flush()
        return "".join(out)

    def _heading(self, match: re.Match[str]) -> str:
        level = len(match.group(1))
        return f'<div class="dc-h{level}">{self.inline(match.group(2))}</div>'

    def _subtext(self, match: re.Match[str]) -> str:
        return f'<div class="dc-s">{self.inline(match.group(1))}</div>'

    def _item(self, match: re.Match[str]) -> str:
        indent, marker, body = match.groups()
        sign = "\u2022" if marker in "-*" else marker
        level = min(len(indent) // 2, 10)
        return (
            f'<div class="dc-l" style="margin-left:{level * 1.5}em"><span>{_e(sign)}</span>'
            f"<div>{self.inline(body)}</div></div>"
        )


_FENCE = re.compile(r"```(?:[A-Za-z0-9_+.#-]*\n)?\n*([^`]+(?:`{1,2}[^`]+)*)```\n?")
_LINE_KINDS: tuple[tuple[re.Pattern[str], Callable[[_Renderer, re.Match[str]], str]], ...] = (
    (re.compile(r"(#{1,3}) +(\S.*)"), _Renderer._heading),
    (re.compile(r"-# +(\S.*)"), _Renderer._subtext),
    (re.compile(r"( *)([-*]|\d{1,9}\.) +(\S.*)"), _Renderer._item),
)


def render_markdown(
    text: str, names: Names | None = None, now: datetime.datetime | None = None
) -> str:
    """The text as Discord shows it, as HTML for an element with the class ``dc``."""
    if len(text) > MAX_FORMATTED:
        return f"<div>{_e(text)}</div>"
    return _Renderer(names, now or datetime.datetime.now(datetime.UTC)).blocks(text)
