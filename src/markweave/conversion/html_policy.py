"""Translate the approved HTML subset into inert Markdown before validation."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from html import unescape
from typing import Literal
from urllib.parse import quote

import yaml
from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock, lheading, paragraph
from markdown_it.rules_core import StateCore
from markdown_it.rules_inline import StateInline, image, link
from markdown_it.rules_inline.autolink import AUTOLINK_RE, EMAIL_RE
from markdown_it.token import Token
from markdown_it.utils import EnvType
from mdit_py_plugins.dollarmath.index import math_inline_dollar
from mdit_py_plugins.footnote.index import footnote_inline
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorDetail,
    validation_error,
)
from markweave.conversion.html_block_boundaries import pandoc_html_block_boundaries
from markweave.conversion.image_references import (
    MARKDOWN,
    decoded_destination_variants,
    pandoc_front_matter_plugin,
    yaml_mapping,
)
from markweave.conversion.markdown_blockquote import bounded_blockquote_plugin
from markweave.conversion.markdown_footnote_ref import linear_footnote_plugin
from markweave.conversion.markdown_footnotes import pandoc_footnote_blocks
from markweave.conversion.markdown_html import (
    html_inline_linear,
    interrupts_paragraph,
    is_open_tag,
)
from markweave.conversion.source_format import normalize_markdown_source

HtmlPolicy = Literal["sanitize", "reject"]
RAW_HTML = "Markdown input contains raw HTML."
_UNSAFE_SCHEME = re.compile(r"^(?:javascript|vbscript|data|file):", re.IGNORECASE)
_TAG_START = re.compile(r"</?([A-Za-z][A-Za-z0-9:-]*)")
_ATTRIBUTE_NAME = r"""[^\s"'<>=/`]+"""
_UNQUOTED_RUN = r"""[^\s"'<>=`]+"""
# As in HTML and markdown-it, only ASCII spaces end an unquoted value: a
# no-break space continues it. A run followed by ``=`` is the next attribute,
# which markdown-it can also read there. The lookaheads keep it linear.
_UNQUOTED = (
    rf"{_UNQUOTED_RUN}(?:[^\S\x00-\x20]+{_UNQUOTED_RUN}"
    rf"""(?![^\s"'<>=`])(?!\s*=))*"""
)
_ATTRIBUTE = (
    rf"""({_ATTRIBUTE_NAME})(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|({_UNQUOTED})))?"""
)
_TAG_ATTRIBUTE = re.compile(r"\s+" + _ATTRIBUTE)
_ATTRIBUTE_AT_POSITION = re.compile(_ATTRIBUTE)
_TAG_END = re.compile(r"\s*(/?)>")
_QUOTE = re.compile(r"""(?:"[^"]*"|'[^']*')""")
_ACTIVE_DECLARATION = re.compile(
    r"<(?:(?P<pi>\?)|!\s*(?:(?P<doctype>doctype)\b|(?P<cdata>\[cdata\[)))", re.I
)
_LITERAL_CODE = frozenset({"code", "kbd"})
_ACTIVE = frozenset(
    [
        "script",
        "style",
        "iframe",
        "frame",
        "frameset",
        "object",
        "embed",
        "applet",
        "base",
        "link",
        "meta",
        "form",
        "input",
        "button",
        "select",
        "option",
        "optgroup",
        "textarea",
        "label",
        "fieldset",
        "legend",
        "datalist",
        "output",
        "template",
        "noscript",
        "svg",
        "math",
    ]
)
_CONTAINERS = frozenset(
    [
        "p",
        "div",
        "span",
        "center",
        "small",
        "details",
        "summary",
        "figure",
        "figcaption",
        "section",
        "article",
        "aside",
        "header",
        "footer",
        "main",
        "nav",
        "address",
        "blockquote",
        "font",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
    ]
)
_FORMATS = {
    "b": "strong",
    "strong": "strong",
    "i": "emphasis",
    "em": "emphasis",
    "u": "underline",
    "ins": "underline",
    "s": "strikeout",
    "del": "strikeout",
    "strike": "strikeout",
    "sub": "subscript",
    "sup": "superscript",
    "kbd": "keyboard",
    "code": "code",
    "mark": "highlight",
    "summary": "strong",
}
# Tags that D3 may translate. It renders every other tag literally.
_TRANSLATABLE = frozenset(
    {*_CONTAINERS, *_FORMATS, *_LITERAL_CODE, "a", "br", "hr", "img"}
)
_ANCHOR = re.compile(r"[\w.:-]+")
_DIMENSION = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:px|%|cm|mm|in|pt|pc|em)?")
_TAG_LIKE_LEAD = r"[A-Za-z/!?]"
_HTML_CANDIDATE = re.compile(r"<|-->")
_HTML_START = re.compile(rf"<(?={_TAG_LIKE_LEAD})")
_AFTER_ANGLE = re.compile(_TAG_LIKE_LEAD)
_ANGLE_DESTINATION = re.compile(r"[^<>\s]+(?=>)")
_ANGLE_CONTENT = re.compile(r"[^<>\s]*$")
_ANGLE_REACH = re.compile(r"[^<>]*$")
_INDENT_MARGIN = re.compile(r"[ \t]+")
_MATH_END_OPERAND = re.compile(r"<[A-Za-z][A-Za-z0-9]*")
_MATH_OPERAND = re.compile(r"<[A-Za-z][A-Za-z0-9]*(?=[$+*^_=,.)}\]\\-])")
# A quote marker left at a line start may separate a value from its ``=``.
_VALUE_QUOTE = re.compile(r"=[^\S\n]*(?:\n[^\S\n]*(?:>[^\S\n]*)*)*[\"']")
_INLINE_MATH = math_inline_dollar(allow_space=False, allow_double=True)
_ESCAPED_PIPE = re.compile(r"\\(?=\|)")
_ENTITY_PUNCTUATION = re.compile(r"[!-/:-@\[-`{-~]")
_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
_INDENTED_CODE_COLUMNS = 4
_QUOTE_PREFIX = re.compile(r"[ \t]*>[ \t]?")
_STRUCTURE_SPAN = "[]{.markweave-html-structure}"


def raw_html_error(
    marker: str = "",
    *,
    category: str = "validation",
    location: tuple[int, int | None] | None = None,
) -> ConversionError:
    """Build a raw HTML rejection that carries its stable error detail."""
    return validation_error(
        RAW_HTML + marker,
        category=category,
        location=location,
        detail=ConversionErrorDetail.RAW_HTML,
    )


@dataclass(frozen=True, slots=True)
class _Tag:
    name: str
    end: int
    closing: bool
    self_closing: bool
    attributes: dict[str, str]


@dataclass(frozen=True, slots=True)
class _Markup:
    start: int
    end: int
    scope: int
    location: str
    tag: _Tag | None = None
    comment: Literal["complete", "unclosed"] | None = None
    unfinished_active: bool = False


