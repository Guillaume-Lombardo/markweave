"""Linear raw HTML rules: equivalence with markdown-it and bounded time (T174)."""

from __future__ import annotations

import importlib
import json
import pkgutil
import random
import re
import subprocess
import sys
import time
from collections.abc import MutableMapping
from inspect import unwrap
from typing import Any

import pytest
from markdown_it import MarkdownIt
from markdown_it.common import html_re
from markdown_it.common.html_re import HTML_TAG_RE
from markdown_it.rules_block import StateBlock, html_block
from markdown_it.rules_block.html_block import HTML_SEQUENCES
from markdown_it.rules_inline import html_inline
from markdown_it.token import Token
from pytest_mock import MockerFixture

import markweave
from markweave.conversion import html_policy, image_references, markdown_html
from markweave.conversion.markdown_html import (
    html_block_linear,
    html_inline_linear,
    is_open_tag,
    linear_html_plugin,
    open_tag_end,
)

pytestmark = pytest.mark.unit

# The grammar of the automaton (T174): markdown-it-py's ``open_tag`` before 4.4,
# whose ``\s`` also accepts Unicode spaces. markdown-it-py 4.4 accepts only ASCII.
_SERVICE_OPEN_TAG = (
    r"<[A-Za-z][A-Za-z0-9\-]*"
    r"(?:\s+[a-zA-Z_:][a-zA-Z0-9:._-]*"
    r"""(?:\s*=\s*(?:[^"'=<>`\x00-\x20]+|'[^']*'|"[^"]*"))?)*"""
    r"\s*\/?>"
)
_OPEN_TAG = re.compile(_SERVICE_OPEN_TAG)
# Spaces that Python's ``\s`` accepts, some of which an unquoted value accepts too.
_SPACES = ("\u00a0", "\u3000", "\u2028", "\u0085", "\x0b", "\x1c", " ", "\t")
_TAG_ALPHABET = (*_SPACES, "'", '"', "=", "/", ">", "<", "-", "a", "b", "1", ":", "`")
_DOCUMENT_FRAGMENTS = (
    *_TAG_ALPHABET,
    "\n",
    "\n\n",
    "    ",
    "- ",
    "> ",
    "1. ",
    "<b",
    "<div",
    "</b",
    "<a href=",
    "</a>",
    "<!--",
    "-->",
    "<?",
    "?>",
    "<!X",
    "<![CDATA[",
    "]]>",
    "[",
    "](u)",
    "]: u",
    "`",
    "$",
    "*",
    "x=y",
)
_UNIT = " a=x\u00a0y"
_REPEATS = 40
_BOUND_SECONDS = 2.0


def _stock(options: dict[str, bool] | None = None) -> MarkdownIt:
    return MarkdownIt("commonmark", options or {"html": True})


def _linear(options: dict[str, bool] | None = None) -> MarkdownIt:
    return _stock(options).use(linear_html_plugin)


@pytest.fixture
def stock_reads_service_tags(mocker: MockerFixture) -> None:
    """Give markdown-it's own rules the service's open-tag grammar."""
    inline = importlib.import_module("markdown_it.rules_inline.html_inline")
    block = importlib.import_module("markdown_it.rules_block.html_block")
    tag = HTML_TAG_RE.pattern.replace(html_re.open_tag, _SERVICE_OPEN_TAG)
    *earlier, (last, end, terminates) = HTML_SEQUENCES
    type_7 = last.pattern.replace(html_re.open_tag, _SERVICE_OPEN_TAG)
    assert _SERVICE_OPEN_TAG in tag
    assert _SERVICE_OPEN_TAG in type_7
    mocker.patch.object(inline, "HTML_TAG_RE", re.compile(tag))
    mocker.patch.object(
        block, "HTML_SEQUENCES", [*earlier, (re.compile(type_7), end, terminates)]
    )


def _tokens(parser: MarkdownIt, source: str) -> list[MutableMapping[str, Any]]:
    return [token.as_dict() for token in parser.parse(source)]


