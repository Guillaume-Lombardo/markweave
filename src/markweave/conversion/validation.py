"""Pre-engine validation for the fixed Markdown dialect."""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from functools import wraps
from itertools import pairwise
from pathlib import PurePosixPath
from typing import Any

from markdown_it.rules_inline import (
    StateInline,
    autolink,
    backtick,
    image,
    link,
)
from markdown_it.token import Token

from markweave.conversion import image_references as _references
from markweave.conversion.archive import ApprovedDocument, ApprovedResource
from markweave.conversion.citations import CitationInputs
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import (
    ConversionError,
    invalid_pandoc_ast,
    validation_error,
)
from markweave.conversion.html_policy import (
    HtmlPolicy,
    raw_html_error,
    sanitize_html,
)
from markweave.conversion.images import (
    SUPPORTED_IMAGE_SUFFIXES,
    ImageLimits,
    validate_normalized_png,
    validate_resized_raster,
)
from markweave.conversion.link_policy import link_action
from markweave.conversion.markdown_blockquote import blockquote_error_locations
from markweave.conversion.markdown_footnotes import (
    check_footnote_expansion,
    metadata_footnote_error,
    nested_footnote_error,
    nested_footnote_warning,
    neutralize_nested_footnotes,
    scan_footnotes,
)
from markweave.conversion.markdown_html import html_inline_linear
from markweave.conversion.markdown_resources import (
    ResourceWarning,
    rewrite_destinations,
)
from markweave.conversion.source_format import (
    MARKDOWN_SUFFIXES,
    normalize_markdown_source,
    strip_byte_order_marks,
)

# ``-raw_html`` does not stop Pandoc 3.10 from reading inline and block HTML
# into RawInline and RawBlock nodes. ``validate_pandoc_ast`` refuses those
# nodes before any writer runs, and is the guard to keep.
PANDOC_READER = (
    "commonmark_x+pipe_tables+footnotes+attributes+yaml_metadata_block-raw_html"
)
# The image-reference parser and path rules are shared with the CLI packager.
_MARKDOWN = _references.MARKDOWN
_METADATA_MARKDOWN = _references.METADATA_MARKDOWN
_is_remote_destination = _references.is_remote_destination
_metadata_scalars = _references.metadata_scalars
_walk = _references.walk
_RAW_ATTRIBUTE = re.compile(r"^\{\s*=([^\s{}]+)\s*\}")


def _track_inline_source(
    rule: Callable[[StateInline, bool], bool], token_type: str
) -> Callable[[StateInline, bool], bool]:
    @wraps(rule)
    def tracked(state: StateInline, silent: bool) -> bool:
        start = state.pos
        before = len(state.tokens)
        matched = rule(state, silent)
        if matched and not silent:
            for token in state.tokens[before:]:
                if token.type == token_type:
                    token.meta["source_span"] = (state.src, start, state.pos)
                    break
        return matched

    return tracked


for _rule_name, _rule, _token_type in (
    ("link", link, "link_open"),
    ("autolink", autolink, "link_open"),
    ("image", image, "image"),
    ("html_inline", html_inline_linear, "html_inline"),
    ("backticks", backtick, "code_inline"),
):
    _MARKDOWN.inline.ruler.at(_rule_name, _track_inline_source(_rule, _token_type))


@dataclass(frozen=True)
class ApprovedMarkdown:
    """Markdown that passed validation for Pandoc conversion."""

    text: str
    entrypoint: PurePosixPath = field(default_factory=lambda: PurePosixPath("input.md"))
    resources: tuple[ApprovedResource, ...] = ()
    image_limits: ImageLimits | None = None
    document_options: DocumentOptions | None = None
    source_lines: tuple[int, ...] = ()
    warnings: tuple[str, ...] = ()
    citations: CitationInputs | None = None


def _is_raw_attribute(value: str, *, complete: bool) -> bool:
    match = _RAW_ATTRIBUTE.fullmatch(value) if complete else _RAW_ATTRIBUTE.match(value)
    if match is None:
        return False
    format_name = unicodedata.normalize("NFC", match.group(1))
    return bool(format_name) and all(
        character.isalnum() or unicodedata.category(character).startswith("M")
        for character in format_name
    )


