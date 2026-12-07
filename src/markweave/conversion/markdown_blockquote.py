"""Bound markdown-it blockquote lookahead without changing its grammar."""

from __future__ import annotations

from contextvars import ContextVar
from typing import SupportsIndex, cast, overload

from markdown_it import MarkdownIt
from markdown_it.parser_block import ParserBlock
from markdown_it.rules_block import StateBlock, blockquote
from markdown_it.token import Token
from markdown_it.utils import EnvType

from markweave.conversion.errors import ConversionErrorDetail, validation_error

DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS = 256
_MAX_SCAN_FACTOR = 32
blockquote_max_line_visits = ContextVar(
    "blockquote_max_line_visits", default=DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS
)


class _LineEnds(list[int]):
    """Count probes of each physical line throughout one block parse."""

    def __init__(self, state: _QuoteState) -> None:
        super().__init__(state.eMarks)
        self.original = state.eMarks
        self.visits = [0] * len(self)
        self.last_scan = [0] * len(self)
        self.scan = 0
        self.scan_count = 0
        self.limit = blockquote_max_line_visits.get()
        self.remaining = _MAX_SCAN_FACTOR * (len(state.src) + 1)
        self.report_line = state.report_line

    def start_scan(self) -> int:
        previous = self.scan
        self.scan_count += 1
        self.scan = self.scan_count
        return previous

    @overload
    def __getitem__(self, index: SupportsIndex, /) -> int: ...

    @overload
    def __getitem__(self, index: slice, /) -> list[int]: ...

    def __getitem__(self, index: SupportsIndex | slice, /) -> int | list[int]:
        if isinstance(index, slice):
            return super().__getitem__(index)
        line = index.__index__()
        end = super().__getitem__(line)
        if line < 0:
            line += len(self)
        # Terminator rules can read the same offset several times while the
        # blockquote rule is still inspecting that line in this traversal.
        if self.last_scan[line] == self.scan:
            return end
        self.last_scan[line] = self.scan
        self.visits[line] += 1
        # Line ends are immutable even while the parser strips container prefixes.
        previous_end = self.original[line - 1] if line else -1
        self.remaining -= max(1, end - previous_end)
        if self.visits[line] > self.limit or self.remaining < 0:
            raise validation_error(
                "Markdown blockquote parsing exceeded the complexity limit. "
                "Split the surrounding quotation into separate blocks or simplify its nesting.",
                category="markdown_blockquote_complexity",
                location=(line + 1, None) if self.report_line else None,
                detail=ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY,
            )
        return end


class _QuoteState(StateBlock):
    quote_line_ends: _LineEnds | None = None
    report_line: bool


class _BoundedBlockParser(ParserBlock):
    def __init__(self, original: ParserBlock, *, report_line: bool) -> None:
        self.ruler = original.ruler
        self._report_line = report_line

    def parse(
        self, src: str, md: MarkdownIt, env: EnvType, outTokens: list[Token]
    ) -> list[Token] | None:
        if not src:
            return None
        state = _QuoteState(src, md, env, outTokens)
        state.report_line = self._report_line
        self.tokenize(state, state.line, state.lineMax)
        return state.tokens

    def tokenize(self, state: StateBlock, startLine: int, endLine: int) -> None:
        ends = state.eMarks
        if not isinstance(ends, _LineEnds):
            super().tokenize(state, startLine, endLine)
            return
        # A quote also uses tokenize() for its body. Let unrelated block
        # rules read line ends normally, while inner quotes reuse the budget.
        state.eMarks = ends.original
        try:
            super().tokenize(state, startLine, endLine)
        finally:
            state.eMarks = ends


def _bounded_blockquote(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    offset = state.bMarks[start] + state.tShift[start]
    if silent or not state.src.startswith(">", offset) or state.is_code_block(start):
        return blockquote(state, start, end, silent)

    # The upstream rule reads eMarks before scanning each line, including lazy
    # continuations. Nested block parsing and later quotes share these counters.
    # This bounds repeated scans by the source length even if tokenization
    # returns before the end of the range the rule just inspected.
    quote_state = cast("_QuoteState", state)
    original = state.eMarks
    if quote_state.quote_line_ends is None:
        quote_state.quote_line_ends = _LineEnds(quote_state)
    ends = quote_state.quote_line_ends
    previous_scan = ends.start_scan()
    state.eMarks = ends
    try:
        return blockquote(state, start, end, silent)
    finally:
        ends.scan = previous_scan
        state.eMarks = original


def bounded_blockquote_plugin(md: MarkdownIt, *, report_line: bool = True) -> None:
    """Apply the same lookahead limit to any service parser preset."""
    md.block = _BoundedBlockParser(md.block, report_line=report_line)
    md.block.ruler.at(
        "blockquote",
        _bounded_blockquote,
        {"alt": ["paragraph", "reference", "blockquote", "list"]},
    )