@dataclass(slots=True)
class _SourceMarkup:
    lines: list[int]
    metadata: bool
    markup: list[_Markup] = field(default_factory=list)
    brackets: list[tuple[int, int]] = field(default_factory=list)
    multiline_scopes: dict[int, int] = field(default_factory=dict)
    line_prefixes: dict[int, int] = field(default_factory=dict)
    line_indents: dict[int, int] = field(default_factory=dict)
    quote_prefixes: dict[int, tuple[int, list[int]]] = field(default_factory=dict)
    math_ranges: list[tuple[int, int]] = field(default_factory=list)
    math_content_ends: dict[tuple[int, int], int] = field(default_factory=dict)
    # The end of the inline block holding each equation, and where each line
    # of that block resumes after its container prefix, as markdown-it reads
    # them. Joined math angles are classified on this projection.
    math_block_ends: dict[tuple[int, int], int] = field(default_factory=dict)
    math_line_starts: dict[int, int] = field(default_factory=dict)
    # Angles kept literal after ``](``, with the end of their inline block.
    destination_angles: list[tuple[int, int]] = field(default_factory=list)
    # Continuation lines that start an HTML block for the final validation.
    html_block_starts: set[int] = field(default_factory=set)
    outdented_html: dict[int, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Opening:
    tag: _Tag
    offset: int
    scope: int
    prefix: str = ""
    location: str = ""


@dataclass(slots=True)
class _Diagnostics:
    warnings: dict[str, str] = field(default_factory=dict)
    source_edits: list[tuple[int, int, str]] | None = None

    def warn(self, category: str, message: str, location: str) -> None:
        self.warnings.setdefault(category, f"{category}{location}: {message}")


def _track_bare_bracket(state: StateInline, silent: bool) -> bool:
    if silent or state.src[state.pos] not in "[]":
        return False
    mapped = _source_position(state)
    if mapped is not None:
        state.env["brackets"].append((mapped, state.env["inline_scope"]))
    state.append_pending(state.src[state.pos])
    state.pos += 1
    return True


def _parse_nested(
    rule: Callable[[StateInline, bool], bool],
    state: StateInline,
    silent: bool,
    *,
    sliced: bool = True,
) -> bool:
    if silent:
        return rule(state, silent)
    base = state.env["inline_offset"]
    scope = state.env["inline_scope"]
    state.env["inline_scope"] = state.env["next_scope"]
    state.env["next_scope"] += 1
    if sliced:
        state.env["inline_offset"] = base + state.pos + 2
    try:
        return rule(state, silent)
    finally:
        state.env["inline_offset"] = base
        state.env["inline_scope"] = scope


def _track_inline_note(state: StateInline, silent: bool) -> bool:
    return _parse_nested(footnote_inline, state, silent)


def _track_image(state: StateInline, silent: bool) -> bool:
    return _parse_nested(image, state, silent)


def _track_link(state: StateInline, silent: bool) -> bool:
    return _parse_nested(link, state, silent, sliced=False)


def _source_position(state: StateInline) -> int | None:
    return state.env["inline_positions"][state.env["inline_offset"] + state.pos]


def _broken_angle_destination(state: StateInline) -> bool:
    """Keep a Markdown destination with an unmatched angle delimiter literal."""
    cursor = state.pos
    while cursor and state.src[cursor - 1].isspace():
        cursor -= 1
    return state.src[max(0, cursor - 2) : cursor] in {"](", "]:"}


def _track_math(state: StateInline, silent: bool) -> bool:
    # Keep tokenizing the body so HTML and comments still go through D3.
    # The math rule supplies context for bare comparison operators.
    scope = state.env["inline_scope"]
    begin = state.pos
    if silent or state.src[begin] != "$" or begin < state.env["math_end"].get(scope, 0):
        return False
    inline = state.src
    cache = state.env["math_sources"]
    if inline not in cache:
        cache[inline] = _mask_comment_dollars(inline)
    state.src, comment_ends = cache[inline]
    try:
        if not _INLINE_MATH(state, True):
            return False
    finally:
        state.src = inline
    end = state.pos
    state.pos = begin
    if end > state.posMax or state.src[end : end + 1].isdigit():
        return False
    positions = state.env["inline_positions"]
    base = state.env["inline_offset"]
    start, finish = positions[base + begin], positions[base + end - 1]
    if start is not None and finish is not None:
        state.env["math_ranges"].append((start, finish + 1))
        state.env["math_end"][scope] = end
        closing = end - len("$$" if inline.startswith("$$", begin) else "$")
        content_end = _last_math_content(inline, closing, comment_ends)
        state.env["math_operand_end"][scope] = content_end
        # Comments inside math are removed, so this is also where the last
        # operand ends in the sanitized text.
        last = positions[base + content_end - 1] if content_end > begin else None
        if last is not None:
            state.env["math_content_ends"][(start, finish + 1)] = last + 1
        state.env["math_block_ends"][(start, finish + 1)] = state.env["block_end"]
        state.env["block_has_math"] = True
    return False


def _track_block_lines(
    content: str, positions: list[int | None], line_starts: dict[int, int]
) -> None:
    """Record where each line of an inline block resumes after its prefix.

    markdown-it drops the container prefix of continuation lines, such as a
    quote marker or an indentation, from the inline text.
    """
    newline = content.find("\n")
    while newline >= 0:
        line_end, resume = positions[newline], positions[newline + 1]
        if line_end is not None and resume is not None and resume > line_end + 1:
            line_starts[line_end] = resume
        newline = content.find("\n", newline + 1)


def _mask_comment_dollars(inline: str) -> tuple[str, dict[int, int]]:
    """Keep comment delimiters from closing the native dollar-math probe."""
    cursor = 0
    pieces = []
    comment_ends = {}
    while (start := inline.find("<!--", cursor)) >= 0:
        end = inline.find("-->", start + 4)
        if end < 0:
            break
        end += 3
        pieces.extend((inline[cursor:start], inline[start:end].replace("$", "x")))
        comment_ends[end] = start
        cursor = end
    return "".join((*pieces, inline[cursor:])), comment_ends


def _last_math_content(inline: str, end: int, comment_ends: dict[int, int]) -> int:
    while end:
        if end in comment_ends:
            end = comment_ends[end]
        elif inline[end - 1].isspace():
            end -= 1
        else:
            break
    return end


def _source_markup(state: StateInline, silent: bool) -> bool:
    """Capture HTML at the point where CommonMark dispatches to its HTML rule."""
    if silent:
        return html_inline_linear(state, silent)
    if not _HTML_START.match(state.src, state.pos):
        return False
    start = _source_position(state)
    if start is None:
        return html_inline_linear(state, silent)

    if start < state.env["covered_until"]:
        end = state.env["covered_until"]
    else:
        text = state.env["source"]
        scope = state.env["inline_scope"]
        location = _location(state.env["lines"], start, metadata=state.env["metadata"])
        view = _tag_view(state)
        if _is_math_operator(state, view, location):
            return False
        markup = _read_markup(text, start, scope, location, state.env, view=view)
        if (
            markup.end == start + 1
            and not markup.unfinished_active
            and _broken_angle_destination(state)
        ):
            state.env["destination_angles"].append((start, state.env["block_end"]))
            return False
        if state.env["policy"] == "reject":
            raise raw_html_error(f" [html_rejected{location}]")
        state.env["markup"].append(markup)
        end = markup.end
        state.env["covered_until"] = end
    initial = state.pos
    while state.pos < state.posMax:
        position = _source_position(state)
        if position is not None and position >= end:
            break
        state.pos += 1
    token = state.push("html_inline", "", 0)
    token.content = state.src[initial : state.pos]
    return True


@dataclass(frozen=True, slots=True)
class _TagView:
    """The inline text a tag is read from, and the document offset of each character."""

    text: str
    start: int
    positions: list[int | None]
    offset: int = 0
    quote_closer: bool = False

    def source_end(self, end: int) -> int | None:
        last = self.positions[self.offset + end - 1]
        return None if last is None else last + 1


def _tag_view(state: StateInline) -> _TagView:
    """Read tags from the inline text of their Markdown block, as markdown-it does.

    The inline text ends with the block and drops the container prefixes of
    continuation lines, such as ``>`` quote markers, so a tag can neither
    reach into a later block nor end at a quote marker.
    """
    return _TagView(
        state.src,
        state.pos,
        state.env["inline_positions"],
        state.env["inline_offset"],
        state.env["quote_closer"] and state.env["inline_offset"] == 0,
    )


def _is_math_operator(state: StateInline, view: _TagView, location: str) -> bool:
    """Whether native math keeps the angle at ``state.pos`` as a comparison."""
    scope = state.env["inline_scope"]
    if state.pos >= state.env["math_end"].get(scope, 0):
        return False
    operand = _MATH_END_OPERAND.match(state.src, state.pos)
    if operand and operand.end() == state.env["math_operand_end"].get(scope):
        return True
    return _MATH_OPERAND.match(state.src, state.pos) is not None and (
        _is_math_comparison(view.text, view.start, location)
    )


def _is_math_comparison(text: str, start: int, location: str) -> bool:
    """Whether ``<name`` followed by a math operator is only a comparison.

    Neither markdown-it nor the service grammar reads a complete tag there,
    so the text after the operator is math, not attributes.
    """
    return (
        not is_open_tag(text, start)
        and _parse_tag(text, start, location, operand=True) is None
    )


def _read_markup(  # noqa: PLR0913 - the tag view mirrors the inline parser
    text: str,
    start: int,
    scope: int,
    location: str,
    environment: EnvType,
    *,
    view: _TagView,
) -> _Markup:
    if text.startswith("<!--", start):
        end = -1 if environment["comments_exhausted"] else text.find("-->", start + 4)
        if end < 0:
            environment["comments_exhausted"] = True
            return _Markup(start, start + 4, scope, location, comment="unclosed")
        return _Markup(start, end + 3, scope, location, comment="complete")
    if declaration := _ACTIVE_DECLARATION.match(view.text, view.start):
        terminator = (
            "?>" if declaration["pi"] else ("]]>" if declaration["cdata"] else ">")
        )
        if (
            (terminator == ">" and view.quote_closer)
            # A type-3 block checks its entire starting line, so the end
            # of `<?>` can share the question mark of its opener.
            or (
                text.startswith("<?>", start)
                and start in environment["html_block_starts"]
            )
            or _has_terminator(view, declaration.end(), terminator, environment)
        ):
            raise raw_html_error(f" [html_active_markup{location}]")
        return _Markup(start, start + 1, scope, location, unfinished_active=True)
    tag = _parse_tag(view.text, view.start, location, quote_closer=view.quote_closer)
    end = None if tag is None else view.source_end(tag.end)
    if tag is not None and end is not None:
        return _Markup(start, end, scope, location, replace(tag, end=end))
    # A tag that the document text cannot hold is escaped.
    head = _TAG_START.match(view.text, view.start)
    return _Markup(
        start,
        start + 1,
        scope,
        location,
        unfinished_active=head is not None and head[1].casefold() in _ACTIVE,
    )


def _has_terminator(
    view: _TagView, start: int, terminator: str, environment: EnvType
) -> bool:
    # Offsets distinguish the paragraph from separately parsed image and note
    # labels. The scanner visits each view in order, even across nested links.
    cache = environment["terminators"]
    key = (view.offset, terminator)
    end = cache.get(key, 0)
    if end != -1 and end < start:
        end = cache[key] = view.text.find(terminator, start)
    return end != -1


def _mapped_paragraph(state: StateBlock, first: int, last: int, silent: bool) -> bool:
    item = state.tokens[-1] if state.tokens else None
    if not paragraph(state, first, last, silent):
        return False
    _map_inline_lines(state, item, first)
    return True


def _mapped_heading(state: StateBlock, first: int, last: int, silent: bool) -> bool:
    """Map a setext heading's text lines like a paragraph's."""
    item = state.tokens[-1] if state.tokens else None
    if not lheading(state, first, last, silent):
        return False
    _map_inline_lines(state, item, first)
    return True


def _map_inline_lines(state: StateBlock, item: Token | None, first: int) -> None:
    """Record how the inline token just pushed maps to its document lines."""
    token = state.tokens[-2]
    end_line = token.map[1] if token.map else state.line
    begin = state.bMarks[first] + state.tShift[first]
    lead_character = state.src[begin : begin + 1]
    if lead_character.isspace():
        # The native rule trims its content, so a leading line holding only
        # trimmed spaces is not part of its inline text. The trimmed set depends
        # on the markdown-it-py version: 4.4 keeps Unicode spaces that earlier
        # versions strip. The content starts with a character outside that set,
        # so its first occurrence is where the trimmed lead ends.
        content = state.getLines(first, end_line, state.blkIndent, False)
        lead = content.index(token.content)
        token.meta["skipped_lines"] = content.count("\n", 0, lead)
    if "<" not in token.content:
        return
    if (
        end_line < state.lineMax
        and state.bMarks[end_line] > state.env["lines"][end_line]
    ):
        following = state.bMarks[end_line] + state.tShift[end_line]
        # With HTML blocks disabled this angle becomes a deeper quote. A
        # reader still sees it after stripping the enclosing quote's markers.
        token.meta["quote_closer"] = state.src.startswith(">", following)
    tabs = {}
    for line in range(first, end_line):
        begin, end = state.bMarks[line], state.eMarks[line]
        if interrupts_paragraph(state, line):
            # Final validation enables HTML blocks. An inline rule may have
            # skipped a line that would start or interrupt this paragraph.
            state.env["html_block_starts"].add(begin + state.tShift[line])
        # Ask the native paragraph extractor while the list/quote state is
        # still in scope. Its only inserted text is a partial tab's spaces.
        logical = state.getLines(line, line + 1, state.blkIndent, False)
        indent = _indent_width(logical)
        if (
            item is not None
            and item.type == "list_item_open"
            and item.map
            and item.map[0] == line
        ):
            item_prefix = state.src[begin : begin + state.tShift[line]]
            indent += _list_marker_indent(item_prefix)
        state.env["line_indents"][state.env["lines"][line]] = indent
        if "\t" not in state.src[begin:end]:
            continue
        spaces = min(
            _INDENTED_CODE_COLUMNS - 1, len(logical) - len(logical.lstrip(" "))
        )
        for residual in range(1, spaces + 1):
            tab = end - len(logical) + residual - 1
            if (
                tab >= begin
                and state.src[tab] == "\t"
                and state.src[tab + 1 : end] == logical[residual:]
            ):
                tabs[line] = (tab, residual)
                break
    token.meta["partial_tabs"] = tabs


def _list_marker_indent(prefix: str) -> int:
    tab_width = _INDENTED_CODE_COLUMNS
    marker = prefix.rstrip(" \t")
    return max(
        0, len(prefix.expandtabs(tab_width)) - len(marker.expandtabs(tab_width)) - 1
    )


def _fragment_columns(
    line: str, fragment: str, minimum: int, partial_tab: tuple[int, int] | None
) -> range | list[int]:
    column = line.find(fragment, minimum)
    if column >= 0:
        return range(column, column + len(fragment))
    if partial_tab is not None:
        tab, residual = partial_tab
        if fragment.startswith(" " * residual) and line.startswith(
            fragment[residual:], tab + 1
        ):
            body = range(tab + 1, tab + 1 + len(fragment) - residual)
            return [tab] * residual + list(body)
    return []


def _table_row_projection(line: str) -> tuple[str, list[int]]:
    # Each inline table token contains one cell with the pipe escapes removed.
    # Build the projection once per physical row, before matching its cells.
    escapes = {match.start() for match in _ESCAPED_PIPE.finditer(line)}
    positions = [column for column in range(len(line)) if column not in escapes]
    return "".join(line[column] for column in positions), positions


def _table_columns(
    projection: tuple[str, list[int]], fragment: str, minimum: int
) -> list[int]:
    line, positions = projection
    column = line.find(fragment, bisect_left(positions, minimum))
    return positions[column : column + len(fragment)] if column >= 0 else []


def _quote_prefixes(
    state: StateCore, lines: list[str], offsets: list[int]
) -> dict[int, tuple[int, list[int]]]:
    depth_changes: dict[int, int] = {}
    for token in state.tokens:
        if token.type == "blockquote_open" and token.map is not None:
            first, last = token.map
            depth_changes[first] = depth_changes.get(first, 0) + 1
            depth_changes[last] = depth_changes.get(last, 0) - 1
    if not depth_changes:
        return {}
    depth = 0
    prefixes = {}
    for index, line in enumerate(lines):
        depth += depth_changes.get(index, 0)
        column = 0
        markers = []
        for _ in range(depth):
            marker = _QUOTE_PREFIX.match(line, column)
            if marker is None:
                break
            column = marker.end()
            markers.append(offsets[index] + column)
        if depth:
            prefixes[offsets[index]] = (depth, markers)
    return prefixes


def _collect_source(state: StateCore) -> None:
    """Project the tokenizer's normalized inline sources to document offsets."""
    state.env["source"] = state.src
    lines = state.src.split("\n")
    offsets = state.env["lines"]
    state.env["quote_prefixes"].update(_quote_prefixes(state, lines, offsets))
    state.env["next_scope"] = len(state.tokens)
    columns: dict[int, int] = {}
    in_table_row = False
    table_projection: tuple[str, list[int]] | None = None
    for scope, token in enumerate(state.tokens):
        if token.type == "tr_open":
            in_table_row = True
        elif token.type == "tr_close":
            in_table_row = False
            table_projection = None
        if (
            token.type != "inline"
            or token.map is None
            or not state.env["inline_candidate"].search(token.content)
        ):
            continue
        first, last = token.map
        # The definition-list plugin maps the whole term to its start line.
        last = max(last, first + 1)
        partial_tabs = token.meta.get("partial_tabs", {})
        positions: list[int | None] = []
        fragments = token.content.split("\n")
        if len(fragments) > 1:
            state.env["multiline_scopes"][scope] = (
                offsets[last] if last < len(offsets) else len(state.src)
            )
        first += token.meta.get("skipped_lines", 0)
        for index, fragment in enumerate(fragments, first):
            if index > first:
                positions.append(offsets[index] - 1 if index < last else None)
            logical: range | list[int] = []
            partial = None
            if in_table_row and index < last:
                if table_projection is None:
                    table_projection = _table_row_projection(lines[index])
                logical = _table_columns(
                    table_projection, fragment, columns.get(index, 0)
                )
            elif index < last:
                tab = partial_tabs.get(index)
                partial = (tab[0] - offsets[index], tab[1]) if tab is not None else None
                logical = _fragment_columns(
                    lines[index], fragment, columns.get(index, 0), partial
                )
            if logical:
                positions.extend(offsets[index] + column for column in logical)
                state.env["line_prefixes"].setdefault(
                    offsets[index], offsets[index] + logical[0]
                )
                columns[index] = logical[-1] + 1
            else:
                positions.extend([None] * len(fragment))
        state.env["quote_closer"] = token.meta.get("quote_closer", False)
        _parse_projected(state, scope, token.content, positions, offsets[first])


def _parse_projected(
    state: StateCore,
    scope: int,
    content: str,
    positions: list[int | None],
    fallback: int,
) -> None:
    """Parse one inline token with its document offsets in scope."""
    state.env["inline_scope"] = scope
    state.env["inline_positions"] = positions
    state.env["inline_offset"] = 0
    state.env["terminators"] = {}
    state.env["block_end"] = _block_end(positions, fallback)
    state.env["block_has_math"] = False
    state.md.inline.parse(content, state.md, state.env, [])
    if state.env["block_has_math"] and "\n" in content:
        _track_block_lines(content, positions, state.env["math_line_starts"])


def _block_end(positions: list[int | None], fallback: int) -> int:
    """Return the document offset after the last mapped character of a block."""
    for position in reversed(positions):
        if position is not None:
            return position + 1
    return fallback


def _source_parser(*, metadata: bool) -> MarkdownIt:
    parser = type(MARKDOWN)("commonmark", {"html": True, "inline_definitions": True})
    parser.use(bounded_blockquote_plugin, report_line=not metadata)
    parser.enable("table").use(linear_footnote_plugin).use(pandoc_footnote_blocks)
    parser.use(pandoc_html_block_boundaries)
    if not metadata:
        parser.use(pandoc_front_matter_plugin)
    # A CommonMark type-7 block can swallow everything up to the next blank line.
    # Parse block structure without HTML so it cannot hide Markdown code or metadata.
    parser.disable("html_block")
    parser.block.ruler.at("lheading", _mapped_heading)
    parser.block.ruler.at("paragraph", _mapped_paragraph)
    parser.inline.ruler.at("html_inline", _source_markup)
    parser.inline.ruler.at("link", _track_link)
    parser.inline.ruler.at("image", _track_image)
    parser.inline.ruler.at("footnote_inline", _track_inline_note)
    parser.inline.add_terminator_char("$")
    parser.inline.ruler.before("escape", "math_context", _track_math)
    parser.inline.ruler.after("footnote_ref", "bare_bracket", _track_bare_bracket)
    parser.core.ruler.at("inline", _collect_source)
    parser.core.ruler.disable("footnote_tail")
    return parser


_SOURCE = _source_parser(metadata=False)
_SCALAR = _source_parser(metadata=True)


def _line_offsets(text: str) -> list[int]:
    return [0, *(match.end() for match in re.finditer("\n", text)), len(text)]


def _location(lines: list[int], offset: int, *, metadata: bool) -> str:
    if metadata:
        return ""
    line = bisect_right(lines, offset) - 1
    return f" at {line + 1}:{offset - lines[line] + 1}"


def _unsafe_value(value: str) -> bool:
    for variant in decoded_destination_variants(unescape(value)):
        normalized = re.sub(r"[\x00-\x20\x7f]+", "", unescape(variant))
        if _UNSAFE_SCHEME.match(normalized):
            return True
    return False


def _validate_attribute(key: str, value: str, location: str) -> None:
    if key.startswith("on") or key in {"srcdoc", "formaction"} or _unsafe_value(value):
        raise raw_html_error(f" [html_active_attribute{location}]")


def _malformed_tail(text: str, offset: int, attributes: list[tuple[str, str]]) -> int:
    """Collect attributes after malformed syntax without treating quoted text as markup.

    Return where the scan stopped: at a ``<`` or ``>`` outside quoted text, or
    at the end of the text.
    """
    while offset < len(text) and text[offset] not in "<>":
        if attribute := _ATTRIBUTE_AT_POSITION.match(text, offset):
            raw = next(
                (value for value in attribute.groups()[1:] if value is not None), ""
            )
            attributes.append((attribute[1].casefold(), raw))
            offset = attribute.end()
        elif quoted := _QUOTE.match(text, offset):
            offset = quoted.end()
        else:
            offset += 1
    return offset


def _parse_tag(
    text: str,
    start: int,
    location: str,
    *,
    operand: bool = False,
    quote_closer: bool = False,
) -> _Tag | None:
    """Read a tag with the service grammar, rejecting active names and attributes.

    Attributes are validated only when some reader can complete the tag: the
    service grammar, markdown-it, or a ``>`` that ends a malformed tag. The
    caller escapes the ``<`` of an incomplete tag, so its text stays inert.

    With ``operand``, the text starts a math comparison such as ``<c+ x``. Its
    tail is not a list of attributes: only a complete tag is validated.
    """
    match = _TAG_START.match(text, start)
    if match is None:
        return None
    name = match[1].casefold()
    closing = text.startswith("</", start)
    attributes: dict[str, str] = {}
    pending: list[tuple[str, str]] = []
    offset = match.end()
    duplicate = False
    while attribute := _TAG_ATTRIBUTE.match(text, offset):
        key = attribute[1].casefold()
        raw = next((value for value in attribute.groups()[1:] if value is not None), "")
        pending.append((key, raw))
        duplicate |= key in attributes
        attributes[key] = unescape(raw)
        offset = attribute.end()
    end = _TAG_END.match(text, offset)
    if end is None:
        if operand:
            return None
        stop = _malformed_tail(text, offset, pending)
        if (
            text[stop : stop + 1] == ">"
            or (name in _ACTIVE and quote_closer and stop == len(text))
            or is_open_tag(text, start)
        ):
            if name in _ACTIVE:
                raise raw_html_error(f" [html_active_markup{location}]")
            for key, raw in pending:
                _validate_attribute(key, raw, location)
        return None
    if name in _ACTIVE:
        raise raw_html_error(f" [html_active_markup{location}]")
    for key, raw in pending:
        _validate_attribute(key, raw, location)
    if duplicate or (closing and (attributes or end[1])):
        return None
    return _Tag(name, end.end(), closing, bool(end[1]), attributes)


def _literal(text: str) -> str:
    """Encode punctuation so attribute text cannot create Markdown syntax."""
    return _ENTITY_PUNCTUATION.sub(lambda match: f"&#{ord(match[0])};", text)


def _destination(attributes: dict[str, str], name: str) -> str:
    value = attributes[name]
    if not value or _CONTROL_CHARACTER.search(value):
        raise raw_html_error()
    # Protect the Markdown destination and YAML punctuation while preserving URI escapes.
    url = quote(value, safe="/:@?&=+$,;#%~-_.!\u0027*[]")
    url = url.replace("&", "&amp;").replace("|", "%7C")
    title = attributes.get("title")
    return url if title is None else f'{url} "{_literal(title)}"'


def _image(attributes: dict[str, str]) -> str | None:
    if "src" not in attributes or attributes.keys() - {
        "src",
        "alt",
        "width",
        "height",
        "title",
    }:
        return None
    dimensions = []
    for name in ("width", "height"):
        if (value := attributes.get(name)) is not None:
            if not _DIMENSION.fullmatch(value):
                return None
            dimensions.append(f"{name}={value}")
    suffix = "{" + " ".join(dimensions) + "}" if dimensions else ""
    return f"![{_literal(attributes.get('alt', ''))}]({_destination(attributes, 'src')}){suffix}"


def _anchor(attributes: dict[str, str]) -> str | None:
    if attributes.keys() - {"href", "title", "id", "name"}:
        return None
    anchors = []
    for value in dict.fromkeys(attributes.get(name) for name in ("id", "name")):
        if value is None:
            continue
        if not _ANCHOR.fullmatch(value):
            return None
        anchors.append("[]{#" + value + "}")
    return "".join(anchors)


def _format_pair(name: str) -> tuple[str, str]:
    return "[", "]{.markweave-html-" + _FORMATS[name] + "}"


def _front_matter(
    fragment: str, rewrite_scalar: Callable[[ScalarNode], str], *, opening_line: int
) -> str:
    root = yaml_mapping(fragment, opening_line)
    if root is None:
        return fragment
    changed = False
    pending = [root]
    seen: set[int] = set()
    while pending:
        node = pending.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, MappingNode):
            pending.extend(
                child for pair in reversed(node.value) for child in reversed(pair)
            )
        elif isinstance(node, SequenceNode):
            pending.extend(reversed(node.value))
        elif isinstance(node, ScalarNode):
            sanitized = rewrite_scalar(node)
            changed |= sanitized != node.value
            node.value = sanitized
    if not changed:
        return fragment
    try:
        # The Markdown block keeps its original closing YAML delimiter.
        return yaml.serialize(
            root, Dumper=yaml.SafeDumper, allow_unicode=True
        ).removesuffix("...\n")
    except yaml.YAMLError, RecursionError:
        raise validation_error(
            "Markdown input contains invalid YAML metadata."
        ) from None