def _resolve_local_image(
    resource: str,
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath] | None,
) -> None:
    path = _references.resolve_local_image_path(resource, entrypoint)
    if approved_paths is None:
        if path.suffix.casefold() not in SUPPORTED_IMAGE_SUFFIXES:
            raise validation_error("Markdown input contains an unapproved image type.")
    elif path not in approved_paths:
        raise validation_error(_references.missing_image_message(resource))


def _is_safe_package_path(path: PurePosixPath) -> bool:
    return (
        isinstance(path, PurePosixPath)
        and bool(path.parts)
        and not (
            path.is_absolute()
            or path.parts in {(), (".",)}
            or ".." in path.parts
            or "\0" in path.as_posix()
            or "\\" in path.as_posix()
            or ":" in path.parts[0]
        )
    )


def _package_paths_are_distinct(paths: tuple[PurePosixPath, ...]) -> bool:
    keys = {unicodedata.normalize("NFC", path.as_posix()).casefold() for path in paths}
    if len(keys) != len(paths):
        return False
    for path in paths:
        parent = path.parent
        while parent.parts not in {(), (".",)}:
            key = unicodedata.normalize("NFC", parent.as_posix()).casefold()
            if key in keys:
                return False
            parent = parent.parent
    return True


@dataclass(frozen=True)
class _SourcePositions:
    """Map offsets through the ordered rewrites back to the submitted source."""

    normalized_line_starts: tuple[int, ...]
    original_line_starts: tuple[int, ...]
    output_starts: tuple[int, ...]
    source_segments: tuple[tuple[int, bool], ...]
    original: str
    source_lines: tuple[int, ...]
    previous: _SourcePositions | None

    @classmethod
    def from_edits(
        cls,
        original: str,
        normalized: str,
        edits: list[tuple[int, int, str]],
        source_lines: tuple[int, ...],
        previous: _SourcePositions | None = None,
    ) -> _SourcePositions:
        # Both rewriters report offsets in CommonMark-normalized text.
        original = normalize_markdown_source(original)
        starts: list[int] = []
        segments: list[tuple[int, bool]] = []
        before, after = 0, 0
        for start, end, replacement in sorted(edits):
            if start > before:
                starts.append(after)
                segments.append((before, True))
                after += start - before
            if replacement:
                starts.append(after)
                segments.append((start, False))
                after += len(replacement)
            before = end
        starts.append(after)
        segments.append((before, True))
        return cls(
            _line_starts(normalized),
            _line_starts(original),
            tuple(starts),
            tuple(segments),
            original,
            source_lines,
            previous,
        )

    def locate(self, row: int, column: int | None) -> tuple[int, int | None]:
        offset = self.normalized_line_starts[row] + ((column or 1) - 1)
        segment = bisect_right(self.output_starts, offset) - 1
        start, copied = self.source_segments[segment]
        delta = offset - self.output_starts[segment]
        source_offset = start + (delta if copied else 0)
        source_row = bisect_right(self.original_line_starts, source_offset) - 1
        line = (
            self.source_lines[min(source_row, len(self.source_lines) - 1)]
            if self.source_lines
            else source_row + 1
        )
        source_column = (
            source_offset - self.original_line_starts[source_row] + 1
            if column is not None and (copied or delta == 0)
            else None
        )
        if self.previous is not None:
            return self.previous.locate(source_row, source_column)
        return line, source_column

    def original_line(self, line: int) -> int:
        return self.locate(line - 1, None)[0]


def _line_starts(text: str) -> tuple[int, ...]:
    return (0, *(match.end() for match in re.finditer("\n", text)))


def _inline_location(  # noqa: PLR0913 - exact markdown location and optional fallback
    block: Token,
    token: Token,
    lines: list[str] | None,
    source_lines: tuple[int, ...],
    fallback: tuple[int, int | None] | None,
    *,
    after_token: bool = False,
    positions: _SourcePositions | None = None,
) -> tuple[int, int | None] | None:
    if block.map is None or lines is None or fallback is None:
        return fallback
    span = token.meta.get("source_span")
    if span is None or span[0] is not block.content:
        return fallback[0], None
    content, start, end = span
    position = end if after_token else start
    row = block.map[0] + content.count("\n", 0, position)
    if row >= len(lines):
        return fallback[0], None
    line_number = source_lines[row] if source_lines else row + 1
    line_start = content.rfind("\n", 0, position) + 1
    line_end = content.find("\n", position)
    original = lines[row]
    inline_text = (
        content[line_start:line_end] if line_end != -1 else content[line_start:]
    )
    column_offset = original.find(inline_text)
    if (
        not inline_text
        or column_offset == -1
        or original.find(inline_text, column_offset + 1) != -1
    ):
        return (
            positions.locate(row, None)
            if positions is not None
            else (line_number, None)
        )
    column = column_offset + position - line_start + 1
    return (
        positions.locate(row, column)
        if positions is not None
        else (line_number, column)
    )