@pytest.mark.parametrize(
    "source",
    [
        "<b>",
        "<b-1 />",
        "<b a>",
        "<b a = 'x>y' c=\"<\" d=e/>",
        "<b a=x\u00a0/y>",
        "<b a=x\u00a0y=z>",
        "<b a=x\u00a0y\u00a0=z>",
        "<b a=x\u00a0=z>",
        "<b a=>",
        "<b =a>",
        "<b a/ >",
        "<b a='x' c>",
        "<b a='x'c>",
        "<b\u00a0a>",
        "<b:c>",
        "<b a",
        "<b a=x\u00a0y\u00a0",
        "</b>",
        "<1>",
    ],
)
def test_open_tag_automaton_matches_the_service_grammar(source: str) -> None:
    expected = _OPEN_TAG.match(source)
    assert open_tag_end(source, 0) == (expected.end() if expected else None)
    assert is_open_tag(source, 0) is (expected is not None)


def test_open_tag_automaton_matches_the_regex_on_seeded_fuzz() -> None:
    generator = random.Random(174)  # noqa: S311 - reproducible fuzz input
    for _ in range(40_000):
        size = generator.randint(0, 12)
        body = "".join(generator.choices(_TAG_ALPHABET, k=size))
        source = generator.choice(("<b", "<b-", "<", "x<a", "<b a=x")) + body
        start = source.find("<") if generator.random() < 0.5 else 0
        expected = _OPEN_TAG.match(source, start) if start >= 0 else None
        actual = open_tag_end(source, start) if start >= 0 else None
        assert actual == (expected.end() if expected else None), repr(source)


@pytest.mark.usefixtures("stock_reads_service_tags")
def test_linear_rules_match_markdown_it_tokens_on_seeded_fuzz() -> None:
    generator = random.Random(939)  # noqa: S311 - reproducible fuzz input
    stock, linear = _stock(), _linear()
    for _ in range(6_000):
        size = generator.randint(1, 14)
        source = "".join(generator.choices(_DOCUMENT_FRAGMENTS, k=size))
        assert _tokens(linear, source) == _tokens(stock, source), repr(source)


@pytest.mark.parametrize(
    "source",
    [
        "<b a=x>\ntext\n\nafter",
        "<b a=x>  \n- item",
        "</b>\u00a0\ntext",
        "</b> text",
        "<b a=x> text\nmore",
        "para\n<b a=x>\nmore",
        "- <b a=x>\n  inside\nlazy\n\nout",
        "> <b>\n> quoted\nlazy",
        "- a\n\n  <b>\n  in\nout",
        "    <b>",
        "<div>\nblock\n\ntext",
        "<!-- c -->\n<b>",
        "<b>\n",
        "<b>",
        "t <b a='x'> <a href=\"u\">link</a> </b>",
        '[<a href="u">x</a>](v)',
        "[x <b a=x>](u)",
        "t <",
        "t <b",
    ],
)
def test_linear_rules_match_markdown_it_on_block_and_inline_cases(source: str) -> None:
    assert _tokens(_linear(), source) == _tokens(_stock(), source)


@pytest.mark.parametrize("source", ["<a\u00a0b>", "t <a\u3000b>", "t <a b\u0085>"])
def test_linear_rules_read_unicode_spaces_in_tags_unlike_markdown_it(
    source: str,
) -> None:
    def html(parser: MarkdownIt) -> list[str]:
        return [
            token.content
            for block in parser.parse(source)
            for token in (block, *(block.children or ()))
            if token.type.startswith("html")
        ]

    assert html(_linear()) == [source.removeprefix("t ")]
    assert html(_stock()) == []


def test_linear_rules_leave_html_disabled_parsers_unchanged() -> None:
    source = "<b a=x>\n\nt <b> </b> <!-- c -->"
    disabled = {"html": False}
    assert _tokens(_linear(disabled), source) == _tokens(_stock(disabled), source)
    assert not any(
        token.type.startswith("html") for token in _linear(disabled).parse(source)
    )


def test_linear_rules_keep_link_levels_like_markdown_it() -> None:
    # Linkify skips text inside a raw HTML link, which the rule tracks.
    source = "<a href='u'>https://example.com</a> https://example.org"
    options = {"html": True, "linkify": True}
    stock = _stock(options).enable("linkify")
    linear = _linear(options).enable("linkify")
    children = _inline_children(linear, source)
    assert _tokens(linear, source) == _tokens(stock, source)
    assert [token.type for token in children].count("link_open") == 1