def _code_pairs(markup: list[_Markup]) -> dict[int, int]:
    """Pair code with actual closing tokens from the same lexical stream."""
    closing_indexes: dict[tuple[int, str], int] = {}
    pairs: dict[int, int] = {}
    for index in range(len(markup) - 1, -1, -1):
        tag = markup[index].tag
        if tag is None or tag.name not in _LITERAL_CODE:
            continue
        key = (markup[index].scope, tag.name)
        if tag.closing:
            closing_indexes[key] = index
        elif not tag.attributes and not tag.self_closing and key in closing_indexes:
            pairs[index] = closing_indexes[key]
    return pairs


def _render_code(
    text: str, markup: list[_Markup], start: int, stop: int, source: _SourceMarkup
) -> str:
    opening, closing = markup[start], markup[stop]
    tag = opening.tag
    if tag is None:
        raise raw_html_error()
    # Skip complete comments and the blockquote markers of continuation lines.
    skipped = [
        (element.start, element.end)
        for element in markup[start + 1 : stop]
        if element.comment == "complete"
    ]
    opening_line = source.lines[bisect_right(source.lines, opening.start) - 1]
    quote_depth = source.quote_prefixes.get(opening_line, (0, []))[0]
    if quote_depth:
        first_line = bisect_right(source.lines, opening.end)
        last_line = bisect_right(source.lines, closing.start)
        for line in source.lines[first_line:last_line]:
            marker_end = _comment_quote_end(source, line, quote_depth)
            if marker_end > line:
                skipped.append((line, marker_end))
    cursor = opening.end
    pieces: list[str] = []
    for begin, end in sorted(skipped):
        if begin >= cursor:
            pieces.append(text[cursor:begin])
            cursor = end
    content = unescape("".join((*pieces, text[cursor : closing.start])))
    return f'[]{{.markweave-html-{_FORMATS[tag.name]} text="{content.encode("utf-8").hex()}"}}'