def _validate_tokens(  # noqa: PLR0913 - source positions are optional for metadata
    blocks: list[Token],
    *,
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath] | None,
    lines: list[str] | None = None,
    source_lines: tuple[int, ...] = (),
    metadata_location: tuple[int, int | None] | None = None,
    positions: _SourcePositions | None = None,
) -> None:
    for block in blocks:
        location = metadata_location
        if lines is not None and block.map and block.map[0] < len(lines):
            index = block.map[0]
            line = lines[index]
            marker = (
                line.find(block.markup)
                if block.markup and block.type == "fence"
                else -1
            )
            if marker == -1:
                marker = len(line) - len(line.lstrip())
            location = (
                positions.locate(index, marker + 1)
                if positions is not None
                else (source_lines[index] if source_lines else index + 1, marker + 1)
            )
        if block.type == "fence" and _is_raw_attribute(
            block.info.strip(), complete=True
        ):
            raise validation_error(
                "Markdown input contains a raw attribute.",
                category="markdown_raw_attribute",
                location=location,
            )
        children = block.children or []
        for current, following in pairwise(children):
            if (
                current.type == "code_inline"
                and following.type == "text"
                and following.info != "escape"
                and _is_raw_attribute(following.content, complete=False)
            ):
                raise validation_error(
                    "Markdown input contains a raw attribute.",
                    category="markdown_raw_attribute",
                    location=_inline_location(
                        block,
                        current,
                        lines,
                        source_lines,
                        location,
                        after_token=True,
                        positions=positions,
                    ),
                )
        for token in _walk([block]):
            try:
                _validate_token(token, entrypoint, approved_paths, location)
            except ConversionError as error:
                if block.type != "inline":
                    raise
                diagnostic_location = _inline_location(
                    block,
                    token,
                    lines,
                    source_lines,
                    location,
                    positions=positions,
                )
                raise validation_error(
                    error.reason,
                    category=error.category,
                    location=diagnostic_location,
                    detail=error.detail,
                ) from None


def _validate_token(
    token: Token,
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath] | None,
    location: tuple[int, int | None] | None,
) -> None:
    if token.type in {"html_block", "html_inline"}:
        raise raw_html_error(category="markdown_html", location=location)
    if token.type in {"code_block", "code_inline", "fence"}:
        return
    image = token.type == "image"
    resource = token.attrGet("src" if image else "href")
    if image or isinstance(resource, str):
        try:
            _validate_destination(
                resource,
                image=image,
                entrypoint=entrypoint,
                approved_paths=approved_paths,
            )
        except ConversionError as error:
            raise validation_error(
                error.reason,
                category="markdown_image" if image else "markdown_link",
                location=location,
            ) from None


def _validate_destination(
    resource: object,
    *,
    image: bool,
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath] | None,
) -> None:
    if not isinstance(resource, str):
        raise validation_error("Markdown input contains an unapproved image.")
    if image:
        if _is_remote_destination(resource):
            raise validation_error("Markdown input contains a remote resource.")
        if _references.strip_image_suffix(resource) != resource:
            raise validation_error("Markdown image still has a query or fragment.")
        _resolve_local_image(resource, entrypoint, approved_paths)
    elif link_action(resource) != "keep":
        raise validation_error(
            "Markdown input contains a remote resource or unsafe file link."
        )


