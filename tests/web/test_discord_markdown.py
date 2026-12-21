"""The Discord markdown preview: formatting, escaping and unusual input."""
import datetime
import time

import pytest

from bot.web.discord_markdown import MAX_FORMATTED, render_markdown

NOW = datetime.datetime(2026, 12, 22, 12, 0, tzinfo=datetime.UTC)


class Names:
    def role(self, role_id):
        return {1: ("Ra<ver", "#FF0000"), 2: ("Plain", None)}.get(role_id)

    def channel(self, channel_id):
        return {5: "events"}.get(channel_id)

    def user(self, user_id):
        return {7: "Nova"}.get(user_id)


def html(text: str) -> str:
    return render_markdown(text, Names(), NOW)


def line(text: str) -> str:
    return html(text).removeprefix("<div>").removesuffix("</div>")


@pytest.mark.parametrize(("text", "expected"), [
    ("**a**", "<strong>a</strong>"),
    ("*a*", "<em>a</em>"),
    ("_a_", "<em>a</em>"),
    ("__a__", "<u>a</u>"),
    ("~~a~~", "<s>a</s>"),
    ("***a***", "<strong><em>a</em></strong>"),
    ("__*The Club presents*__", "<u><em>The Club presents</em></u>"),
    ("*a **b** c*", "<em>a <strong>b</strong> c</em>"),
    ("**a\nb**", "<strong>a\nb</strong>"),
    ("`**a**`", "<code>**a**</code>"),
    (r"\*a\* \_b\_", "*a* _b_"),
    (r"**a\*\*b**", "<strong>a**b</strong>"),
    ("snake_case_name 2 * 3 * 4", "snake_case_name 2 * 3 * 4"),
    ("**open", "**open"),
    ("----------", "----------"),
    ("@everyone", "@everyone"),
])
def test_inline_styles(text, expected) -> None:
    assert line(text) == expected


def test_blocks() -> None:
    assert html("## Big **one**") == '<div class="dc-h2">Big <strong>one</strong></div>'
    assert html("#none") == "<div>#none</div>"
    assert html("#### four") == "<div>#### four</div>"
    assert html("-# small") == '<div class="dc-s">small</div>'
    assert html("> a\n> b\nc") == "<blockquote><div>a\nb</div></blockquote><div>c</div>"
    assert html(">>> a\nb") == "<blockquote><div>a\nb</div></blockquote>"
    assert html("- a\n  - b").count('class="dc-l"') == 2
    assert "<span>3.</span><div>x</div>" in html("3. x")
    assert html("a\n```py\n**x** <b>\n```\nb") == (
        '<div>a</div><pre class="dc-c">**x** &lt;b&gt;\n</pre><div>b</div>'
    )


def test_empty_lines_stay_visible_before_a_block() -> None:
    assert html("a\n\n# b") == '<div>a\n\n</div><div class="dc-h1">b</div>'
    assert html("a\n\nb") == "<div>a\n\nb</div>"
    assert html("") == "<div>\n</div>"


def test_links() -> None:
    link = ('<a href="https://x.de/a" title="https://x.de/a" target="_blank" '
            'rel="noopener noreferrer">{}</a>')
    assert line("[**x**](https://x.de/a)") == link.format("<strong>x</strong>")
    assert line("[x.de](<https://x.de/a>)") == link.format("x.de")
    assert line("<https://x.de/a>") == link.format("https://x.de/a")
    assert line("(https://x.de/a).") == "(" + link.format("https://x.de/a") + ")."
    assert 'href="https://x.de/a_b_c"' in line("https://x.de/a_b_c")
    for bad in ("[x](javascript:alert(1))", "<javascript:alert(1)>", "[x](data:text/html,a)"):
        assert "<a" not in line(bad)


def test_mentions_and_emojis() -> None:
    assert line("<@&1>") == (
        '<span class="dc-m" style="color:#FF0000;background:#FF000026">@Ra&lt;ver</span>')
    assert line("<@&2>") == '<span class="dc-m">@Plain</span>'
    assert "@unknown-role" in line("<@&99>")
    assert "@Nova" in line("<@7>") and "@Nova" in line("<@!7>")
    assert "@unknown-user" in line("<@8>")
    assert "#events" in line("<#5>") and "#unknown" in line("<#6>")
    assert "@unknown-role" in render_markdown("<@&1>")
    assert 'src="https://cdn.discordapp.com/emojis/12.webp?size=48"' in line("<:a_b:12>")
    assert "/emojis/12.gif" in line("<a:ab:12>")
    spoiler = line("||<@&2>||")
    assert spoiler.startswith('<span class="dc-sp"') and "@Plain" in spoiler


@pytest.mark.parametrize(("style", "expected"), [
    (":t", "21:00"), (":T", "21:00:00"), (":d", "02/01/2027"), (":D", "2 January 2027"),
    ("", "2 January 2027 21:00"), (":f", "2 January 2027 21:00"),
    (":F", "Saturday, 2 January 2027 21:00"), (":R", "in 11 days"),
    (":s", "02/01/2027, 21:00"),
])
def test_timestamps_in_the_bot_time_zone(style, expected) -> None:
    assert line(f"<t:1798920000{style}>") == f'<span class="dc-t">{expected}</span>'


@pytest.mark.parametrize(("seconds", "expected"), [
    (1, "in 1 second"), (-90 * 60, "2 hours ago"), (59.7 * 60, "in 1 hour"),
    (86400, "in 1 day"), (40 * 86400, "in 1 month"), (-800 * 86400, "2 years ago"),
])
def test_relative_times(seconds, expected) -> None:
    assert expected in line(f"<t:{int(NOW.timestamp() + seconds)}:R>")


def test_a_time_out_of_range_stays_as_text() -> None:
    assert line("<t:9999999999999>") == "&lt;t:9999999999999&gt;"


@pytest.mark.parametrize("text", [
    "<script>x</script>", '<img src=x onerror="y">', "**<b>**", "# <i>", "||<b>||",
    '[<b>](https://x.de/"onclick="y)', "```<b>```", "`<b>`", "> <b>", "- <b>",
    'https://x.de/"onclick="y',
])
def test_text_is_always_escaped(text) -> None:
    out = html(text)
    for raw in ("<script", "<img", "<b>", "<i>", 'onclick="y', 'onerror="y'):
        assert raw not in out


@pytest.mark.parametrize("unit", [
    "**", "*", "_", "__", "||", "~~", "[", "`", "```", "*a**b", "_a__b", "\\", "[a](",
    "> ", "https://x(", "**a *b ", "<t:", "||**__~~*",
])
def test_hostile_input_is_fast(unit) -> None:
    text = (unit * MAX_FORMATTED)[:MAX_FORMATTED]
    start = time.process_time()
    html(text)
    assert time.process_time() - start < 2


def test_a_too_long_text_is_not_formatted() -> None:
    out = html("**a**" + "<" * MAX_FORMATTED)
    assert out.startswith("<div>**a**&lt;")