def _source_environment(
    source: _SourceMarkup, policy: HtmlPolicy, candidate: re.Pattern[str]
) -> EnvType:
    return {
        "markup": source.markup,
        "inline_candidate": candidate,
        "lines": source.lines,
        "brackets": source.brackets,
        "multiline_scopes": source.multiline_scopes,
        "line_prefixes": source.line_prefixes,
        "line_indents": source.line_indents,
        "quote_prefixes": source.quote_prefixes,
        "math_ranges": source.math_ranges,
        "math_content_ends": source.math_content_ends,
        "math_block_ends": source.math_block_ends,
        "math_line_starts": source.math_line_starts,
        "destination_angles": source.destination_angles,
        "html_block_starts": source.html_block_starts,
        "outdented_html": source.outdented_html,
        "block_end": 0,
        "block_has_math": False,
        "math_end": {},
        "math_operand_end": {},
        "math_sources": {},
        "covered_until": 0,
        "comments_exhausted": False,
        "metadata": source.metadata,
        "policy": policy,
    }


def _scan_source(
    text: str, policy: HtmlPolicy, *, metadata: bool
) -> tuple[_SourceMarkup, list[Token]]:
    source = _SourceMarkup(_line_offsets(text), metadata)
    tokens = (_SCALAR if metadata else _SOURCE).parse(
        text, _source_environment(source, policy, _HTML_CANDIDATE)
    )
    return source, tokens