def _validate_text(
    markdown: str,
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath] | None,
    source_lines: tuple[int, ...],
    positions: _SourcePositions | None,
) -> None:
    with blockquote_error_locations(source_lines):
        tokens = _MARKDOWN.parse(markdown)
    lines = _references.markdown_lines(markdown)
    _check_front_matter_close(tokens, lines, source_lines)
    _validate_tokens(
        tokens,
        entrypoint=entrypoint,
        approved_paths=approved_paths,
        lines=lines,
        source_lines=source_lines,
        positions=positions,
    )
    if positions is not None:
        # Metadata serialization can change line numbers. Check the original
        # scalar positions before rechecking the translated metadata.
        original = positions.previous or positions
        with blockquote_error_locations(original.source_lines):
            original_tokens = _MARKDOWN.parse(original.original)
        _validate_metadata(
            original_tokens,
            entrypoint,
            approved_paths,
            original.source_lines,
            sanitize_scalars=True,
        )
    metadata_copies = _validate_metadata(
        tokens, entrypoint, approved_paths, source_lines, footnotes=True
    )
    if metadata_copies:
        # Pandoc reads each metadata scalar as its own document, so its copies
        # add to those of the body under one budget.
        check_footnote_expansion(
            len(markdown.encode("utf-8")),
            scan_footnotes(normalize_markdown_source(markdown)).copied_bytes
            + metadata_copies,
        )


def _check_front_matter_close(
    tokens: list[Token], lines: list[str], source_lines: tuple[int, ...]
) -> None:
    """Refuse front matter whose end Pandoc would not see at the same line."""

    for token in tokens:
        if token.type != "front_matter":
            continue
        row = _references.front_matter_close_row(lines, token)
        if row is not None:
            raise validation_error(
                _references.FRONT_MATTER_CLOSE_MESSAGE,
                category="yaml_front_matter",
                location=(
                    source_lines[row] if row < len(source_lines) else row + 1,
                    1,
                ),
            )


def _validate_metadata(  # noqa: PLR0913 - explicit metadata validation passes
    tokens: list[Token],
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath] | None,
    source_lines: tuple[int, ...],
    *,
    sanitize_scalars: bool = False,
    footnotes: bool = False,
) -> int:
    """Validate metadata scalars and return the footnote bytes Pandoc copies."""

    copied = 0
    for token in tokens:
        if token.type != "front_matter" or token.map is None:
            continue
        opening_line = source_lines[token.map[0]] if source_lines else token.map[0] + 1
        # Pandoc reads every alias occurrence as its own Markdown document.
        for scalar in _metadata_scalars(
            token.content, opening_line, allow_aliases=False
        ):
            mark = scalar.start_mark
            value = scalar.value
            if sanitize_scalars:
                value, _ = sanitize_html(value, metadata=True)
                value, _ = rewrite_destinations(value, metadata=True)
            location = (
                (opening_line + 1 + mark.line, mark.column + 1)
                if mark is not None
                else (opening_line, 1)
            )
            if footnotes:
                # Escaping inside YAML would need re-encoding the scalar, so a
                # nested reference in metadata is refused rather than kept.
                footnote_scan = scan_footnotes(normalize_markdown_source(value))
                if footnote_scan.edits:
                    raise metadata_footnote_error(location)
                copied += footnote_scan.copied_bytes
            _validate_tokens(
                _METADATA_MARKDOWN.parse(value),
                entrypoint=entrypoint,
                approved_paths=approved_paths,
                metadata_location=location,
            )
    return copied


_HTML_LOCATION = re.compile(r" at (\d+):(\d+)")
type MetadataLocations = dict[tuple[int, int | None], tuple[int, int]]


def _original_html_location(message: str, source_lines: tuple[int, ...]) -> str:
    if not source_lines:
        return message

    def replace_location(match: re.Match[str]) -> str:
        row = int(match[1]) - 1
        line = source_lines[row] if row < len(source_lines) else row + 1
        return f" at {line}:{match[2]}"

    return _HTML_LOCATION.sub(replace_location, message)