def test_linear_block_rule_keeps_the_termination_chains() -> None:
    stock, linear = _stock(), _linear()
    for chain in ("", "paragraph", "reference", "blockquote"):
        expected = [
            html_block_linear if rule is html_block else rule
            for rule in stock.block.ruler.getRules(chain)
        ]
        assert linear.block.ruler.getRules(chain) == expected


def test_linear_block_rule_requires_the_known_markdown_it_sequences(
    mocker: MockerFixture,
) -> None:
    *earlier, (_, end, terminates) = markdown_html.HTML_SEQUENCES
    changed = [*earlier, (re.compile("^<x"), end, terminates)]
    mocker.patch.object(markdown_html, "HTML_SEQUENCES", changed)

    with pytest.raises(RuntimeError, match="sequences changed"):
        markdown_html._earlier_sequences()


# The markdown-it-py patterns the automaton and the block rule were verified
# against (T174, updated for 4.4.0). A markdown-it-py update that changes any of
# them fails here, so the update is reviewed before the linear rules silently
# diverge (T183).
_VERIFIED_OPEN_TAG = (
    r"<[A-Za-z][A-Za-z0-9\-]*"
    r"(?:[ \t\n\r]+[a-zA-Z_:][a-zA-Z0-9:._-]*"
    r"(?:[ \t\n\r]*=[ \t\n\r]*"
    r"""(?:[^"'=<>`\x00-\x20]+|'[^']*'|"[^"]*"))?)*"""
    r"[ \t\n\r]*\/?>"
)
_VERIFIED_CLOSE_TAG = r"<\/[A-Za-z][A-Za-z0-9\-]*[ \t\n\r]*>"
_VERIFIED_BLOCK_NAMES = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|"
    "colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|"
    "form|frame|frameset|h1|h2|h3|h4|h5|h6|head|header|hr|html|iframe|legend|li|"
    "link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|"
    "section|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul"
)
_IGNORECASE = re.IGNORECASE | re.UNICODE
_VERIFIED_HTML_SEQUENCES = [
    (
        (r"^<(?a:(script|pre|style|textarea))(?=(\s|>|$))", _IGNORECASE),
        (r"<\/(?a:(script|pre|style|textarea))>", _IGNORECASE),
        True,
    ),
    ((r"^<!--", re.UNICODE), (r"-->", re.UNICODE), True),
    ((r"^<\?", re.UNICODE), (r"\?>", re.UNICODE), True),
    ((r"^<![A-Za-z]", re.UNICODE), (r">", re.UNICODE), True),
    ((r"^<!\[CDATA\[", re.UNICODE), (r"\]\]>", re.UNICODE), True),
    (
        (rf"^</?(?a:({_VERIFIED_BLOCK_NAMES}))(?=(\s|/?>|$))", _IGNORECASE),
        (r"^$", re.UNICODE),
        True,
    ),
    (
        (
            rf"^(?:{_VERIFIED_OPEN_TAG}|{_VERIFIED_CLOSE_TAG})\s*$",
            re.UNICODE,
        ),
        (r"^$", re.UNICODE),
        False,
    ),
]


def test_markdown_it_html_patterns_match_the_verified_literals() -> None:
    sequences = [
        ((start.pattern, start.flags), (end.pattern, end.flags), terminates)
        for start, end, terminates in HTML_SEQUENCES
    ]

    assert html_re.open_tag == _VERIFIED_OPEN_TAG
    assert html_re.close_tag == _VERIFIED_CLOSE_TAG
    open_or_close = f"^(?:{_VERIFIED_OPEN_TAG}|{_VERIFIED_CLOSE_TAG})"
    assert open_or_close == html_re.HTML_OPEN_CLOSE_TAG_STR
    assert sequences == _VERIFIED_HTML_SEQUENCES


