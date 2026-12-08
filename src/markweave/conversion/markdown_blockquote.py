"""Bound markdown-it blockquote lookahead without changing its grammar."""

from __future__ import annotations

import os
from collections.abc import Callable, Generator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from math import isfinite
from time import thread_time
from typing import Never, SupportsIndex, cast, overload

from markdown_it import MarkdownIt
from markdown_it.parser_block import ParserBlock
from markdown_it.rules_block import StateBlock, blockquote
from markdown_it.token import Token
from markdown_it.utils import EnvType

from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorDetail,
    validation_error,
)

DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS = 256
DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS = 3.0
MAX_BLOCKQUOTE_LINE_VISITS = 65_536
_VISIT_SETTING = "MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS"
_TIME_SETTING = "MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS"
_MAX_SCAN_FACTOR = 32
_MIN_SCAN_BUDGET = 4_000_000
_MIN_LINE_COST = 16
_CLOCK_CHECK_INTERVAL = 256
blockquote_max_line_visits = ContextVar(
    "blockquote_max_line_visits", default=DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS
)


@dataclass(slots=True)
class _TimeBudget:
    remaining: float = DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS


@dataclass(slots=True)
class _Scan:
    number: int
    furthest_line: int
    started: float = 0.0
    charged: float = 0.0


_blockquote_time_budget: ContextVar[_TimeBudget | None] = ContextVar(
    "blockquote_time_budget", default=None
)


class _BlockquoteLimits(AbstractContextManager[None]):
    def __init__(self, line_visits: int, timeout_seconds: float) -> None:
        self._line_visits = line_visits
        self._timeout_seconds = timeout_seconds

    def __enter__(self) -> None:
        self._visits = blockquote_max_line_visits.set(self._line_visits)
        self._time = _blockquote_time_budget.set(_TimeBudget(self._timeout_seconds))

    def __exit__(self, *_exception: object) -> None:
        _blockquote_time_budget.reset(self._time)
        blockquote_max_line_visits.reset(self._visits)


def blockquote_limits(
    line_visits: int, timeout_seconds: float, *, reuse_existing: bool = False
) -> AbstractContextManager[None]:
    """Share blockquote lookahead CPU time across one conversion operation."""
    if reuse_existing and _blockquote_time_budget.get() is not None:
        return nullcontext()
    # A generator-based context manager would try to rewrite the traceback of
    # a frozen CliError raised while preparing or publishing a document.
    return _BlockquoteLimits(line_visits, timeout_seconds)


def configured_blockquote_limits() -> AbstractContextManager[None]:
    """Load CLI limits without requiring the server extra, or reuse an active budget."""
    if _blockquote_time_budget.get() is not None:
        return nullcontext()
    try:
        visits = int(
            _cli_setting(_VISIT_SETTING, str(DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS))
        )
        if not 1 <= visits <= MAX_BLOCKQUOTE_LINE_VISITS:
            raise ValueError
    except ValueError:
        raise _invalid_cli_setting(_VISIT_SETTING) from None
    try:
        timeout = float(
            _cli_setting(_TIME_SETTING, str(DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS))
        )
        if not isfinite(timeout) or timeout <= 0:
            raise ValueError
    except ValueError:
        raise _invalid_cli_setting(_TIME_SETTING) from None
    return blockquote_limits(visits, timeout)


def _cli_setting(name: str, default: str) -> str:
    legacy = name.replace("MARKWEAVE_", "MD_CONVERTER_", 1)
    if any(key.upper() == legacy for key in os.environ):
        raise validation_error(
            f"Legacy configuration variable {legacy} was removed. Use {name}.",
            category="configuration_invalid",
        )
    values = {value for key, value in os.environ.items() if key.upper() == name}
    if len(values) > 1:
        raise _invalid_cli_setting(name)
    return next(iter(values), default)


def _invalid_cli_setting(name: str) -> ConversionError:
    return validation_error(
        f"Invalid blockquote configuration: {name}.",
        category="configuration_invalid",
    )


@contextmanager
def blockquote_error_locations(
    source_lines: Sequence[int] | Callable[[int], int],
) -> Generator[None]:
    """Report a normalized document's blockquote errors on its original lines."""
    try:
        yield
    except ConversionError as error:
        if error.detail is not ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY:
            raise
        if error.location is None:
            raise
        line, column = error.location
        if isinstance(source_lines, Sequence):
            if not 1 <= line <= len(source_lines):
                raise
            original = source_lines[line - 1]
        else:
            original = source_lines(line)
        raise validation_error(
            error.reason,
            category=error.category,
            location=(original, column),
            detail=error.detail,
        ) from None