def _prepare_source(  # noqa: PLR0913 - explicit policy and source location inputs
    markdown: str,
    *,
    policy: HtmlPolicy,
    strict: bool,
    allow_empty: bool = False,
    source_lines: tuple[int, ...] = (),
    metadata_locations: MetadataLocations | None = None,
) -> tuple[str, tuple[str, ...], tuple[int, ...], _SourcePositions | None]:
    if not isinstance(markdown, str):
        raise validation_error("Markdown input must not be empty.")
    # Every parser and Pandoc must agree on where the first line starts.
    markdown = strip_byte_order_marks(markdown)
    # markdown-it breaks lines on a lone carriage return, but Pandoc deletes it
    # and joins the lines. Pandoc reads the validated text, so normalizing every
    # line ending here keeps both on the same lines; the line count is unchanged.
    markdown = markdown.replace("\r\n", "\n").replace("\r", "\n")
    if not allow_empty and not markdown.strip():
        raise validation_error("Markdown input must not be empty.")
    edits: list[tuple[int, int, str]] = []
    try:
        text, warnings = sanitize_html(markdown, policy=policy, source_edits=edits)
    except ConversionError as error:
        if not source_lines:
            raise
        if error.location is None:
            raise validation_error(
                _original_html_location(str(error), source_lines),
                detail=error.detail,
            ) from None
        line, column = error.location
        original_line = source_lines[line - 1] if line <= len(source_lines) else line
        raise validation_error(
            error.reason,
            category=error.category,
            location=(original_line, column),
            detail=error.detail,
        ) from None
    warnings = tuple(
        _original_html_location(warning, source_lines) for warning in warnings
    )
    if strict and warnings:
        raise validation_error(warnings[0])
    positions = None
    if text != markdown:
        positions = _SourcePositions.from_edits(markdown, text, edits, source_lines)
    resource_edits: list[tuple[int, int, str]] = []
    with blockquote_error_locations(
        positions.original_line if positions else source_lines
    ):
        rewritten, resource_warnings = rewrite_destinations(
            text, source_edits=resource_edits
        )
    for warning in resource_warnings:
        original_warning = _locate_resource_warning(
            warning, positions, source_lines, metadata_locations or {}
        )
        if strict:
            raise validation_error(
                original_warning.reason,
                category=original_warning.category,
                location=original_warning.location,
            )
        warnings += (original_warning.summary(),)
    if rewritten != text:
        positions = _SourcePositions.from_edits(
            text, rewritten, resource_edits, source_lines, previous=positions
        )
    rewritten, positions, footnote_warnings = _neutralize_footnotes(
        rewritten, positions, source_lines, strict=strict
    )
    warnings += footnote_warnings
    if positions is not None:
        source_lines = tuple(
            positions.locate(index, 1)[0]
            for index in range(len(_references.markdown_lines(rewritten)))
        )
    return rewritten, warnings, source_lines, positions


def _refuse_metadata_footnotes(
    normalized: str, positions: _SourcePositions | None, source_lines: tuple[int, ...]
) -> None:
    """Refuse a nested metadata reference before escaping breaks its YAML quoting.

    The body pass escapes a reference with ``\\[``, which stays valid inside
    block, single-quoted and plain scalars but is an invalid escape inside a
    double-quoted scalar, so only those are refused here.
    """

    if positions is not None:
        # HTML translation may re-emit the whole front matter as one edit, so
        # scan the original text, which also gives exact original locations.
        while positions.previous is not None:
            positions = positions.previous
        normalized, source_lines = positions.original, positions.source_lines
    if not normalized.startswith("---"):
        return
    with blockquote_error_locations(source_lines):
        tokens = _MARKDOWN.parse(normalized)
    for token in tokens:
        if token.type != "front_matter" or token.map is None:
            continue
        for scalar in _metadata_scalars(
            token.content, token.map[0] + 1, allow_aliases=False
        ):
            if (
                scalar.style != '"'
                or not scan_footnotes(normalize_markdown_source(scalar.value)).edits
            ):
                continue
            mark = scalar.start_mark
            line, column = (mark.line, mark.column + 1) if mark else (0, 1)
            row = token.map[0] + 1 + line
            raise metadata_footnote_error(
                (source_lines[row] if row < len(source_lines) else row + 1, column)
            )


