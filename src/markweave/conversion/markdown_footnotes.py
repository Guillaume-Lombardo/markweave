"""Neutralize nested footnote references before Pandoc reads the Markdown.

Pandoc's CommonMark reader copies a note's body at every reference while it
parses. A reference inside a note to itself, directly or through other notes,
therefore expands without bound, and one note referenced many times multiplies
its body. Both happen before Pandoc writes any output, so the defense must run
on the Markdown source.

The scanner is linear and deliberately over-approximates the footnote grammar
of Pandoc 3.10.2:

- a definition starts with ``[^label]:`` on any line, after optional
  blockquote and list markers, and its region extends through lazy
  continuation lines and indented lines after a blank line. A new ATX
  heading, fence, list item or blockquote can close a note without a blank;
- a definition-shaped line directly after a non-blank line may be a lazy
  paragraph continuation, which Pandoc reads as text with a live reference:
  when it is indented four or more columns, or when its prefix holds an
  ordered marker other than 1, which cannot interrupt a paragraph. Its notes
  are still sized, but its labels stay references: escaped inside an open
  region and counted outside one;
- a line holding only quote markers is blank only when every ``>`` is a real
  quote marker, indented at most three columns. Pandoc reads ``    >`` as
  paragraph text;
- labels match as Pandoc matches them: any length on one line, Unicode case
  folding with whitespace collapsed;
- every reference inside a definition region whose label is defined becomes
  literal text (``\\[^label]``). Pandoc already renders such a reference as an
  empty string, so the only visible change is the restored literal text;
- code spans, fenced code and HTML do not hide anything. Recognizing them
  would need the full block grammar, and any disagreement with Pandoc would
  leave a live reference in place. A backslash can therefore appear in code
  inside a note, or in code that documents footnote syntax;
- every reference to a defined label outside a definition region counts
  toward the expansion budget, whatever its context.
- a quote marker may continue a quoted note, so the region stays open in
  that case. Other block syntax, such as a thematic break, may also leave
  the region open where Pandoc closes it.

Treating too much text as a definition only turns a reference into literal
text. The expansion budget bounds the copies Pandoc's reader makes; the Pandoc
heap cap bounds everything else, including the writers. The pinned reader does
not enable ``inline_notes``, so ``^[...]`` is ordinary text and the references
it contains are top-level references.
"""

from __future__ import annotations

import re
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import cast

from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from mdit_py_plugins.footnote.index import footnote_def

from markweave.conversion.errors import ConversionError, diagnostic, validation_error

DEFAULT_FOOTNOTE_EXPANSION_MAX_BYTES = 8 * 1024 * 1024
FOOTNOTE_NESTED_CATEGORY = "footnote_nested"
FOOTNOTE_NESTED_MESSAGE = (
    "A footnote reference or definition inside a footnote was kept as text."
)
FOOTNOTE_EXPANSION_CATEGORY = "footnote_expansion"
FOOTNOTE_EXPANSION_MESSAGE = (
    "Repeated footnote references exceed the configured conversion limits. "
    "Reference each long footnote once."
)
FOOTNOTE_METADATA_CATEGORY = "footnote_metadata"
FOOTNOTE_METADATA_MESSAGE = (
    "A footnote in YAML metadata references another footnote. "
    "Move the footnote into the document body."
)

