"""Neutralize nested footnote references before Pandoc reads the Markdown.

Pandoc's CommonMark reader copies a note's body at every reference while it
parses. A reference inside a note to itself, directly or through other notes,
therefore expands without bound, and one note referenced many times multiplies
its body. Both happen before Pandoc writes any output, so the defense must run
on the Markdown source.

The scanner is linear and deliberately over-approximates the footnote grammar
of Pandoc 3.10.2:

- a definition starts with ``[^label]:`` on a line, after optional blockquote
  and list markers, and its region extends through lazy continuation lines and
  every indented line after a blank line;
- labels match as Pandoc matches them: Unicode case folding with whitespace
  collapsed;
- every reference inside a definition region whose label is defined becomes
  literal text (``\\[^label]``). Pandoc already renders such a reference as an
  empty string, so the only visible change is the restored literal text;
- references inside fenced code and code spans are left alone.

Treating too much text as a definition only turns a reference into literal
text. The Pandoc heap cap remains the backstop for any construct the scanner
misses. The pinned reader does not enable ``inline_notes``, so ``^[...]`` is
ordinary text and the references it contains are top-level references.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from markweave.conversion.errors import ConversionError, diagnostic, validation_error

DEFAULT_FOOTNOTE_EXPANSION_MAX_BYTES = 8 * 1024 * 1024
FOOTNOTE_NESTED_CATEGORY = "footnote_nested"
FOOTNOTE_NESTED_MESSAGE = "A footnote reference inside a footnote was kept as text."
FOOTNOTE_EXPANSION_CATEGORY = "footnote_expansion"
FOOTNOTE_EXPANSION_MESSAGE = (
    "Repeated footnote references exceed the configured conversion limits. "
    "Reference each long footnote once."
)

_LABEL = r"\[\^(?P<label>(?:[^\[\]\\\n]|\\[^\n]){1,999})\]"
_REFERENCE = re.compile(_LABEL)
_CONTAINER = r"(?P<prefix>(?:[ \t]*(?:>|[-+*](?=[ \t])|\d{1,9}[.)](?=[ \t])))*[ \t]*)"
_DEFINITION = re.compile(_CONTAINER + _LABEL + ":")
_NESTED_DEFINITION = re.compile(r"[ \t]*" + _LABEL + ":")
_FENCE = re.compile(
    r"(?P<prefix>(?:[ \t]*(?:>|[-+*](?=[ \t])|\d{1,9}[.)](?=[ \t])))*)"
    r"(?P<indent>[ \t]*)(?P<fence>`{3,}(?=[^`\n]*$)|~{3,})"
)
_WHITESPACE = re.compile(r"\s+")
_BACKTICKS = re.compile(r"`+")
_TOP_LEVEL_FENCE_INDENT = 3
_NOTE_FENCE_INDENT = 7

footnote_expansion_max_bytes = ContextVar(
    "footnote_expansion_max_bytes", default=DEFAULT_FOOTNOTE_EXPANSION_MAX_BYTES
)


@contextmanager
def footnote_expansion_limit(max_bytes: int) -> Generator[None]:
    """Bound repeated footnote copies to the largest admitted Markdown source."""

    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("Footnote expansion limit must be a positive integer")
    token = footnote_expansion_max_bytes.set(max_bytes)
    try:
        yield
    finally:
        footnote_expansion_max_bytes.reset(token)


def footnote_label(label: str) -> str:
    """Return the key Pandoc uses to match a footnote reference to its note."""

    return _WHITESPACE.sub(" ", label).strip().casefold()


@dataclass(slots=True)
class _Scan:
    text: str
    fenced_lines: list[tuple[int, int]] = field(default_factory=list)
    blank_offsets: list[int] = field(default_factory=list)
    regions: list[tuple[int, int]] = field(default_factory=list)
    markers: set[int] = field(default_factory=set)
    note_bytes: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class NeutralizedFootnotes:
    """Escaped source text and the first escaped reference offset."""

    text: str
    edits: tuple[tuple[int, int, str], ...]

    @property
    def first_offset(self) -> int | None:
        return self.edits[0][0] if self.edits else None


def neutralize_nested_footnotes(text: str) -> NeutralizedFootnotes:
    """Escape nested footnote references and enforce the expansion budget.

    ``text`` must use CommonMark line endings. Raise a content-free validation
    error when repeated references would copy note bodies beyond the budget.
    """

    if "[^" not in text:
        return NeutralizedFootnotes(text, ())
    scan = _LineScanner(_Scan(text)).run()
    code_spans = _code_spans(scan)
    references: dict[str, int] = {}
    edits: list[tuple[int, int, str]] = []
    fence_index = span_index = region_index = 0
    for match in _REFERENCE.finditer(text):
        start = match.start()
        if start in scan.markers or _escaped(text, start):
            continue
        fence_index = _advance(scan.fenced_lines, fence_index, start)
        if _inside(scan.fenced_lines, fence_index, start):
            continue
        span_index = _advance(code_spans, span_index, start)
        if _inside(code_spans, span_index, start):
            continue
        label = footnote_label(match["label"])
        if label not in scan.note_bytes:
            continue
        region_index = _advance(scan.regions, region_index, start)
        if _inside(scan.regions, region_index, start):
            edits.append((start, start, "\\"))
        else:
            references[label] = references.get(label, 0) + 1
    _check_expansion(text, references, scan.note_bytes)
    if not edits:
        return NeutralizedFootnotes(text, ())
    parts: list[str] = []
    previous = 0
    for offset, _, replacement in edits:
        parts.extend((text[previous:offset], replacement))
        previous = offset
    parts.append(text[previous:])
    return NeutralizedFootnotes("".join(parts), tuple(edits))


def nested_footnote_warning(location: tuple[int, int | None] | None) -> str:
    return diagnostic(FOOTNOTE_NESTED_CATEGORY, FOOTNOTE_NESTED_MESSAGE, location)


def nested_footnote_error(location: tuple[int, int | None] | None) -> ConversionError:
    return validation_error(
        FOOTNOTE_NESTED_MESSAGE, category=FOOTNOTE_NESTED_CATEGORY, location=location
    )


def _check_expansion(
    text: str, references: dict[str, int], note_bytes: dict[str, int]
) -> None:
    expanded = len(text.encode("utf-8"))
    # The admission limits, not this check, own the size of the source.
    limit = max(footnote_expansion_max_bytes.get(), expanded)
    for label, count in references.items():
        # Pandoc moves the note body to its first reference and copies it for
        # every further reference.
        expanded += (count - 1) * note_bytes[label]
        if expanded > limit:
            raise validation_error(
                FOOTNOTE_EXPANSION_MESSAGE, category=FOOTNOTE_EXPANSION_CATEGORY
            )


def _advance(intervals: list[tuple[int, int]], index: int, offset: int) -> int:
    while index < len(intervals) and intervals[index][1] <= offset:
        index += 1
    return index


def _inside(intervals: list[tuple[int, int]], index: int, offset: int) -> bool:
    return index < len(intervals) and intervals[index][0] <= offset


def _escaped(text: str, offset: int) -> bool:
    backslashes = 0
    while offset > backslashes and text[offset - backslashes - 1] == "\\":
        backslashes += 1
    return backslashes % 2 == 1


def _is_blank(line: str, *, quoted: bool) -> bool:
    # CommonMark counts only spaces and tabs as blank. Treating any other
    # character as blank could end a note region early and miss a reference.
    return not line.strip(" \t>" if quoted else " \t")


def _contains(intervals: list[tuple[int, int]], offset: int) -> bool:
    index = bisect_right(intervals, (offset, 1 << 62)) - 1
    return index >= 0 and intervals[index][0] <= offset < intervals[index][1]


def _leaves_container(line: str, *, quoted: bool) -> bool:
    """Return whether a line ends the container that holds a fenced block."""

    if _is_blank(line, quoted=False):
        return False
    if quoted:
        return not line.lstrip(" \t").startswith(">")
    return line[:1] not in {" ", "\t"}


@dataclass(slots=True)
class _Fence:
    marker: str
    length: int
    start: int
    contained: bool
    quoted: bool

    def closes(self, line: str) -> bool:
        closing = _FENCE.match(line)
        return (
            closing is not None
            and closing["fence"][0] == self.marker
            and len(closing["fence"]) >= self.length
            and _is_blank(line[closing.end() :], quoted=False)
        )


@dataclass(slots=True)
class _LineScanner:
    """One pass over CommonMark lines that records fences and note regions."""

    scan: _Scan
    fence: _Fence | None = None
    region_start: int | None = None
    region_quoted: bool = False
    after_blank: bool = False
    note_labels: list[str] = field(default_factory=list)
    note_start: int = 0

    def run(self) -> _Scan:
        text = self.scan.text
        start = 0
        # Split on line feeds only: CommonMark has no other line terminator.
        for line in text.split("\n"):
            end = start + len(line) + 1
            self.line(line, start, min(end, len(text)))
            start = end
        if self.fence is not None:
            self.scan.fenced_lines.append((self.fence.start, len(text)))
        self.close_region(len(text))
        # Blank lines end paragraphs, so they also bound code spans.
        self.scan.blank_offsets = [
            match.start() for match in re.finditer(r"(?m)^[ \t]*$", text)
        ]
        return self.scan

    def line(self, line: str, start: int, end: int) -> None:
        if self.fence is not None and self.inside_fence(line, start, end):
            return
        definition = _DEFINITION.match(line)
        if definition is not None:
            self.definition(definition, line, start)
            return
        if self.region_start is not None:
            if _is_blank(line, quoted=self.region_quoted):
                self.after_blank = True
                return
            if (
                self.after_blank
                and line[:1] not in {" ", "\t"}
                and not (self.region_quoted and line.startswith(">"))
            ):
                self.close_region(start)
            self.after_blank = False
        self.open_fence(line, start)

    def inside_fence(self, line: str, start: int, end: int) -> bool:
        fence = self.fence
        if fence is None:  # pragma: no cover - guarded by the caller
            return False
        if fence.closes(line):
            self.scan.fenced_lines.append((fence.start, end))
            self.fence = None
            return True
        # Code inside a container or note ends with that container, so the
        # scan never trusts such a fence beyond it.
        if not (fence.contained and _leaves_container(line, quoted=fence.quoted)):
            return True
        self.scan.fenced_lines.append((fence.start, start))
        self.fence = None
        return False

    def definition(self, match: re.Match[str], line: str, start: int) -> None:
        self.close_note(start)
        if self.region_start is None:
            self.region_start = start
        self.region_quoted = ">" in match["prefix"]
        self.after_blank = False
        self.note_start = start
        current: re.Match[str] | None = match
        while current is not None:
            self.scan.markers.add(start + current.start("label") - 2)
            self.note_labels.append(footnote_label(current["label"]))
            current = _NESTED_DEFINITION.match(line, current.end())

    def open_fence(self, line: str, start: int) -> None:
        opening = _FENCE.match(line)
        in_note = self.region_start is not None
        if opening is None or len(opening["indent"].expandtabs(4)) > (
            _NOTE_FENCE_INDENT if in_note else _TOP_LEVEL_FENCE_INDENT
        ):
            return
        self.fence = _Fence(
            opening["fence"][0],
            len(opening["fence"]),
            start,
            contained=bool(opening["prefix"] or opening["indent"]) or in_note,
            quoted=">" in opening["prefix"] or (in_note and self.region_quoted),
        )

    def close_note(self, end: int) -> None:
        if self.note_labels:
            size = len(self.scan.text[self.note_start : end].encode("utf-8"))
            note_bytes = self.scan.note_bytes
            for label in self.note_labels:
                note_bytes[label] = max(note_bytes.get(label, 0), size)
            self.note_labels.clear()

    def close_region(self, end: int) -> None:
        self.close_note(end)
        if self.region_start is not None:
            self.scan.regions.append((self.region_start, end))
            self.region_start = None


def _code_spans(scan: _Scan) -> list[tuple[int, int]]:
    """Return CommonMark code spans in source order, in O(n log n)."""

    text = scan.text
    runs = [
        (match.start(), match.end())
        for match in _BACKTICKS.finditer(text)
        if not _contains(scan.fenced_lines, match.start())
    ]
    by_length: dict[int, list[int]] = {}
    for index, (start, end) in enumerate(runs):
        by_length.setdefault(end - start, []).append(index)
    spans: list[tuple[int, int]] = []
    index = 0
    while index < len(runs):
        start, end = runs[index]
        opener = start + 1 if _escaped(text, start) else start
        candidates = by_length.get(end - opener, [])
        position = bisect_right(candidates, index)
        if (
            end > opener
            and position < len(candidates)
            and runs[candidates[position]][0] < _paragraph_end(scan.blank_offsets, end)
        ):
            closer = candidates[position]
            spans.append((opener, runs[closer][1]))
            index = closer + 1
        else:
            index += 1
    return spans


def _paragraph_end(blank_offsets: list[int], offset: int) -> int:
    index = bisect_left(blank_offsets, offset)
    return blank_offsets[index] if index < len(blank_offsets) else 1 << 62