def escape_literal_html_starts(text: str) -> str:
    """Expose Marp comments to its parser while preserving their source lines.

    Escape the ``<`` of each fragment that D3 renders literally in every
    context, so an unfinished ``<script``, a ``<pre>`` without a closing tag, or
    a ``<!ELEMENT`` declaration cannot open an HTML block that owns the lines
    of a later comment. Fragments that D3 translates depending on their context
    can open only HTML blocks that end at a blank line.
    """
    source, _ = _scan_source(text, "sanitize", metadata=False)
    # Keep recognized ranges, including whole comments, intact in this view.
    # Apply the same fallback as D3 for block starts inside inline code or math.
    edits = [
        (markup.start, markup.end, "&lt;" if _always_literal(markup) else "")
        for markup in source.markup
    ]
    _escape_block_starts(source, edits, _Diagnostics())
    cursor = 0
    parts = []
    # Only the opening angle starts an HTML block. Keep the remaining text, so
    # the view has the same lines as the source.
    for start in sorted(start for start, _, replacement in edits if replacement):
        parts.extend((text[cursor:start], "&lt;"))
        cursor = start + 1
    return "".join((*parts, text[cursor:]))


def _always_literal(markup: _Markup) -> bool:
    """Return whether D3 escapes this fragment regardless of its context."""
    if markup.comment is not None:
        return False
    tag = markup.tag
    return tag is None or tag.name not in _TRANSLATABLE


def _rewrite(
    text: str, diagnostics: _Diagnostics, *, policy: HtmlPolicy, metadata: bool
) -> str:
    if "<" not in text:
        return text
    original = text
    # YAML scalars can contain decoded CR or NUL even when the document was
    # normalized. Use the same input for Markdown-it and the source offsets.
    text = normalize_markdown_source(text)
    source, tokens = _scan_source(text, policy, metadata=metadata)
    edits: list[tuple[int, int, str]] = []
    for token in tokens:
        if token.type == "front_matter" and token.map is not None:
            first, last = token.map
            begin, end = source.lines[first + 1], source.lines[last - 1]
            replacement = _front_matter(
                text[begin:end],
                lambda scalar: _rewrite(
                    scalar.value, diagnostics, policy=policy, metadata=True
                ),
                opening_line=first + 1,
            )
            edits.append((begin, end, replacement))
    _translate_markup(text, source, edits, diagnostics)
    # Removing a block start would let its line rejoin the prior paragraph
    # lazily. Preserve the separation with a blank in the same outer container.
    if source.outdented_html:
        edited = {start for start, _, _ in edits}
        for element in source.markup:
            line = source.outdented_html.get(element.start)
            if (
                line is not None
                and element.start in edited
                and (element.tag is not None or element.comment == "complete")
            ):
                begin = source.lines[line]
                edits.append((begin, begin, text[begin : element.start] + "\n"))
    result = _apply_edits(text, source, edits, diagnostics)
    return original if result == text else result