def _neutralize_footnotes(
    text: str,
    positions: _SourcePositions | None,
    source_lines: tuple[int, ...],
    *,
    strict: bool,
) -> tuple[str, _SourcePositions | None, tuple[str, ...]]:
    """Keep nested footnote references as text before Pandoc expands them."""

    normalized = normalize_markdown_source(text)
    neutralized = neutralize_nested_footnotes(normalized)
    offset = neutralized.first_offset
    if offset is None:
        return text, positions, ()
    _refuse_metadata_footnotes(normalized, positions, source_lines)
    row = normalized.count("\n", 0, offset)
    column = offset - (normalized.rfind("\n", 0, offset) + 1) + 1
    if positions is not None:
        location = positions.locate(row, column)
    else:
        location = (source_lines[row] if row < len(source_lines) else row + 1, column)
    if strict:
        raise nested_footnote_error(location)
    return (
        neutralized.text,
        _SourcePositions.from_edits(
            normalized,
            neutralized.text,
            list(neutralized.edits),
            source_lines,
            previous=positions,
        ),
        (nested_footnote_warning(location),),
    )


def _locate_resource_warning(
    warning: ResourceWarning,
    positions: _SourcePositions | None,
    source_lines: tuple[int, ...],
    metadata_locations: MetadataLocations,
) -> ResourceWarning:
    if warning.location is None:
        return warning
    row, column = warning.location
    if positions is not None:
        if warning.metadata:
            location = _original_metadata_warning(
                warning.category, positions, metadata_locations
            )
            if location is not None:
                return replace(warning, location=location)
        return replace(warning, location=positions.locate(row - 1, column))
    if warning.metadata and warning.location in metadata_locations:
        return replace(warning, location=metadata_locations[warning.location])
    if source_lines:
        return replace(warning, location=(source_lines[row - 1], column))
    return warning


def _original_metadata_warning(
    category: str, positions: _SourcePositions, metadata_locations: MetadataLocations
) -> tuple[int, int] | None:
    # HTML translation may serialize the whole mapping and remove blank lines.
    with blockquote_error_locations(positions.source_lines):
        tokens = _MARKDOWN.parse(positions.original)
    for token in tokens:
        if token.type != "front_matter" or token.map is None:
            continue
        opening_line = token.map[0] + 1
        candidates = sorted(
            _metadata_scalars(token.content, opening_line),
            key=lambda node: (
                node.start_mark.index if node.start_mark is not None else -1
            ),
        )
        for scalar in candidates:
            value, _ = sanitize_html(scalar.value, metadata=True)
            _, warnings = rewrite_destinations(value, metadata=True)
            if any(warning.category == category for warning in warnings):
                mark = scalar.start_mark
                if mark is not None:
                    row = opening_line + mark.line
                    location = (row + 1, mark.column + 1)
                    if location in metadata_locations:
                        return metadata_locations[location]
                    line = (
                        positions.source_lines[row]
                        if positions.source_lines
                        else row + 1
                    )
                    return line, mark.column + 1
    return None


def validate_markdown(
    markdown: str,
    *,
    html_policy: HtmlPolicy = "sanitize",
    strict: bool = False,
    allow_local_images: bool = False,
) -> ApprovedMarkdown:
    """Validate Markdown, optionally checking image paths without binding files."""
    entrypoint = PurePosixPath("input.md")
    text, warnings, source_lines, positions = _prepare_source(
        markdown, policy=html_policy, strict=strict
    )
    approved_paths = None if allow_local_images else frozenset()
    _validate_text(text, entrypoint, approved_paths, source_lines, positions)
    return ApprovedMarkdown(
        text, entrypoint=entrypoint, source_lines=source_lines, warnings=warnings
    )


