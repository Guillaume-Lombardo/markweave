"""Pandoc block boundaries that can hide HTML from the source sanitizer."""

import re
from collections.abc import Callable
from functools import wraps

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock, hr
from mdit_py_plugins.deflist import deflist_plugin

from markweave.conversion.markdown_html import interrupts_paragraph, is_type_7_start

_SPACED_BULLET = re.compile(r"[-*][ \t]")
_MAX_LIST_PADDING = 4
_ALPHA_OR_ROMAN = r"(?:[^\W\d_]|[IVXLCDMivxlcdm]{2,9})"
_FANCY_MARKER = re.compile(
    rf"(?:\((?P<wrapped>[0-9]{{1,9}}|{_ALPHA_OR_ROMAN})\)"
    rf"|(?P<bare>{_ALPHA_OR_ROMAN})(?P<delimiter>[.)]))(?=[ \t]|$)"
)
_INDENTED_CODE = 4
_ROMAN = re.compile(r"M{0,8}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")


type _BlockRule = Callable[[StateBlock, int, int, bool], bool]


def _lazy_line(state: StateBlock, line: int) -> bool:
    """Whether a line can only continue a paragraph lazily, as Pandoc reads it.

    An outer quote marks its lazy continuation lines with a negative indent.
    It has already found that no block starts there; markdown-it's paragraph
    rule skips such lines, but the rules of a nested quote test them again.

    CommonMark also tests block starts on a line left of a list item relative
    to the last matched container. Indented code cannot interrupt a paragraph,
    so Pandoc reads such a line as a lazy continuation. markdown-it measures
    from the unmatched item instead and lets a quote, an HTML block, or
    another block interrupt the paragraph.
    """
    columns = state.sCount[line]
    return columns < 0 or (
        state.listIndent >= 0
        and columns < state.blkIndent
        and columns - state.listIndent >= _INDENTED_CODE
    )


def _guard_lazy_line(rule: _BlockRule) -> _BlockRule:
    @wraps(rule)
    def guarded(state: StateBlock, start: int, end: int, silent: bool) -> bool:
        # Rules run silently only to test whether a block starts and ends
        # the current paragraph, quote line, or list.
        if silent and _lazy_line(state, start):
            return False
        return rule(state, start, end, silent)

    return guarded


def _thematic_break(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """Give Pandoc's fancy-list rule precedence over spaced bullet breaks."""
    offset = state.bMarks[start] + state.tShift[start]
    return not _SPACED_BULLET.match(state.src, offset) and hr(state, start, end, silent)


def _list_label(label: str) -> bool:
    cased = label.islower() or label.isupper()
    return label.isdecimal() or (
        cased and (len(label) == 1 or _ROMAN.fullmatch(label.upper()) is not None)
    )


def fancy_list_marker(text: str) -> bool:
    """Whether text starts with a list marker that only Pandoc reads.

    These are Roman, alphabetic, and parenthesized ordered list markers. A
    single-letter marker follows Python's Unicode tables; the image-reference
    parity fixture records where the browser's tables differ.
    """
    marker = _FANCY_MARKER.match(text)
    return marker is not None and _list_label(marker["wrapped"] or marker["bare"])


def _fancy_item(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """Project one of Pandoc's non-CommonMark ordered list items."""
    if state.is_code_block(start):
        return False
    offset = state.bMarks[start] + state.tShift[start]
    stop = state.eMarks[start]
    marker = _FANCY_MARKER.match(state.src, offset, stop)
    if marker is None:
        return False
    label = marker["wrapped"] or marker["bare"]
    decimal = label.isdecimal()
    if not _list_label(label):
        return False
    after_marker = marker.end()
    content = state.skipSpaces(after_marker)
    spaces = content - after_marker
    if marker["delimiter"] == "." and label.isupper() and spaces == 1:
        return False
    if silent:
        # An outdented marker can end the current item. Within a paragraph,
        # only a nonempty decimal item starting at one can interrupt it.
        return state.sCount[start] < state.blkIndent or (
            decimal and int(label) == 1 and content < stop
        )

    item = state.push("list_item_open", "li", 1)
    item.map = [start, start + 1]
    parent, indent, list_indent = state.parentType, state.blkIndent, state.listIndent
    shift, columns = state.tShift[start], state.sCount[start]
    marker_columns = columns + after_marker - offset
    # Expand only the whitespace after the marker at its actual tab stop.
    tab_offset = (state.bsCount[start] + marker_columns) % 4
    padding = " " * tab_offset + state.src[after_marker:content]
    width = len(padding.expandtabs(4)) - tab_offset
    state.blkIndent = marker_columns + (
        width if content < stop and width <= _MAX_LIST_PADDING else 1
    )
    state.listIndent = indent
    state.tShift[start] = content - state.bMarks[start]
    state.sCount[start] = marker_columns + width
    state.parentType = "list"
    try:
        if content == stop and state.isEmpty(start + 1):
            state.line = min(start + 2, end)
        else:
            state.md.block.tokenize(state, start, end)
    finally:
        state.tShift[start], state.sCount[start] = shift, columns
        state.parentType, state.blkIndent, state.listIndent = (
            parent,
            indent,
            list_indent,
        )
    item.map[1] = state.line
    state.push("list_item_close", "li", -1)
    return True


def _outdented_html(state: StateBlock, start: int, _end: int, silent: bool) -> bool:
    """Stop a lazy continuation at a standalone HTML block in a parent container."""
    if not silent or state.is_code_block(start):
        return False
    if state.parentType != "blockquote" and state.sCount[start] >= state.blkIndent:
        return False
    offset = state.bMarks[start] + state.tShift[start]
    if not state.src.startswith("<", offset):
        return False
    starts_block = interrupts_paragraph(state, start) or is_type_7_start(
        state.src[offset : state.eMarks[start]]
    )
    boundaries = state.env.get("outdented_html")
    if starts_block and boundaries is not None:
        boundaries[offset] = start
    return starts_block


def _definition_list_indent(
    state: StateBlock, start: int, _end: int, _silent: bool
) -> bool:
    """Keep indented continuations at the definition's actual marker width."""
    if state.parentType != "deflist" or state.tokens[-1].type != "dd_open":
        return False
    # The plugin starts at two columns for ':' and one space. Pandoc uses
    # up to four spaces after the marker, then treats extra padding as code.
    padding = state.sCount[start] - state.blkIndent
    if 0 < padding < _MAX_LIST_PADDING:
        # Leave the body to the following rules. The deflist plugin restores both indents.
        state.ddIndent = state.blkIndent = state.sCount[start]
    return False


def pandoc_html_block_boundaries(parser: MarkdownIt) -> None:
    """Apply Pandoc's block boundaries during source scanning and validation."""
    ruler = parser.block.ruler
    ruler.at(
        "hr", _thematic_break, {"alt": ["paragraph", "reference", "blockquote", "list"]}
    )
    ruler.before(
        "list",
        "pandoc_fancy_item",
        _fancy_item,
        {"alt": ["paragraph", "reference", "blockquote"]},
    )
    ruler.before(
        "html_block",
        "pandoc_outdented_html",
        _outdented_html,
        {"alt": ["paragraph", "blockquote"]},
    )
    parser.use(deflist_plugin)
    ruler.before("table", "pandoc_definition_indent", _definition_list_indent)
    # Guard every rule that can end a paragraph, including those of earlier
    # plugins. Apply this plugin after any other plugin that adds such a rule.
    for rule in ruler.__rules__:
        if rule.alt:
            rule.fn = _guard_lazy_line(rule.fn)
    ruler.__cache__ = None