@pytest.mark.parametrize(
    "source",
    [
        "x <\n\n<b c=x>\nmore",
        "<\n\n<b c=x>\nmore",
        "<b a='\n\n<b c='x'>\nmore",
        'a <b c="\n\n</b>\nmore\n\n"> after',
        "> <b a='\n>\n> <b c='x'>\n> more",
        "- <b a='\n\n  <b c='x'>\n  more\nlazy",
        "<b a=x\u00a0\n\n<b c=x\u00a0d>\nmore",
    ],
)
def test_linear_block_rule_reads_only_the_copied_line(source: str) -> None:
    # A ``<`` earlier in the source must not start or extend the type-7 match.
    tokens = _linear().parse(source)
    blocks = [token for token in tokens if token.type == "html_block"]

    assert _tokens(_linear(), source) == _tokens(_stock(), source)
    assert len(blocks) == 1
    assert blocks[0].content.lstrip().startswith(("<b c=", "</b>"))


def test_linear_block_rule_starts_after_an_earlier_angle_bracket() -> None:
    source = "t <b a='x\n\n<b c='y'>\nmore\n\nafter"
    parser = _linear()
    state = StateBlock(source, parser, {}, [])
    start_line = 2
    assert state.src[: state.bMarks[start_line]].count("<") == 1

    assert html_block_linear(state, start_line, state.lineMax, False)
    assert state.line == 4
    assert [(token.type, token.map, token.content) for token in state.tokens] == [
        ("html_block", [2, 4], "<b c='y'>\nmore\n")
    ]


def _module_parsers() -> list[tuple[str, MarkdownIt]]:
    parsers = []
    for module in pkgutil.walk_packages(markweave.__path__, "markweave."):
        if ".migrations" in module.name:
            continue
        namespace = vars(importlib.import_module(module.name))
        parsers.extend(
            (f"{module.name}.{name}", value)
            for name, value in namespace.items()
            if isinstance(value, MarkdownIt)
        )
    return parsers


def test_every_module_parser_uses_the_linear_rules() -> None:
    parsers = _module_parsers()
    assert {name for name, _ in parsers} >= {
        "markweave.conversion.image_references.MARKDOWN",
        "markweave.conversion.image_references.METADATA_MARKDOWN",
        "markweave.conversion.html_policy._SOURCE",
        "markweave.conversion.html_policy._SCALAR",
        "markweave.conversion.mermaid._MARKDOWN",
        "markweave.presentations.preparation._PARSER",
    }
    for name, parser in parsers:
        inline_rules = [unwrap(rule) for rule in parser.inline.ruler.getRules("")]
        block_rules = [unwrap(rule) for rule in parser.block.ruler.getRules("")]
        assert html_inline not in inline_rules, name
        assert html_block not in block_rules, name
        assert (
            html_inline_linear in inline_rules
            or html_policy._source_markup in inline_rules
        ), name
    # The source parsers still parse block structure without HTML blocks.
    source_rules = html_policy._SOURCE.block.ruler.getRules("")
    resource_rules = image_references.MARKDOWN.block.ruler.getRules("")
    assert html_block_linear not in [unwrap(rule) for rule in source_rules]
    assert html_block_linear in [unwrap(rule) for rule in resource_rules]


def _payloads(space: str) -> dict[str, str]:
    unit = _UNIT.replace("\u00a0", space) * _REPEATS
    return {
        "html-block": "<b" + unit + "=",
        "html-inline": "t <b" + unit + " zz=foo=bar>",
        "link-label": "[<b" + unit + " zz=foo=bar>",
        "inline-math": "$x<b-" + unit + " zz=foo=bar> + 1$",
        "display-math": "$$\nx<b-" + unit + " zz=foo=bar> + 1\n$$",
    }