# Pandoc 3.10.2 bounds a footnote label only by its brackets and line, unlike
# the 999 characters of a CommonMark link label.
_LABEL_TEXT = r"(?:[^\[\]\\\n]|\\[^\n])"
_LABEL = rf"\[\^(?P<label>{_LABEL_TEXT}+)\]"
_LABEL_RUN = re.compile(f"{_LABEL_TEXT}*")
_CONTAINER = r"(?P<prefix>(?:[ \t]*(?:>|[-+*](?=[ \t])|\d{1,9}[.)](?=[ \t])))*[ \t]*)"
_DEFINITION = re.compile(_CONTAINER + _LABEL + ":")
_DEFINITION_MARKER = re.compile(_LABEL + ":")
_NESTED_DEFINITION = re.compile(r"[ \t]*" + _LABEL + ":")
# A continuation needs four columns after any container prefix. A tab before
# the marker reaches at least column four. With less indentation, a valid
# block start ends the note instead of joining its paragraph lazily.
_INTERRUPTING_BLOCK = re.compile(
    r" {0,3}(?:#{1,6}(?:[ \t]|$)|`{3,}[^`]*$|~{3}|"
    r"(?:[-+*]|[0-9]{1,9}[.)])(?:[ \t]|$)|(?P<quote>>))"
)
_WHITESPACE = re.compile(r"\s+")
# A definition whose container prefix holds at least this much whitespace may
# sit inside the open note's content, such as its code, so the open note keeps
# growing. Over-sizing a note only makes the expansion budget stricter.
_NESTED_DEFINITION_INDENT = 2
# Indented code needs this many columns and cannot interrupt a paragraph, so a
# definition-shaped line indented this far after text may continue it lazily.
_LAZY_CONTINUATION_INDENT = 4
# Only an ordered list that starts at 1 can interrupt a paragraph.
_ORDERED_MARKER = re.compile(r"([0-9]{1,9})[.)]")
# Quote markers indented at most three columns, then only spaces and tabs. A
# ">" indented further is paragraph text, so its line is not blank.
_QUOTED_BLANK = re.compile(r"(?: {0,3}>)*[ \t]*")

footnote_expansion_max_bytes = ContextVar(
    "footnote_expansion_max_bytes", default=DEFAULT_FOOTNOTE_EXPANSION_MAX_BYTES
)


