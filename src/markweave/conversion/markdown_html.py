"""Linear-time raw HTML rules for every markdown-it parser the service uses.

markdown-it-py matches an opening tag with the ``open_tag`` regular expression.
It backtracks exponentially when a Unicode space, such as U+00A0, can both
continue an unquoted attribute value and separate two attributes. This module
replaces the ``html_inline`` rule and the type-7 start condition of the
``html_block`` rule with an automaton that follows every state of the same
grammar at once. Every other HTML construct keeps markdown-it's own matching.

Since 4.4, markdown-it-py avoids the backtracking by accepting only ASCII
whitespace inside a tag. The automaton deliberately keeps the wider ``\\s``
grammar of earlier versions: the sanitizer and the browser packager share it, and
reading more text as a tag only escapes or rejects more.

A unit test compares markdown-it-py's ``open_tag``, ``close_tag``, and
``HTML_SEQUENCES`` with the literals this module was verified against, so an
update that changes them fails until the module is reviewed.

The module depends only on markdown-it-py, so the lightweight packaging client
can share it with the service.
"""

from __future__ import annotations

import re
from functools import lru_cache

from markdown_it import MarkdownIt
from markdown_it.common.html_re import HTML_OPEN_CLOSE_TAG_STR, close_tag
from markdown_it.common.utils import isLinkOpen
from markdown_it.rules_block import StateBlock
from markdown_it.rules_block.html_block import HTML_SEQUENCES, html_block
from markdown_it.rules_inline import StateInline, html_inline

# States of the CommonMark open-tag automaton, as bit flags.
_AFTER_VALUE, _SPACE, _NAME, _NAME_SPACE, _EQUALS = 1, 2, 4, 8, 16
_UNQUOTED, _SINGLE, _DOUBLE, _SLASH, _CLOSED = 32, 64, 128, 256, 512
# Character kinds, as bit flags. A character can have several kinds.
_IS_SPACE, _IS_NAME_START, _IS_NAME, _IS_UNQUOTED = 1, 2, 4, 8
_IS_EQUALS, _IS_APOSTROPHE, _IS_QUOTE, _IS_SLASH, _IS_GREATER = 16, 32, 64, 128, 256
_NOT_APOSTROPHE, _NOT_QUOTE = 512, 1024
_CAN_END = _AFTER_VALUE | _SPACE | _NAME | _NAME_SPACE | _UNQUOTED
# The open tag, with Unicode \s: name, then (\s+ name (\s* = \s* value)?)*, \s* /? >.
_OPEN_TAG_MOVES = (
    (_CAN_END, _IS_SPACE, _SPACE),
    (_NAME | _NAME_SPACE, _IS_SPACE, _NAME_SPACE),
    (_SPACE | _NAME_SPACE, _IS_NAME_START, _NAME),
    (_NAME, _IS_NAME, _NAME),
    (_NAME | _NAME_SPACE, _IS_EQUALS, _EQUALS),
    (_EQUALS, _IS_SPACE, _EQUALS),
    (_EQUALS, _IS_APOSTROPHE, _SINGLE),
    (_EQUALS, _IS_QUOTE, _DOUBLE),
    (_EQUALS | _UNQUOTED, _IS_UNQUOTED, _UNQUOTED),
    (_SINGLE, _IS_APOSTROPHE, _AFTER_VALUE),
    (_SINGLE, _NOT_APOSTROPHE, _SINGLE),
    (_DOUBLE, _IS_QUOTE, _AFTER_VALUE),
    (_DOUBLE, _NOT_QUOTE, _DOUBLE),
    (_CAN_END, _IS_SLASH, _SLASH),
    (_CAN_END | _SLASH, _IS_GREATER, _CLOSED),
)
_TAG_NAME = re.compile(r"<[A-Za-z][A-Za-z0-9-]*")
_ATTRIBUTE_NAME_START = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_:"
)
_ATTRIBUTE_NAME_CHARACTER = _ATTRIBUTE_NAME_START | frozenset("0123456789.-")
_NOT_UNQUOTED = frozenset("\"'=<>`")
_ASCII_LETTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")
_CLOSE_TAG = re.compile(close_tag)
# markdown-it tries its HTML block start conditions in order and the type-7
# condition (a complete open or close tag alone on its line) comes last.
_TYPE_7 = HTML_OPEN_CLOSE_TAG_STR + "\\s*$"
_BLOCK_TERMINATORS = ["paragraph", "reference", "blockquote"]


def _earlier_sequences() -> tuple[re.Pattern[str], ...]:
    *earlier, (last, _, _) = HTML_SEQUENCES
    if last.pattern != _TYPE_7:
        message = "markdown-it HTML block sequences changed; review the T174 rule."
        raise RuntimeError(message)
    return tuple(start for start, _, _ in earlier)


_EARLIER_SEQUENCES = _earlier_sequences()