def _edited_destination_angles(
    source: _SourceMarkup, shifts: _EditShifts
) -> list[tuple[int, int]]:
    """Return broken destination angles that a later edit in their block reaches.

    An angle left for a broken Markdown destination was not a tag in the
    source text. An edit later in its block can complete one: escape it.
    """
    found = []
    for original, block_end in source.destination_angles:
        following = bisect_right(shifts.starts, original)
        angle = shifts.result_offset(original)
        if (
            angle is not None
            and following < len(shifts.starts)
            and shifts.starts[following] < block_end
        ):
            found.append((angle, original))
    return found


def _math_context(
    source: _SourceMarkup,
    shifts: _EditShifts,
    original: int,
    line_starts: dict[int, int],
    result_size: int,
) -> _MathContext | None:
    """Return the surviving bounds of the equation holding ``original``."""
    equation = _enclosing_math(source.math_ranges, original, original + 1)
    if equation is None:
        return None
    content_end = source.math_content_ends.get(equation)
    last = None if content_end is None else shifts.result_offset(content_end - 1)
    block_end = source.math_block_ends.get(equation)
    return _MathContext(
        None if last is None else last + 1,
        line_starts,
        result_size if block_end is None else shifts.surviving(block_end),
    )


def _apply_edits(
    text: str,
    source: _SourceMarkup,
    edits: list[tuple[int, int, str]],
    diagnostics: _Diagnostics,
) -> str:
    pieces = []
    angles = []
    cursor = 0
    size = 0
    ordered = sorted(edits)
    shifts = _EditShifts()
    if diagnostics.source_edits is not None and not source.metadata:
        diagnostics.source_edits.extend(ordered)
    for start, end, replacement in ordered:
        gap = text[cursor:start]
        angle = gap.rfind("<")
        # In math, a comparison kept literal can also reach the edit across
        # spaces or lines: ``$$x<b-\n<!---->c>$$`` joins into a tag.
        if angle >= 0 and (
            _ANGLE_CONTENT.fullmatch(gap, angle + 1)
            or _reaches_math_edit(source, text, cursor + angle, start)
        ):
            angles.append((size + angle, cursor + angle))
        pieces.extend((gap, replacement))
        size += len(gap) + len(replacement)
        cursor = end
        shifts.add(start, end, size)
    result = "".join((*pieces, text[cursor:]))
    destinations = _edited_destination_angles(source, shifts)
    literal = {angle for angle, _ in destinations}
    if destinations:
        angles = sorted(dict(angles + destinations).items())
    # Decide from the surviving text. Separate deletions can both contribute
    # to a tag or autolink after a literal angle bracket. Go from right to
    # left: escaping a later angle can extend the text an earlier one reaches.
    line_starts = _result_line_starts(source, shifts) if angles else {}
    for angle, original in reversed(angles):
        if angle in literal:
            continue
        context = _math_context(source, shifts, original, line_starts, len(result))
        if _tag_or_autolink_after_angle(
            result, angle, math=context, literal=literal
        ) and not _is_escaped(result, angle):
            literal.add(angle)
    cursor = 0
    pieces.clear()
    for angle, original in angles:
        if angle in literal:
            if diagnostics.source_edits is not None and not source.metadata:
                diagnostics.source_edits.append((original, original + 1, "&lt;"))
            pieces.extend((result[cursor:angle], "&lt;"))
            cursor = angle + 1
            diagnostics.warn(
                "html_literal",
                "Tag-like text rendered literally.",
                _location(source.lines, original, metadata=source.metadata),
            )
    return "".join((*pieces, result[cursor:]))


@dataclass(slots=True)
class _EditShifts:
    """Map document offsets outside the applied edits to the edited text."""

    starts: list[int] = field(default_factory=list)
    ends: list[int] = field(default_factory=list)
    result_ends: list[int] = field(default_factory=list)

    def add(self, start: int, end: int, result_end: int) -> None:
        self.starts.append(start)
        self.ends.append(end)
        self.result_ends.append(result_end)

    def result_offset(self, offset: int) -> int | None:
        index = bisect_right(self.starts, offset) - 1
        if index < 0:
            return offset
        if offset < self.ends[index]:
            return None
        return self.result_ends[index] + offset - self.ends[index]

    def surviving(self, offset: int) -> int:
        """Map an offset, or the next surviving one when an edit removed it."""
        index = bisect_right(self.starts, offset) - 1
        if index < 0:
            return offset
        return self.result_ends[index] + max(0, offset - self.ends[index])


def _result_line_starts(source: _SourceMarkup, shifts: _EditShifts) -> dict[int, int]:
    """Map where each projected line resumes after its prefix to the result.

    A removed comment-only line takes its newline with it. The surviving
    newline before it then continues on the line after the removal, so it
    resumes where that line's prefix ends.
    """
    line_starts = {}
    pending = None
    for line_end, resume in sorted(source.math_line_starts.items()):
        mapped = shifts.result_offset(line_end)
        if mapped is None:
            if pending is None or shifts.surviving(line_end) != pending + 1:
                pending = None
                continue
            mapped = pending
        last = shifts.result_offset(resume - 1)
        if last is None:
            pending = mapped
            continue
        line_starts[mapped] = last + 1
        pending = None
    return line_starts


def _translate_markup(
    text: str,
    source: _SourceMarkup,
    edits: list[tuple[int, int, str]],
    diagnostics: _Diagnostics,
) -> None:
    markup = source.markup
    source.math_ranges.sort()
    multiline_offsets = {
        element.start for element in markup if element.scope in source.multiline_scopes
    }
    first_edit = len(edits)
    code_pairs = _code_pairs(markup)
    openings: list[_Opening] = []
    paired_ranges: list[tuple[int, int, int]] = []
    math_comments: dict[tuple[int, int], list[tuple[int, int]]] = {}
    skip_until = -1
    for index, element in enumerate(markup):
        if index <= skip_until:
            continue
        start, end, location = element.start, element.end, element.location
        if index in code_pairs:
            skip_until = code_pairs[index]
            edits.append(
                (
                    start,
                    markup[skip_until].end,
                    _render_code(text, markup, index, skip_until, source),
                )
            )
            continue
        if element.comment == "complete":
            if equation := _enclosing_math(source.math_ranges, start, end):
                math_comments.setdefault(equation, []).append((start, end))
            else:
                edits.append((start, end, _remove_comment(text, element, source)))
        elif element.comment == "unclosed":
            diagnostics.warn(
                "html_unclosed_comment",
                "Unclosed HTML comment rendered as text.",
                location,
            )
            edits.append((start, end, "&lt;!&#45;&#45;"))
        else:
            translated = _translate(
                element, openings, edits, diagnostics, paired_ranges
            )
            if translated is None:
                diagnostics.warn(
                    "html_literal", "Tag-like text rendered literally.", location
                )
                edits.append((start, end, text[start:end].replace("<", "&lt;")))
            elif not openings or openings[-1].offset != start:
                edits.append((start, end, translated))
    for opening in openings:
        diagnostics.warn(
            "html_literal", "Tag-like text rendered literally.", opening.location
        )
        edits.append((opening.offset, opening.offset + 1, "&lt;"))
    ordered = sorted(range(first_edit, len(edits)), key=edits.__getitem__)
    _keep_code_boundaries(text, edits, ordered)
    _keep_emptied_lines(text, source, edits, ordered, multiline_offsets)
    for equation, comments in math_comments.items():
        edits.extend(_math_comment_edits(text, source, equation, comments))
    _escape_brackets(text, source.brackets, paired_ranges, edits)
    _escape_block_starts(source, edits, diagnostics)


