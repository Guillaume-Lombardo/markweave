"""Pre-engine validation for the fixed Markdown dialect."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from markdown_it.rules_inline import (
    StateInline,
    autolink,
    backtick,
    html_inline,
    image,
    link,
)
from markdown_it.token import Token

from markweave.conversion import image_references as _references
from markweave.conversion.archive import ApprovedDocument, ApprovedResource
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import ConversionError, validation_error
from markweave.conversion.images import (
    SUPPORTED_IMAGE_SUFFIXES,
    ImageLimits,
    validate_normalized_png,
    validate_resized_raster,
)

PANDOC_READER = (
    "commonmark_x+pipe_tables+footnotes+attributes+yaml_metadata_block-raw_html"
)
# The image-reference parser and path rules are shared with the CLI packager.
_MARKDOWN = _references.MARKDOWN
_METADATA_MARKDOWN = _references.METADATA_MARKDOWN
_REMOTE_RESOURCE = _references.REMOTE_RESOURCE
_decoded_destination_variants = _references.decoded_destination_variants
_is_remote_destination = _references.is_remote_destination
_metadata_scalars = _references.metadata_scalars
_walk = _references.walk
_RAW_ATTRIBUTE = re.compile(r"^\{\s*=([^\s{}]+)\s*\}")
_ALLOWED_EXTERNAL_LINK_SCHEMES = frozenset({"http", "https"})
_ASCII_CONTROL_END = 32
_ASCII_DELETE = 127
_MAX_URL_PORT = 65_535


def _track_inline_source(
    rule: Callable[[StateInline, bool], bool], token_type: str
) -> Callable[[StateInline, bool], bool]:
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
    ("html_inline", html_inline, "html_inline"),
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
    approved_paths: frozenset[PurePosixPath],
) -> None:
    path = _references.resolve_local_image_path(resource, entrypoint)
    if path not in approved_paths:
        raise validation_error(_references.MISSING_IMAGE)


def _is_safe_external_link(resource: str) -> bool:
    variants = _decoded_destination_variants(resource)
    if not _REMOTE_RESOURCE.search(resource) or any(
        ord(character) < _ASCII_CONTROL_END or ord(character) == _ASCII_DELETE
        for value in variants
        for character in value
    ):
        return False
    try:
        parsed = urlsplit(resource)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme.casefold() in _ALLOWED_EXTERNAL_LINK_SCHEMES
        and bool(parsed.netloc)
        and bool(hostname)
        and parsed.username is None
        and parsed.password is None
        and (port is None or 0 <= port <= _MAX_URL_PORT)
        and "%" not in hostname
        and "\\" not in resource
    )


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


def _inline_location(  # noqa: PLR0913 - exact markdown location and optional fallback
    block: Token,
    token: Token,
    lines: list[str] | None,
    source_lines: tuple[int, ...],
    fallback: tuple[int, int | None] | None,
    *,
    after_token: bool = False,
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
        return line_number, None
    return line_number, column_offset + position - line_start + 1


def _validate_tokens(  # noqa: PLR0913 - source positions are optional for metadata
    blocks: list[Token],
    *,
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath],
    lines: list[str] | None = None,
    source_lines: tuple[int, ...] = (),
    metadata_location: tuple[int, int | None] | None = None,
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
            location = (source_lines[index] if source_lines else index + 1, marker + 1)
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
                )
                raise validation_error(
                    error.reason, category=error.category, location=diagnostic_location
                ) from None


def _validate_token(
    token: Token,
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath],
    location: tuple[int, int | None] | None,
) -> None:
    if token.type in {"html_block", "html_inline"}:
        raise validation_error(
            "Markdown input contains raw HTML.",
            category="markdown_html",
            location=location,
        )
    if token.type in {"code_block", "code_inline", "fence"}:
        return
    resource = token.attrGet("src") or token.attrGet("href")
    remote = isinstance(resource, str) and _is_remote_destination(resource)
    if token.type == "image":
        if remote:
            raise validation_error(
                "Markdown input contains a remote resource.",
                category="markdown_image",
                location=location,
            )
        if not isinstance(resource, str) or not approved_paths:
            raise validation_error(
                "Markdown input contains an unapproved image.",
                category="markdown_image",
                location=location,
            )
        try:
            _resolve_local_image(resource, entrypoint, approved_paths)
        except ConversionError as error:
            raise validation_error(
                str(error), category="markdown_image", location=location
            ) from None
    elif isinstance(resource, str) and remote and not _is_safe_external_link(resource):
        raise validation_error(
            "Markdown input contains a remote resource.",
            category="markdown_link",
            location=location,
        )


def _validate_text(
    markdown: str,
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath],
    source_lines: tuple[int, ...] = (),
) -> None:
    tokens = _MARKDOWN.parse(markdown)
    _validate_tokens(
        tokens,
        entrypoint=entrypoint,
        approved_paths=approved_paths,
        lines=_references.markdown_lines(markdown),
        source_lines=source_lines,
    )
    for token in tokens:
        if token.type != "front_matter" or token.map is None:
            continue
        opening_line = source_lines[token.map[0]] if source_lines else token.map[0] + 1
        for scalar in _metadata_scalars(token.content, opening_line):
            mark = scalar.start_mark
            _validate_tokens(
                _METADATA_MARKDOWN.parse(scalar.value),
                entrypoint=entrypoint,
                approved_paths=approved_paths,
                metadata_location=(opening_line + 1 + mark.line, mark.column + 1)
                if mark is not None
                else (opening_line, 1),
            )


def validate_markdown(markdown: str) -> ApprovedMarkdown:
    """Reject forbidden constructs before any document engine can be invoked."""

    if not isinstance(markdown, str) or not markdown.strip():
        raise validation_error("Markdown input must not be empty.")
    _validate_text(markdown, PurePosixPath("input.md"), frozenset())
    return ApprovedMarkdown(markdown)


def validate_document(
    document: ApprovedDocument, *, allow_empty: bool = False
) -> ApprovedMarkdown:
    """Bind every local image reference to one normalized archive resource."""

    if not isinstance(document, ApprovedDocument):
        raise validation_error("Document package is invalid.")
    if (
        type(document.markdown) is not str
        or not _is_safe_package_path(document.entrypoint)
        or document.entrypoint.suffix.casefold() != ".md"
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
    if not allow_empty and not document.markdown.strip():
        raise validation_error("Markdown input must not be empty.")
    _validate_text(
        document.markdown, document.entrypoint, approved_paths, document.source_lines
    )
    return ApprovedMarkdown(
        document.markdown,
        entrypoint=document.entrypoint,
        resources=document.resources,
        image_limits=document.image_limits,
        source_lines=document.source_lines,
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