def validate_document(
    document: ApprovedDocument,
    *,
    html_policy: HtmlPolicy = "sanitize",
    strict: bool = False,
    allow_empty: bool = False,
    metadata_locations: MetadataLocations | None = None,
) -> ApprovedMarkdown:
    """Bind every local image reference to one normalized archive resource."""

    if not isinstance(document, ApprovedDocument):
        raise validation_error("Document package is invalid.")
    if (
        type(document.markdown) is not str
        or not _is_safe_package_path(document.entrypoint)
        or document.entrypoint.suffix.casefold() not in MARKDOWN_SUFFIXES
        or not isinstance(document.resources, tuple)
    ):
        raise validation_error("Document package is invalid.")
    if any(
        not isinstance(resource, ApprovedResource)
        or not _is_safe_package_path(resource.path)
        or resource.path.suffix.casefold() not in SUPPORTED_IMAGE_SUFFIXES
        or type(resource.content) is not bytes
        for resource in document.resources
    ):
        raise validation_error("Document package is invalid.")
    if document.image_limits is not None and not isinstance(
        document.image_limits, ImageLimits
    ):
        raise validation_error("Document package is invalid.")
    if document.resources and document.image_limits is None:
        raise validation_error("Document package is invalid.")
    _validate_resource_images(document)
    approved_paths = frozenset(resource.path for resource in document.resources)
    package_paths = (document.entrypoint, *approved_paths)
    if len(approved_paths) != len(
        document.resources
    ) or not _package_paths_are_distinct(package_paths):
        raise validation_error("Document package is invalid.")
    if strict and document.warnings:
        raise validation_error(document.warnings[0])
    text, warnings, source_lines, positions = _prepare_source(
        document.markdown,
        policy=html_policy,
        strict=strict,
        allow_empty=allow_empty,
        source_lines=document.source_lines,
        metadata_locations=metadata_locations,
    )
    _validate_text(text, document.entrypoint, approved_paths, source_lines, positions)
    return ApprovedMarkdown(
        text,
        entrypoint=document.entrypoint,
        resources=document.resources,
        image_limits=document.image_limits,
        source_lines=source_lines,
        warnings=(*document.warnings, *warnings),
    )


_AstEvent = tuple[str, Any]
_AST_FIELDS = {
    "pandoc-api-version": "start_array",
    "blocks": "start_array",
    "meta": "start_map",
}


def validate_pandoc_ast(
    events: Iterator[_AstEvent],
    markdown: ApprovedMarkdown,
    *,
    defer_link_policy: bool = False,
) -> None:
    """Validate bounded JSON events without materializing blocks or metadata."""
    if next(events, None) != ("start_map", None):
        raise invalid_pandoc_ast()
    validator = _PandocAstValidator(
        events,
        markdown.entrypoint,
        frozenset(resource.path for resource in markdown.resources),
        defer_link_policy,
    )
    fields = set()
    for event, key in events:
        if event == "end_map":
            break
        member = next(events)
        if key in _AST_FIELDS:
            if key in fields or member[0] != _AST_FIELDS[key]:
                raise invalid_pandoc_ast()
            fields.add(key)
        validator.value(member)
    if fields != _AST_FIELDS.keys() or next(events, None) is not None:
        raise invalid_pandoc_ast()


@dataclass(slots=True)
class _PandocAstValidator:
    events: Iterator[_AstEvent]
    entrypoint: PurePosixPath
    approved_paths: frozenset[PurePosixPath]
    defer_link_policy: bool

    def value(
        self, member: _AstEvent, select: tuple[int, ...] | None = None
    ) -> str | None:
        event, value = member
        if event == "start_map":
            self.object()
        elif event == "start_array":
            target = None
            for index, child in enumerate(self.events):
                if child[0] == "end_array":
                    break
                if select and index == select[0]:
                    target = self.value(child, select[1:])
                else:
                    self.value(child)
            return target
        elif select == () and event == "string":
            return value
        return None

    def object(self) -> None:
        kind = target = None
        seen = set()
        for event, key in self.events:
            if event == "end_map":
                break
            member = next(self.events)
            if key in {"t", "c"}:
                if key in seen:
                    raise invalid_pandoc_ast()
                seen.add(key)
            if key == "t" and member[0] == "string":
                kind = member[1]
                if kind in {"RawBlock", "RawInline"}:
                    raise raw_html_error()
            else:
                value = self.value(member, (2, 0) if key == "c" else None)
                if key == "c":
                    target = value
        if kind in {"Image", "Link"}:
            if target is None:
                raise invalid_pandoc_ast()
            if kind == "Image" or not self.defer_link_policy:
                _validate_destination(
                    target,
                    image=kind == "Image",
                    entrypoint=self.entrypoint,
                    approved_paths=self.approved_paths,
                )


def _validate_resource_images(document: ApprovedDocument) -> None:
    if document.image_limits is not None:
        try:
            for resource in document.resources:
                if resource.media_type == "image/png":
                    validate_normalized_png(resource.content, document.image_limits)
                else:
                    validate_resized_raster(
                        resource.path,
                        resource.content,
                        resource.media_type,
                        document.image_limits,
                    )
        except ConversionError:
            raise validation_error("Document package is invalid.") from None