def _escape_block_starts(
    source: _SourceMarkup, edits: list[tuple[int, int, str]], diagnostics: _Diagnostics
) -> None:
    """Escape an HTML block start that no edit sanitized.

    A code span or a math comparison can keep it literal inline, but the final
    validation reads the line as an HTML block before any inline rule.
    """
    replacements = iter(sorted(edits))
    replacement = next(replacements, None)
    for position in sorted(source.html_block_starts):
        while replacement is not None and replacement[1] <= position:
            replacement = next(replacements, None)
        if replacement is None or position < replacement[0]:
            edits.append((position, position + 1, "&lt;"))
            diagnostics.warn(
                "html_literal",
                "Tag-like text rendered literally.",
                _location(source.lines, position, metadata=source.metadata),
            )


def _keep_emptied_lines(
    text: str,
    source: _SourceMarkup,
    edits: list[tuple[int, int, str]],
    ordered: list[int],
    multiline_offsets: set[int],
) -> None:
    """Keep continuation lines without masking Markdown revealed by a deletion."""
    by_line: dict[int, list[int]] = {}
    line_ends: dict[int, int] = {}
    joined_line = physical_line = -1
    for index in ordered:
        start, end, replacement = edits[index]
        line = bisect_right(source.lines, start) - 1
        if line != physical_line:
            joined_line = line
        physical_line = bisect_right(source.lines, end - 1) - 1
        if "\n" in replacement:
            joined_line = physical_line
            continue
        by_line.setdefault(joined_line, []).append(index)
        line_ends[joined_line] = source.lines[physical_line + 1]
    for line, indices in by_line.items():
        line_start = source.lines[line]
        prefix = source.line_prefixes.get(line_start, line_start)
        has_margin = bool(text[line_start:prefix].strip())
        anchor = next(
            (index for index in indices if not edits[index][2]),
            None,
        )
        if anchor is None:
            continue
        start, end, _ = edits[anchor]
        empty, indent = _edited_line_shape(
            text, edits, indices, prefix, line_ends[line]
        )
        exposes_code = not empty and (
            indent is not None
            and indent + source.line_indents.get(line_start, 0)
            >= _INDENTED_CODE_COLUMNS
        )
        if exposes_code or (empty and (has_margin or start in multiline_offsets)):
            edits[anchor] = (start, end, _STRUCTURE_SPAN)


def _edited_line_shape(
    text: str,
    edits: list[tuple[int, int, str]],
    indices: list[int],
    prefix: int,
    line_end: int,
) -> tuple[bool, int | None]:
    """Report whether a line emptied and the indentation revealed by removal."""
    cursor = prefix
    indent = 0
    removed = False
    for start, end, replacement in (edits[index] for index in indices):
        gap = text[cursor:start]
        indent += _indent_width(gap)
        if gap.strip() or replacement.strip():
            return False, indent if removed else None
        cursor = end
        removed = True
    remaining = text[cursor:line_end]
    if not remaining.strip():
        return True, None
    return False, indent + _indent_width(remaining) if removed else None


def _indent_width(text: str) -> int:
    margin = _INDENT_MARGIN.match(text)
    if margin is None:
        return 0
    return len(margin[0].expandtabs(_INDENTED_CODE_COLUMNS))


def _keep_code_boundaries(
    text: str, edits: list[tuple[int, int, str]], indices: list[int]
) -> None:
    """Prevent contiguous HTML removals from joining distinct backtick runs."""
    anchor = None
    boundary = -1
    for index in indices:
        start, end, replacement = edits[index]
        if replacement:
            anchor = None
            boundary = -1
            continue
        if start != boundary:
            anchor = index if start and text[start - 1] == "`" else None
        boundary = end
        if anchor is not None and text[end : end + 1] == "`":
            begin, stop, _ = edits[anchor]
            edits[anchor] = (begin, stop, _STRUCTURE_SPAN)
            anchor = None


def _reaches_math_edit(source: _SourceMarkup, text: str, angle: int, edit: int) -> bool:
    # The edit may also follow the closing delimiter: ``$$a<x- y$$ <!---->>``,
    # but not leave the inline block that holds the equation.
    equation = _enclosing_math(source.math_ranges, angle, angle + 1)
    if equation is None or edit >= source.math_block_ends.get(equation, len(text)):
        return False
    # Quote markers of continuation lines are not text of the paragraph.
    tail = _inline_text(text, angle + 1, edit, source.math_line_starts)
    return _ANGLE_REACH.fullmatch(tail) is not None


def _inline_text(text: str, start: int, stop: int, line_starts: dict[int, int]) -> str:
    """Drop the line prefixes that the inline parser does not read."""
    pieces = []
    cursor = start
    newline = text.find("\n", start, stop)
    while newline >= 0:
        pieces.append(text[cursor : newline + 1])
        cursor = min(max(line_starts.get(newline, newline + 1), newline + 1), stop)
        newline = text.find("\n", cursor, stop)
    pieces.append(text[cursor:stop])
    return "".join(pieces)


@dataclass(frozen=True, slots=True)
class _MathContext:
    """Where the equation's last operand ends, and where quoted lines resume."""

    content_end: int | None
    line_starts: dict[int, int]
    block_end: int


def _tag_or_autolink_after_angle(
    text: str, angle: int, *, math: _MathContext | None, literal: set[int]
) -> bool:
    if _AFTER_ANGLE.match(text, angle + 1) and (
        math is None or _tag_after_math_angle(text, angle, literal, math)
    ):
        return True
    match = _ANGLE_DESTINATION.match(text, angle + 1)
    return match is not None and (
        EMAIL_RE.fullmatch(match[0]) is not None
        or AUTOLINK_RE.fullmatch(match[0]) is not None
    )


def _tag_after_math_angle(
    text: str, angle: int, literal: set[int], math: _MathContext
) -> bool:
    """Classify a joined angle in math without searching for a terminator."""
    if text.startswith(("<!", "<?", "</"), angle):
        return True
    # Mirror the inline rule: the last operand of the equation is a
    # comparison, as in ``$$a<b $$``.
    operand = _MATH_END_OPERAND.match(text, angle)
    if operand is not None and operand.end() == math.content_end:
        return False
    # Every candidate is a literal '<', so windows ending at the next '<' never
    # overlap and the whole pass stays linear, even when no '>' follows. An
    # angle escaped later no longer ends the window: fail toward escaping.
    # A later inline block cannot complete the tag.
    next_angle = text.find("<", angle + 1, math.block_end)
    if next_angle in literal:
        return True
    # The inline rule reads a quoted paragraph without its quote markers.
    window = _inline_text(
        text,
        angle,
        math.block_end if next_angle == -1 else next_angle,
        math.line_starts,
    )
    head = _TAG_START.match(window)
    # A quoted value could cross the next '<'.
    if head is None or not _MATH_OPERAND.match(window) or _VALUE_QUOTE.search(window):
        return True
    # Without quotes, both parsers read exactly the window. Keep the
    # comparison unless the service parser raises on a complete tag, or
    # either grammar sees a tag, duplicate attributes included.
    try:
        _parse_tag(window, 0, "", operand=True)
    except ConversionError:
        return True
    offset = head.end()
    while attribute := _TAG_ATTRIBUTE.match(window, offset):
        offset = attribute.end()
    return _TAG_END.match(window, offset) is not None or is_open_tag(window, 0)


def _is_escaped(text: str, offset: int) -> bool:
    start = offset
    while start and text[start - 1] == "\\":
        start -= 1
    return (offset - start) % 2 == 1


def _remove_comment(text: str, element: _Markup, source: _SourceMarkup) -> str:
    start, end = element.start, element.end
    if "\n" not in text[start:end]:
        return ""
    paragraph_end = source.multiline_scopes.get(element.scope, 0)
    if end <= paragraph_end:
        return _STRUCTURE_SPAN
    # Keep separate paragraphs when the comment spans their boundary. Restore
    # the closing line's Markdown prefix if it still has a continuation.
    line_starts = [start + match.end() for match in re.finditer("\n", text[start:end])]
    opening_line = source.lines[bisect_right(source.lines, start) - 1]
    before_opening = text[
        opening_line : source.line_prefixes.get(opening_line, opening_line)
    ]
    leading = _STRUCTURE_SPAN if paragraph_end or before_opening.strip() else ""
    quote_depth = source.quote_prefixes.get(opening_line, (0, []))[0]
    line = line_starts[-1]
    prefix = source.line_prefixes.get(line)
    quote_end = _comment_quote_end(source, line, quote_depth)
    trailing = text[line:quote_end]
    if prefix is not None and prefix <= end - len("-->"):
        margin = text[quote_end:prefix]
        trailing += margin[: len(margin) - len(margin.lstrip(" \t"))] + _STRUCTURE_SPAN
    inside = "".join(
        "\n" + text[line : _comment_quote_end(source, line, quote_depth)]
        for line in line_starts[:-1]
    )
    return leading + inside + "\n" + trailing