@lru_cache(maxsize=1024)
def _open_tag_kind(character: str) -> int:
    return (
        (_IS_SPACE if character.isspace() else 0)
        | (_IS_NAME_START if character in _ATTRIBUTE_NAME_START else 0)
        | (_IS_NAME if character in _ATTRIBUTE_NAME_CHARACTER else 0)
        | (_IS_UNQUOTED if character > " " and character not in _NOT_UNQUOTED else 0)
        | {"=": _IS_EQUALS, "/": _IS_SLASH, ">": _IS_GREATER}.get(character, 0)
        | (_IS_APOSTROPHE if character == "'" else _NOT_APOSTROPHE)
        | (_IS_QUOTE if character == '"' else _NOT_QUOTE)
    )


@lru_cache(maxsize=4096)
def _open_tag_step(states: int, kind: int) -> int:
    following = 0
    for source, needed, target in _OPEN_TAG_MOVES:
        if states & source and kind & needed:
            following |= target
    return following


def open_tag_end(text: str, start: int) -> int | None:
    """Return where the open tag at ``start`` ends, if any.

    Follow every state of the grammar at once, so the work is linear in the
    length of the candidate. Every successful path agrees on which quotes open
    and close values, so the first ``>`` outside a quoted value is the only
    possible end, which is also the end of the regular expression's match.
    """
    head = _TAG_NAME.match(text, start)
    if head is None:
        return None
    states = _AFTER_VALUE
    # Index instead of slicing: an early stop must also bound the work.
    for index in range(head.end(), len(text)):
        states = _open_tag_step(states, _open_tag_kind(text[index]))
        if states & _CLOSED:
            return index + 1
        if not states:
            return None
    return None


def is_open_tag(text: str, start: int) -> bool:
    """Whether an open tag starts at ``start``, in linear time."""
    return open_tag_end(text, start) is not None


def html_inline_linear(state: StateInline, silent: bool) -> bool:
    """Run markdown-it's ``html_inline`` rule with a linear open-tag match."""
    src, pos = state.src, state.pos
    if (
        not state.md.options.get("html", None)
        or src[pos] != "<"
        or pos + 2 >= state.posMax
        or src[pos + 1] not in _ASCII_LETTERS
    ):
        # Closing tags, comments, processing instructions, declarations, and
        # CDATA keep markdown-it's own linear alternatives of the tag pattern.
        return html_inline(state, silent)
    end = open_tag_end(src, pos)
    if end is None:
        return False
    if not silent:
        token = state.push("html_inline", "", 0)
        token.content = src[pos:end]
        # Closing tags, ``</a>`` included, stay with markdown-it's own rule.
        if isLinkOpen(token.content):
            state.linkLevel += 1
    state.pos = end
    return True


def interrupts_paragraph(state: StateBlock, line: int) -> bool:
    """Whether ``line`` starts an HTML block that can interrupt a paragraph.

    Only the start conditions before type 7 can interrupt one.
    """
    if state.is_code_block(line):
        return False
    pos = state.bMarks[line] + state.tShift[line]
    text = state.src[pos : state.eMarks[line]]
    return text.startswith("<") and any(
        start.search(text) for start in _EARLIER_SEQUENCES
    )


def is_type_7_start(line: str) -> bool:
    """Whether a line at a block start is a standalone HTML tag."""
    end = open_tag_end(line, 0)
    if end is None:
        closing = _CLOSE_TAG.match(line)
        if closing is None:
            return False
        end = closing.end()
    # The line holds no newline, so ``\s*$`` means only spaces remain.
    return not line[end:] or line[end:].isspace()


def html_block_linear(
    state: StateBlock, startLine: int, endLine: int, silent: bool
) -> bool:
    """Run markdown-it's ``html_block`` rule with a linear type-7 start test."""
    pos = state.bMarks[startLine] + state.tShift[startLine]
    line = state.src[pos : state.eMarks[startLine]]
    if (
        state.is_code_block(startLine)
        or not state.md.options.get("html", None)
        or not line.startswith("<")
        or any(start.search(line) for start in _EARLIER_SEQUENCES)
    ):
        # markdown-it stops at the first matching condition, before type 7.
        return html_block(state, startLine, endLine, silent)
    # A type-7 block cannot interrupt a paragraph.
    if silent or not is_type_7_start(line):
        return False
    # A type-7 block ends before the first blank line or outdented line.
    nextLine = startLine + 1
    while nextLine < endLine and state.sCount[nextLine] >= state.blkIndent:
        begin = state.bMarks[nextLine] + state.tShift[nextLine]
        if begin == state.eMarks[nextLine]:
            break
        nextLine += 1
    state.line = nextLine
    token = state.push("html_block", "", 0)
    token.map = [startLine, nextLine]
    token.content = state.getLines(startLine, nextLine, state.blkIndent, True)
    return True


def linear_html_plugin(md: MarkdownIt) -> None:
    """Replace the raw HTML rules of ``md`` in place, keeping their enabled state."""
    md.inline.ruler.at("html_inline", html_inline_linear)
    md.block.ruler.at(
        "html_block", html_block_linear, {"alt": list(_BLOCK_TERMINATORS)}
    )