class _LineEnds(list[int]):
    """Count probes of each physical line throughout one block parse."""

    def __init__(self, state: _QuoteState) -> None:
        super().__init__(state.eMarks)
        self.original = state.eMarks
        self.visits = [0] * len(self)
        self.last_scan = [0] * len(self)
        self.scan = _Scan(0, 0)
        self.scan_count = 0
        self.limit = blockquote_max_line_visits.get()
        default_work = max(_MIN_SCAN_BUDGET, _MAX_SCAN_FACTOR * len(state.src))
        self.remaining = (
            default_work
            * max(self.limit, DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS)
            // DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS
        )
        # A stricter per-line limit applies immediately. Default and higher
        # limits allow the same initial work before enforcing the per-line cap.
        self.line_limit_threshold = self.remaining
        if self.limit >= DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS:
            self.line_limit_threshold -= _MIN_SCAN_BUDGET
        self.time_budget = _blockquote_time_budget.get() or _TimeBudget()
        self.deadline = 0.0
        self.visits_until_clock_check = _CLOCK_CHECK_INTERVAL
        self.report_line = state.report_line

    def start_scan(self, line: int) -> _Scan:
        previous = self.scan
        self.scan_count += 1
        self.scan = _Scan(self.scan_count, line)
        return previous

    def start_timing(self) -> None:
        self.scan.started = thread_time()
        self.deadline = self.scan.started + self.time_budget.remaining

    def stop_timing(self) -> None:
        elapsed = thread_time() - self.scan.started
        self.scan.charged += elapsed
        self.time_budget.remaining -= elapsed

    def exhausted(self, line: int) -> Never:
        raise validation_error(
            "Markdown blockquote parsing exceeded the complexity limit. "
            "Split the surrounding quotation into separate blocks or simplify its nesting.",
            category="markdown_blockquote_complexity",
            location=(line + 1, None) if self.report_line else None,
            detail=ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY,
        )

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
        scan = self.scan
        if self.last_scan[line] == scan.number:
            return end
        self.last_scan[line] = scan.number
        scan.furthest_line = max(scan.furthest_line, line)
        self.visits[line] += 1
        # Line ends are immutable even while the parser strips container prefixes.
        previous_end = self.original[line - 1] if line else -1
        self.remaining -= max(_MIN_LINE_COST, end - previous_end)
        if self.remaining < 0 or (
            self.visits[line] > self.limit
            and self.remaining < self.line_limit_threshold
        ):
            self.exhausted(line)
        self.visits_until_clock_check -= 1
        if self.visits_until_clock_check == 0:
            self.visits_until_clock_check = _CLOCK_CHECK_INTERVAL
            if thread_time() >= self.deadline:
                self.exhausted(line)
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
        # Parsing the quoted body includes ordinary block rules. Pause the
        # outer scan's accounting; nested quotes time their own scans.
        ends.stop_timing()
        state.eMarks = ends.original
        try:
            if ends.time_budget.remaining <= 0:
                ends.exhausted(startLine)
            super().tokenize(state, startLine, endLine)
        finally:
            state.eMarks = ends
            ends.start_timing()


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
    previous_scan = ends.start_scan(start)
    scan = ends.scan
    ends.start_timing()
    state.eMarks = ends
    try:
        matched = blockquote(state, start, end, silent)
    finally:
        ends.stop_timing()
        ends.scan = previous_scan
        state.eMarks = original
    if ends.time_budget.remaining <= 0:
        ends.exhausted(start)
    # A fully consumed scan made linear progress through the input. The first
    # unconsumed line can be the terminator. Keep the charge for scans that
    # looked further, since a later rule can traverse the same lines again.
    if scan.furthest_line <= state.line:
        ends.time_budget.remaining += scan.charged
    return matched


def bounded_blockquote_plugin(md: MarkdownIt, *, report_line: bool = True) -> None:
    """Apply the same lookahead limit to any service parser preset."""
    md.block = _BoundedBlockParser(md.block, report_line=report_line)
    md.block.ruler.at(
        "blockquote",
        _bounded_blockquote,
        {"alt": ["paragraph", "reference", "blockquote", "list"]},
    )