def _enclosing_math(
    ranges: list[tuple[int, int]], start: int, end: int
) -> tuple[int, int] | None:
    index = bisect_right(ranges, (start, float("inf"))) - 1
    return ranges[index] if index >= 0 and end <= ranges[index][1] else None


def _math_comment_edits(
    text: str,
    source: _SourceMarkup,
    equation: tuple[int, int],
    comments: list[tuple[int, int]],
) -> list[tuple[int, int, str]]:
    start, end = equation
    delimiter = "$$" if text.startswith("$$", start) else "$"
    body_start, body_end = start + len(delimiter), end - len(delimiter)
    opening_line = source.lines[bisect_right(source.lines, start) - 1]
    quote_depth = source.quote_prefixes.get(opening_line, (0, []))[0]
    groups: list[list[tuple[int, int]]] = []
    for start, end in comments:
        if groups and (
            _math_margin_end(text, source, groups[-1][-1][1], start, quote_depth)
            == start
        ):
            groups[-1].append((start, end))
        else:
            groups.append([(start, end)])
    edits = []
    for index, group in enumerate(groups):
        start, end = group[0][0], group[-1][1]
        begin_line = source.lines[bisect_right(source.lines, start) - 1]
        end_line = source.lines[bisect_right(source.lines, end)]
        prefix = source.line_prefixes.get(begin_line, begin_line)
        if (
            end_line <= body_end
            and text[end_line - 1 : end_line] == "\n"
            and not text[max(body_start, prefix) : start].strip()
            and not text[end:end_line].strip()
        ):
            start, end = max(body_start, begin_line), end_line
        if delimiter == "$":
            # A single-dollar delimiter must touch the body after comment
            # removal. Trim only the edges reached by a removed comment.
            if (
                index == 0
                and _math_margin_end(text, source, body_start, start, quote_depth)
                == start
            ):
                start = body_start
                end = _math_margin_end(text, source, end, body_end, quote_depth)
            if (
                index == len(groups) - 1
                and _math_margin_end(text, source, end, body_end, quote_depth)
                == body_end
            ):
                end = body_end
                start = _math_margin_start(text, source, body_start, start, quote_depth)
        if start != group[0][0] or end != group[-1][1]:
            edits.append((start, end, _math_gap(text, start, end)))
        else:
            edits.extend(
                (begin, stop, _math_gap(text, begin, stop)) for begin, stop in group
            )
    return edits


def _math_gap(text: str, start: int, end: int) -> str:
    """Keep distinct backtick runs apart when a math comment is removed.

    Pandoc reads the equation as TeX, where a space is insignificant, while
    markdown-it, which validates the result, pairs the backtick runs.
    """
    return " " if text[start - 1 : start] == text[end : end + 1] == "`" else ""


def _math_margin_end(
    text: str, source: _SourceMarkup, start: int, end: int, quote_depth: int
) -> int:
    while start < end:
        quote_end = _comment_quote_end(source, start, quote_depth)
        if quote_end > start:
            start = min(end, quote_end)
        elif text[start].isspace():
            start += 1
        else:
            break
    return start


def _math_margin_start(
    text: str, source: _SourceMarkup, start: int, end: int, quote_depth: int
) -> int:
    while end > start:
        if text[end - 1].isspace():
            end -= 1
            continue
        line = source.lines[bisect_right(source.lines, end - 1) - 1]
        if end > _comment_quote_end(source, line, quote_depth):
            break
        end = max(start, line)
    return end


def _comment_quote_end(source: _SourceMarkup, line: int, quote_depth: int) -> int:
    # A quote introduced inside the comment has no effect after removal.
    markers = source.quote_prefixes.get(line, (0, []))[1]
    depth = min(quote_depth, len(markers))
    return markers[depth - 1] if depth else line


def _translate(  # noqa: PLR0911, PLR0912 - fixed tag dispatch
    element: _Markup,
    openings: list[_Opening],
    edits: list[tuple[int, int, str]],
    diagnostics: _Diagnostics,
    paired_ranges: list[tuple[int, int, int]],
) -> str | None:
    tag = element.tag
    if tag is None or tag.name in _LITERAL_CODE:
        return None
    name = tag.name
    if name in _CONTAINERS:
        diagnostics.warn(
            "html_unwrapped",
            "Presentational HTML removed; its content was kept.",
            element.location,
        )
        if name != "summary":
            return ""
    if not tag.closing:
        if name == "img":
            return _image(tag.attributes)
        if not tag.attributes and name in {"br", "hr"}:
            return f"[]{{.markweave-html-{name}}}"
        if name == "a":
            prefix = _anchor(tag.attributes)
            if prefix is None:
                return None
            if tag.self_closing:
                return prefix if "href" not in tag.attributes else None
            openings.append(
                _Opening(tag, element.start, element.scope, prefix, element.location)
            )
            return ""
        if (
            name in _FORMATS
            and not tag.self_closing
            and (not tag.attributes or name == "summary")
        ):
            openings.append(
                _Opening(tag, element.start, element.scope, location=element.location)
            )
            return ""
        return None
    if not openings or openings[-1].tag.name != name:
        return None
    opening = openings[-1]
    # Native spans and links cannot cross into another Markdown inline block.
    if opening.scope != element.scope:
        return None
    openings.pop()
    if name == "a":
        href = opening.tag.attributes.get("href")
        begin = opening.prefix + ("[" if href is not None else "")
        end = (
            f"]({_destination(opening.tag.attributes, 'href')})"
            if href is not None
            else ""
        )
    else:
        begin, end = _format_pair(name)
    if begin.endswith("["):
        paired_ranges.append((opening.tag.end, element.start, element.scope))
    edits.append((opening.offset, opening.tag.end, begin))
    return end


def _unbalanced_brackets(
    text: str, brackets: list[tuple[int, int]], pairs: list[tuple[int, int, int]]
) -> set[int]:
    """Escape unmatched delimiters without trying to parse Pandoc attributes."""
    # Paired HTML spans are nested or disjoint. A bare bracket belongs to the
    # innermost open span, so nested spans never rescan the same delimiters.
    close, open_, bracket = range(3)
    events = [(scope, position, bracket) for position, scope in set(brackets)]
    for start, end, scope in pairs:
        if start < end:
            events.extend(((scope, start, open_), (scope, end, close)))
    unmatched: set[int] = set()
    spans: list[list[int]] = []
    for _, position, kind in sorted(events):
        if kind == open_:
            spans.append([])
        elif kind == close:
            unmatched.update(spans.pop())
        elif spans:
            openings = spans[-1]
            if text[position] == "[":
                openings.append(position)
            elif openings:
                openings.pop()
            else:
                unmatched.add(position)
    return unmatched


def _escape_brackets(
    text: str,
    brackets: list[tuple[int, int]],
    pairs: list[tuple[int, int, int]],
    edits: list[tuple[int, int, str]],
) -> None:
    remaining = sorted(_unbalanced_brackets(text, brackets, pairs))
    replacements = iter(sorted(edits))
    replacement = next(replacements, None)
    for position in remaining:
        while replacement is not None and replacement[1] <= position:
            replacement = next(replacements, None)
        if replacement is None or position < replacement[0]:
            edits.append((position, position + 1, _literal(text[position])))


def sanitize_html(
    markdown: str,
    *,
    policy: HtmlPolicy = "sanitize",
    metadata: bool = False,
    source_edits: list[tuple[int, int, str]] | None = None,
) -> tuple[str, tuple[str, ...]]:
    diagnostics = _Diagnostics(source_edits=source_edits)
    result = _rewrite(markdown, diagnostics, policy=policy, metadata=metadata)
    return result, tuple(diagnostics.warnings.values())