_SPACES_UNDER_TEST = ("\u00a0", "\u3000", "\u2028", "\u0085")
_ENTRY_POINTS = (
    "validate_markdown",
    "sanitize_html",
    "image_destinations",
    "MARKDOWN",
    "METADATA_MARKDOWN",
    "mermaid",
    "presentation",
)
# Each case runs in one child process that the test can stop: a reintroduced
# exponential path must fail at the deadline, not hang the session.
_TIMING_SCRIPT = """
import json, sys, time
from contextlib import suppress
from markweave.conversion import html_policy, image_references, mermaid
from markweave.conversion.errors import ConversionError
from markweave.conversion.validation import validate_markdown
from markweave.presentations import preparation

def guarded(function):
    def run(source):
        with suppress(ConversionError):
            function(source)
    return run

entries = {
    "validate_markdown": guarded(validate_markdown),
    "sanitize_html": guarded(html_policy.sanitize_html),
    "image_destinations": image_references.image_destinations,
    "MARKDOWN": image_references.MARKDOWN.parse,
    "METADATA_MARKDOWN": image_references.METADATA_MARKDOWN.parse,
    "mermaid": mermaid._MARKDOWN.parse,
    "presentation": preparation._PARSER.parse,
}
for case, entry, source in json.load(sys.stdin):
    print(case, flush=True)
    started = time.perf_counter()
    entries[entry](source)
    print(case, time.perf_counter() - started, flush=True)
"""
_TIMING_DEADLINE_SECONDS = 120


def _case(entry: str, path: str, space: str) -> str:
    return f"{entry}:{path}:U+{ord(space):04X}"


@pytest.fixture(scope="module")
def payload_seconds() -> dict[str, float]:
    cases = [
        (_case(entry, path, space), entry, source)
        for entry in _ENTRY_POINTS
        for space in _SPACES_UNDER_TEST
        for path, source in _payloads(space).items()
    ]
    try:
        result = subprocess.run(
            (sys.executable, "-I", "-c", _TIMING_SCRIPT),
            input=json.dumps(cases),
            capture_output=True,
            check=False,
            text=True,
            timeout=_TIMING_DEADLINE_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        output = error.stdout or b""
        text = output.decode() if isinstance(output, bytes) else output
        # A line holding only a case name started without finishing.
        started = [line for line in text.splitlines() if len(line.split()) == 1]
        pytest.fail(f"payload parsing did not finish; last started: {started[-1:]}")
    assert result.returncode == 0, result.stderr
    measured = (line.split() for line in result.stdout.splitlines())
    return {fields[0]: float(fields[1]) for fields in measured if len(fields) == 2}


@pytest.mark.parametrize("space", _SPACES_UNDER_TEST)
@pytest.mark.parametrize("path", sorted(_payloads(" ")))
@pytest.mark.parametrize("entry", _ENTRY_POINTS)
def test_open_tag_backtracking_payloads_finish_quickly(
    payload_seconds: dict[str, float], space: str, path: str, entry: str
) -> None:
    assert payload_seconds[_case(entry, path, space)] < _BOUND_SECONDS


@pytest.mark.usefixtures("stock_reads_service_tags")
def test_open_tag_backtracking_payload_still_parses_as_markdown_it_would() -> None:
    # The service grammar's regex needs exponential time, so compare a small size.
    source = "t <b" + _UNIT * 6 + " zz=foo=bar>"
    assert _tokens(_linear(), source) == _tokens(_stock(), source)
    assert HTML_TAG_RE.match(source, 2) is None
    assert [token.type for token in _inline_children(_linear(), source)] == ["text"]


def _inline_children(parser: MarkdownIt, source: str) -> list[Token]:
    (_, inline, _) = parser.parse(source)
    return inline.children or []


def test_open_tag_automaton_stays_linear_with_unicode_spaces() -> None:
    source = "<b-" + _UNIT * 20_000 + " zz=foo=bar> + 1"
    started = time.perf_counter()

    assert not is_open_tag(source, 0)
    assert time.perf_counter() - started < 5


def test_open_tag_automaton_stops_without_reading_the_rest() -> None:
    # Revalidation asks once per math comparison, starting in the full text.
    text = "<b+" + "x" * 10_000_000
    started = time.perf_counter()

    assert not any(is_open_tag(text, 0) for _ in range(20_000))
    assert time.perf_counter() - started < 2


@pytest.mark.parametrize("opener", ["<a b ", "<a b='", '<a b="', "<a b=x\u00a0"])
def test_many_unterminated_open_tags_stay_fast(opener: str) -> None:
    source = "t " + opener * 20_000
    started = time.perf_counter()

    image_references.MARKDOWN.parse(source)
    assert time.perf_counter() - started < 5
