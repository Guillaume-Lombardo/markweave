"""Pre-engine validation for the fixed Markdown dialect."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from markdown_it.token import Token

from markweave.conversion import image_references as _references
from markweave.conversion.archive import ApprovedDocument, ApprovedResource
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import ConversionError, validation_error
from markweave.conversion.html_policy import RAW_HTML, HtmlPolicy, sanitize_html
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


@dataclass(frozen=True)
class ApprovedMarkdown:
    """Markdown that passed validation for Pandoc conversion."""

    text: str
    entrypoint: PurePosixPath = field(default_factory=lambda: PurePosixPath("input.md"))
    resources: tuple[ApprovedResource, ...] = ()
    image_limits: ImageLimits | None = None
    document_options: DocumentOptions | None = None
    warnings: tuple[str, ...] = ()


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


def _validate_tokens(
    tokens: tuple[Token, ...],
    *,
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath],
) -> None:
    for token in tokens:
        if token.type == "fence" and _is_raw_attribute(
            token.info.strip(), complete=True
        ):
            raise validation_error("Markdown input contains a raw attribute.")
        if token.type != "inline" or not token.children:
            continue
        for current, following in zip(token.children, token.children[1:], strict=False):
            if (
                current.type == "code_inline"
                and following.type == "text"
                and following.info != "escape"
                and _is_raw_attribute(following.content, complete=False)
            ):
                raise validation_error("Markdown input contains a raw attribute.")
    if any(token.type in {"html_block", "html_inline"} for token in tokens):
        raise validation_error(RAW_HTML)
    for token in tokens:
        if token.type in {"code_block", "code_inline", "fence"}:
            continue
        resource = token.attrGet("src") or token.attrGet("href")
        if token.type == "image" or isinstance(resource, str):
            _validate_destination(
                resource,
                image=token.type == "image",
                entrypoint=entrypoint,
                approved_paths=approved_paths,
            )


def _validate_destination(
    resource: object,
    *,
    image: bool,
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath],
) -> None:
    if (
        isinstance(resource, str)
        and _is_remote_destination(resource)
        and (image or not _is_safe_external_link(resource))
    ):
        raise validation_error("Markdown input contains a remote resource.")
    if image:
        if not isinstance(resource, str) or not approved_paths:
            raise validation_error("Markdown input contains an unapproved image.")
        _resolve_local_image(resource, entrypoint, approved_paths)


def _validate_source(
    markdown: str, entrypoint: PurePosixPath, approved_paths: frozenset[PurePosixPath]
) -> None:
    tokens = tuple(_walk(_MARKDOWN.parse(markdown)))
    _validate_tokens(
        tokens,
        entrypoint=entrypoint,
        approved_paths=approved_paths,
    )
    for metadata in (token.content for token in tokens if token.type == "front_matter"):
        for scalar in _metadata_scalars(metadata):
            _validate_tokens(
                tuple(_walk(_METADATA_MARKDOWN.parse(scalar))),
                entrypoint=entrypoint,
                approved_paths=approved_paths,
            )


def _prepare_source(
    markdown: str,
    entrypoint: PurePosixPath,
    approved_paths: frozenset[PurePosixPath],
    *,
    html_policy: HtmlPolicy,
    strict: bool,
) -> tuple[str, tuple[str, ...]]:
    if not isinstance(markdown, str) or not markdown.strip():
        raise validation_error("Markdown input must not be empty.")
    text, warnings = sanitize_html(markdown, policy=html_policy)
    if strict and warnings:
        raise validation_error(warnings[0])
    _validate_source(text, entrypoint, approved_paths)
    return text, warnings


def validate_markdown(
    markdown: str, *, html_policy: HtmlPolicy = "sanitize", strict: bool = False
) -> ApprovedMarkdown:
    """Translate approved HTML and reject forbidden constructs before conversion."""
    entrypoint = PurePosixPath("input.md")
    text, warnings = _prepare_source(
        markdown, entrypoint, frozenset(), html_policy=html_policy, strict=strict
    )
    return ApprovedMarkdown(text, entrypoint=entrypoint, warnings=warnings)


def validate_document(
    document: ApprovedDocument,
    *,
    html_policy: HtmlPolicy = "sanitize",
    strict: bool = False,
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
    text, warnings = _prepare_source(
        document.markdown,
        document.entrypoint,
        approved_paths,
        html_policy=html_policy,
        strict=strict,
    )
    return ApprovedMarkdown(
        text,
        entrypoint=document.entrypoint,
        resources=document.resources,
        image_limits=document.image_limits,
        warnings=warnings,
    )


_AstEvent = tuple[str, Any]
_AST_FIELDS = {
    "pandoc-api-version": "start_array",
    "blocks": "start_array",
    "meta": "start_map",
}


def validate_pandoc_ast(
    events: Iterator[_AstEvent], markdown: ApprovedMarkdown
) -> None:
    """Validate bounded JSON events without materializing blocks or metadata."""
    if next(events, None) != ("start_map", None):
        raise validation_error(RAW_HTML)
    validator = _PandocAstValidator(
        events,
        markdown.entrypoint,
        frozenset(resource.path for resource in markdown.resources),
    )
    fields = set()
    for event, key in events:
        if event == "end_map":
            break
        member = next(events)
        if key in _AST_FIELDS:
            if key in fields or member[0] != _AST_FIELDS[key]:
                raise validation_error(RAW_HTML)
            fields.add(key)
        validator.value(member)
    if fields != _AST_FIELDS.keys() or next(events, None) is not None:
        raise validation_error(RAW_HTML)


@dataclass(slots=True)
class _PandocAstValidator:
    events: Iterator[_AstEvent]
    entrypoint: PurePosixPath
    approved_paths: frozenset[PurePosixPath]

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
                    raise validation_error(RAW_HTML)
                seen.add(key)
            if key == "t" and member[0] == "string":
                kind = member[1]
                if kind in {"RawBlock", "RawInline"}:
                    raise validation_error(RAW_HTML)
            else:
                value = self.value(member, (2, 0) if key == "c" else None)
                if key == "c":
                    target = value
        if kind in {"Image", "Link"}:
            if target is None:
                raise validation_error(RAW_HTML)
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