def _footnote_definition(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """Recognize Pandoc footnote definitions, including labels with spaces."""
    if footnote_def(state, start, end, silent):
        return True
    if state.is_code_block(start):
        return False
    offset = state.bMarks[start] + state.tShift[start]
    marker = _DEFINITION_MARKER.match(state.src, offset, state.eMarks[start])
    if marker is None or not marker["label"].strip(" \t"):
        return False
    if silent:
        return True

    label = marker["label"]
    state.env.setdefault("footnotes", {}).setdefault("refs", {})[":" + label] = -1
    opening = state.push("footnote_reference_open", "", 1)
    opening.meta["label"] = label
    # Keep the body at its original offsets. Pandoc requires four columns
    # on following lines, regardless of the label width.
    begin = marker.end()
    content = state.skipSpaces(begin)
    original = state.bMarks[start], state.tShift[start], state.sCount[start]
    parent, indent = state.parentType, state.blkIndent
    state.bMarks[start] = begin
    state.tShift[start] = content - begin
    state.blkIndent = indent + 4
    state.sCount[start] = state.blkIndent + len(state.src[begin:content].expandtabs(4))
    state.parentType = "footnote"
    try:
        state.md.block.tokenize(state, start, end)
    finally:
        state.bMarks[start], state.tShift[start], state.sCount[start] = original
        state.parentType, state.blkIndent = parent, indent
    opening.map = [start, state.line]
    state.push("footnote_reference_close", "", -1)
    return True


def pandoc_footnote_blocks(parser: MarkdownIt) -> None:
    """Let an unquoted definition interrupt a lazy blockquote paragraph."""
    parser.block.ruler.at(
        "footnote_def",
        _footnote_definition,
        {"alt": ["paragraph", "reference", "blockquote"]},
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
    regions: list[tuple[int, int]] = field(default_factory=list)
    markers: set[int] = field(default_factory=set)
    note_bytes: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class FootnoteScan:
    """Nested references to escape and the note bytes Pandoc would copy."""

    edits: tuple[tuple[int, int, str], ...]
    copied_bytes: int
    # References to defined notes outside every note region.
    counted_references: int = 0
    # The largest size, in UTF-8 bytes, assumed for any one note.
    largest_note_bytes: int = 0


@dataclass(frozen=True, slots=True)
class NeutralizedFootnotes:
    """Escaped source text and the first escaped reference offset."""

    text: str
    edits: tuple[tuple[int, int, str], ...]
    copied_bytes: int = 0

    @property
    def first_offset(self) -> int | None:
        return self.edits[0][0] if self.edits else None


def scan_footnotes(text: str) -> FootnoteScan:
    """Find nested references and size repeated note copies, in linear time.

    ``text`` must use CommonMark line endings.
    """

    if "[^" not in text:
        return FootnoteScan((), 0)
    scan = _LineScanner(_Scan(text)).run()
    references: dict[str, int] = {}
    edits: list[tuple[int, int, str]] = []
    region_index = 0
    for start, raw_label in _references(text):
        if start in scan.markers or _escaped(text, start):
            continue
        label = footnote_label(raw_label)
        if label not in scan.note_bytes:
            continue
        region_index = _advance(scan.regions, region_index, start)
        if _inside(scan.regions, region_index, start):
            edits.append((start, start, "\\"))
        else:
            references[label] = references.get(label, 0) + 1
    # Pandoc moves the note body to its first reference and copies it for every
    # further reference.
    copied = sum(
        (count - 1) * scan.note_bytes[label] for label, count in references.items()
    )
    return FootnoteScan(
        tuple(edits),
        copied,
        sum(references.values()),
        max(scan.note_bytes.values(), default=0),
    )


def _references(text: str) -> Generator[tuple[int, str]]:
    """Yield the offset and label of every ``[^label]``, in linear time.

    This matches like ``re.finditer`` over ``_LABEL``. A regex search would
    rescan the rest of the line from each ``[^`` in a run such as
    ``[^\\[^\\[^``, which is quadratic. Label text starting after any ``[^``
    in a run ends where the run ends: an unescaped ``[`` ends the run, so
    every ``[`` inside it is escaped and the ``^`` after it is a whole token.
    """

    run_end = -1
    start = text.find("[^")
    while start >= 0:
        label_start = start + 2
        if label_start >= run_end:
            # The pattern can match empty text, so it always matches.
            run = cast("re.Match[str]", _LABEL_RUN.match(text, label_start))
            run_end = run.end()
        if run_end > label_start and text.startswith("]", run_end):
            yield start, text[label_start:run_end]
            start = text.find("[^", run_end + 1)
        else:
            start = text.find("[^", start + 1)


def check_footnote_expansion(source_bytes: int, copied_bytes: int) -> None:
    """Refuse copies that would exceed the largest admitted Markdown source."""

    # The admission limits, not this check, own the size of the source.
    limit = max(footnote_expansion_max_bytes.get(), source_bytes)
    if source_bytes + copied_bytes > limit:
        raise validation_error(
            FOOTNOTE_EXPANSION_MESSAGE, category=FOOTNOTE_EXPANSION_CATEGORY
        )


def neutralize_nested_footnotes(text: str) -> NeutralizedFootnotes:
    """Escape nested footnote references and enforce the expansion budget.

    ``text`` must use CommonMark line endings. Raise a content-free validation
    error when repeated references would copy note bodies beyond the budget.
    """

    scan = scan_footnotes(text)
    check_footnote_expansion(len(text.encode("utf-8")), scan.copied_bytes)
    if not scan.edits:
        return NeutralizedFootnotes(text, (), scan.copied_bytes)
    parts: list[str] = []
    previous = 0
    for offset, _, replacement in scan.edits:
        parts.extend((text[previous:offset], replacement))
        previous = offset
    parts.append(text[previous:])
    return NeutralizedFootnotes("".join(parts), scan.edits, scan.copied_bytes)


def nested_footnote_warning(location: tuple[int, int | None] | None) -> str:
    return diagnostic(FOOTNOTE_NESTED_CATEGORY, FOOTNOTE_NESTED_MESSAGE, location)


def nested_footnote_error(location: tuple[int, int | None] | None) -> ConversionError:
    return validation_error(
        FOOTNOTE_NESTED_MESSAGE, category=FOOTNOTE_NESTED_CATEGORY, location=location
    )


def metadata_footnote_error(
    location: tuple[int, int | None] | None,
) -> ConversionError:
    return validation_error(
        FOOTNOTE_METADATA_MESSAGE,
        category=FOOTNOTE_METADATA_CATEGORY,
        location=location,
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


def _indent(prefix: str) -> int:
    """Return the whitespace columns of a container prefix, tabs as four."""

    return len(re.sub(r"[^ \t]", "", prefix).expandtabs(4))


def _is_blank(line: str, *, quoted: bool) -> bool:
    # CommonMark counts only spaces and tabs as blank. Treating any other
    # character as blank could end a note region early and miss a reference.
    if quoted:
        return _QUOTED_BLANK.fullmatch(line) is not None
    return not line.strip(" \t")


def _may_continue_lazily(prefix: str) -> bool:
    """Return whether a definition prefix cannot interrupt a paragraph."""

    # Indented code cannot interrupt a paragraph, and neither can an ordered
    # list that does not start at 1.
    return _indent(prefix) >= _LAZY_CONTINUATION_INDENT or any(
        int(number) != 1 for number in _ORDERED_MARKER.findall(prefix)
    )


@dataclass(slots=True)
class _LineScanner:
    """One pass over CommonMark lines that records note regions and sizes."""

    scan: _Scan
    region_start: int | None = None
    region_quoted: bool = False
    after_blank: bool = False
    # Open notes and the UTF-8 offset of their first line; nested definitions
    # share the end of the note that contains them.
    notes: list[tuple[str, int]] = field(default_factory=list)
    line_bytes: int = 0
    # Quote markers alone leave a line blank: a paragraph cannot continue
    # across it.
    previous_blank: bool = True

    def run(self) -> _Scan:
        text = self.scan.text
        start = 0
        # Split on line feeds only: CommonMark has no other line terminator.
        for line in text.split("\n"):
            self.line(line, start)
            start += len(line) + 1
            self.line_bytes += len(line.encode("utf-8")) + 1
        self.line_bytes = len(text.encode("utf-8"))
        self.close_region(len(text))
        return self.scan

    def line(self, line: str, start: int) -> None:
        previous_blank = self.previous_blank
        self.previous_blank = _is_blank(line, quoted=True)
        if self.region_start is not None:
            block = _INTERRUPTING_BLOCK.match(line)
            if block is not None and not (self.region_quoted and block["quote"]):
                self.close_region(start)
        definition = _DEFINITION.match(line)
        if definition is not None:
            lazy = not previous_blank and _may_continue_lazily(definition["prefix"])
            self.definition(definition, line, start, marker=not lazy)
            return
        if self.region_start is None:
            return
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

    def definition(
        self, match: re.Match[str], line: str, start: int, *, marker: bool
    ) -> None:
        """Open or extend a note region for a definition-shaped line.

        Without ``marker``, the labels stay references: Pandoc may read the
        line as text. They are still sized as notes in case it is a definition.
        """

        prefix = match["prefix"]
        if not (self.notes and _indent(prefix) >= _NESTED_DEFINITION_INDENT):
            self.close_notes()
        opens_region = self.region_start is None
        # A new definition at column zero ends an enclosing quote. Keep
        # protecting quoted continuations across ambiguous definition markers.
        if not prefix and match["label"].strip(" \t"):
            self.region_quoted = False
        elif ">" in prefix:
            self.region_quoted = True
        self.after_blank = False
        current: re.Match[str] | None = match
        end = match.end()
        while current is not None:
            if marker:
                self.scan.markers.add(start + current.start("label") - 2)
            self.notes.append((footnote_label(current["label"]), self.line_bytes))
            end = current.end()
            current = _NESTED_DEFINITION.match(line, end)
        if opens_region:
            # Outside an open note, a lazy line's references are top-level
            # references, so they count toward the expansion budget.
            self.region_start = start if marker else start + end

    def close_notes(self) -> None:
        """Size the open notes up to the start of the current line."""

        note_bytes = self.scan.note_bytes
        for label, start in self.notes:
            size = self.line_bytes - start
            note_bytes[label] = max(note_bytes.get(label, 0), size)
        self.notes.clear()

    def close_region(self, end: int) -> None:
        self.close_notes()
        if self.region_start is not None:
            self.scan.regions.append((self.region_start, end))
            self.region_start = None
            self.region_quoted = False
