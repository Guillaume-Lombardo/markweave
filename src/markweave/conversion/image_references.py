"""Markdown image-reference discovery and path resolution shared by the service
and the CLI packaging client.

This module is the single source of truth for which image destinations a Markdown
document contains and how a local destination resolves inside a package. It
depends only on the parser libraries of the ``packaging`` extra and never imports
image engines, so the remote CLI can reuse it without the server installation.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

import yaml
from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.token import Token
from mdit_py_plugins.front_matter.index import _front_matter_rule
from yaml.events import AliasEvent
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorDetail,
    reference_preview,
    validation_error,
)
from markweave.conversion.html_block_boundaries import pandoc_html_block_boundaries
from markweave.conversion.markdown_blockquote import bounded_blockquote_plugin
from markweave.conversion.markdown_footnote_ref import linear_footnote_plugin
from markweave.conversion.markdown_footnotes import pandoc_footnote_blocks
from markweave.conversion.markdown_html import linear_html_plugin

INVALID_IMAGE_PATH = "Markdown image path is invalid."
ESCAPING_IMAGE_PATH = "Markdown image path escapes the archive."
MISSING_IMAGE = "Markdown image is missing or unapproved."
IMAGE_ATTACHMENT_HELP = "Attach the folder or a ZIP containing the image."
INVALID_METADATA = "Markdown input contains invalid YAML metadata. Check indentation, quotes, and key: value syntax between the front matter delimiters."

REMOTE_RESOURCE = re.compile(r"(?i)^(?:[a-z][a-z0-9+.-]*(?::|%3a)|//|%2f%2f)")
_MAX_URL_DECODE_PASSES = 2


class _ResourceParser(MarkdownIt):
    def validateLink(self, url: str) -> bool:
        """Tokenize every destination so validation, not the parser, decides policy."""

        return True


def _pandoc_front_matter_rule(
    state: StateBlock, start: int, end: int, silent: bool
) -> bool:
    # Front matter opens only at the first character of the document. Inside a
    # first list item or block quote the rule also runs on line 0, but there it
    # would count the container's leading marker as a delimiter dash.
    if start != 0 or state.bMarks[0] + state.tShift[0] != 0:
        return False
    # Pandoc reads the initial delimiter as a thematic break if a blank line
    # follows it, even when another delimiter occurs later in the document.
    if end > 1 and state.isEmpty(1):
        return False
    return _front_matter_rule(state, start, end, silent)


def pandoc_front_matter_plugin(parser: MarkdownIt) -> None:
    """Keep the shared front matter rule with Pandoc's blank-line exception."""
    parser.block.ruler.before(
        "table",
        "front_matter",
        _pandoc_front_matter_rule,
        {"alt": ["paragraph", "reference", "blockquote", "list"]},
    )


MARKDOWN = (
    _ResourceParser("commonmark", {"html": True})
    .use(bounded_blockquote_plugin)
    .use(linear_html_plugin)
    .use(pandoc_front_matter_plugin)
    .use(linear_footnote_plugin)
    .use(pandoc_footnote_blocks)
    .use(pandoc_html_block_boundaries)
)
METADATA_MARKDOWN = (
    _ResourceParser("commonmark", {"html": True})
    .use(bounded_blockquote_plugin, report_line=False)
    .use(linear_html_plugin)
    .use(linear_footnote_plugin)
    .use(pandoc_footnote_blocks)
    .use(pandoc_html_block_boundaries)
)


def markdown_lines(text: str) -> list[str]:
    """Split at the same line endings as CommonMark, preserving the terminators."""
    return re.findall(r"[^\r\n]*(?:\r\n?|\n)|[^\r\n]+$", text)


def walk(tokens: list[Token]) -> Iterator[Token]:
    """Yield every token, including inline children, in document order."""

    for token in tokens:
        yield token
        if token.children:
            yield from walk(token.children)


FRONT_MATTER_CLOSE_MESSAGE = (
    "Close YAML front matter with --- or ... at the start of a line."
)
# Pandoc ends a YAML metadata block only at one of these lines, at column 0.
_PANDOC_FRONT_MATTER_END = re.compile(r"(?:---|\.\.\.)[ \t]*")


def front_matter_close_row(lines: list[str], token: Token) -> int | None:
    """Return the 0-based closing row if Pandoc would not end the block there.

    markdown-it also closes front matter on a delimiter indented by up to three
    spaces or longer than three dashes, while Pandoc keeps reading YAML after
    it. Validation would then check less metadata than Pandoc reads.
    """

    if token.map is None:
        return None
    row = token.map[1] - 1
    closing = lines[row].rstrip("\r\n") if row < len(lines) else ""
    return None if _PANDOC_FRONT_MATTER_END.fullmatch(closing) else row


YAML_ALIAS_MESSAGE = (
    "YAML front matter must not use anchors or aliases. Repeat the value instead."
)


class _YamlAliasError(Exception):
    def __init__(self, mark: yaml.Mark) -> None:
        super().__init__()
        self.mark = mark


class _NoAliasLoader(yaml.SafeLoader):
    """Compose YAML nodes, refusing anchors and aliases before they are reused.

    Pandoc parses every alias occurrence as its own Markdown document, so one
    aliased scalar can multiply note copies and nested aliases grow
    exponentially, while validation would see the shared node once.
    """

    def compose_node(self, parent: Node | None, index: object) -> Node | None:
        event = self.peek_event()
        if isinstance(event, AliasEvent) or getattr(event, "anchor", None):
            raise _YamlAliasError(event.start_mark)
        return super().compose_node(parent, index)


def yaml_mapping(
    metadata: str, opening_line: int, *, allow_aliases: bool = True
) -> MappingNode | None:
    """Parse bounded front matter without constructing YAML values.

    Markdown validation passes ``allow_aliases=False``: Pandoc metadata must not
    reuse nodes, while image discovery and HTML sanitization still read them.
    """
    loader = yaml.SafeLoader if allow_aliases else _NoAliasLoader
    try:
        root = yaml.compose(metadata, Loader=loader)
    except _YamlAliasError as error:
        raise validation_error(
            YAML_ALIAS_MESSAGE,
            category="yaml_front_matter",
            location=(opening_line + 1 + error.mark.line, error.mark.column + 1),
        ) from None
    except (yaml.YAMLError, RecursionError) as error:
        mark = getattr(error, "problem_mark", None)
        location = (
            (opening_line + 1 + mark.line, mark.column + 1)
            if mark is not None
            else (opening_line, 1)
        )
        raise validation_error(
            INVALID_METADATA, category="yaml_front_matter", location=location
        ) from None
    if root is not None and not isinstance(root, MappingNode):
        raise validation_error(
            "YAML front matter must contain a mapping. Use key: value pairs.",
            category="yaml_front_matter",
            location=(
                opening_line + 1 + root.start_mark.line,
                root.start_mark.column + 1,
            ),
        )
    return root


def metadata_scalars(
    metadata: str, opening_line: int = 1, *, allow_aliases: bool = True
) -> Iterator[ScalarNode]:
    """Yield every YAML scalar node of one front-matter block."""
    root = yaml_mapping(metadata, opening_line, allow_aliases=allow_aliases)
    if root is None:
        return
    pending: list[Node] = [root]
    seen: set[int] = set()
    while pending:
        node = pending.pop()
        identity = id(node)
        if identity in seen:
            continue
        seen.add(identity)
        if isinstance(node, ScalarNode):
            yield node
        elif isinstance(node, SequenceNode):
            pending.extend(node.value)
        elif isinstance(node, MappingNode):
            for key, value in node.value:
                pending.extend((key, value))


def image_destinations(markdown: str) -> tuple[str, ...]:
    """Return every image ``src`` the service validates, including metadata images.

    Destinations are returned as the parser normalizes them, before any local or
    remote policy decision.
    """

    tokens = _image_tokens(markdown, MARKDOWN)
    destinations = [_image_source(token) for token in tokens if token.type == "image"]
    for token in tokens:
        if token.type != "front_matter" or token.map is None:
            continue
        for scalar in metadata_scalars(token.content, token.map[0] + 1):
            destinations.extend(
                _image_source(token)
                for token in _image_tokens(scalar.value, METADATA_MARKDOWN)
                if token.type == "image"
            )
    return tuple(destinations)


def _image_tokens(markdown: str, parser: MarkdownIt) -> tuple[Token, ...]:
    # Keep the original Markdown bytes for the archive. Only use the translation
    # to discover destinations that the service reads after HTML normalization.
    if "<" in markdown:
        from markweave.conversion.html_policy import sanitize_html  # noqa: PLC0415

        # The worker applies its configured policy and reports validation errors.
        try:
            markdown, _ = sanitize_html(markdown, metadata=parser is METADATA_MARKDOWN)
        except ConversionError as error:
            if error.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY:
                raise
    return tuple(walk(parser.parse(markdown)))


def decoded_destination_variants(resource: str) -> tuple[str, ...]:
    """Return a destination and up to two percent-decoded variants."""

    variants = [resource]
    for _ in range(_MAX_URL_DECODE_PASSES):
        decoded = unquote(variants[-1], encoding="utf-8", errors="replace")
        if decoded == variants[-1]:
            break
        variants.append(decoded)
    return tuple(variants)


def is_remote_destination(resource: str) -> bool:
    """Whether a destination names a scheme or network location."""

    return any(
        REMOTE_RESOURCE.search(value)
        for value in decoded_destination_variants(resource)
    )


def strip_image_suffix(resource: str) -> str:
    """Remove literal query and fragment delimiters from a local image URL."""

    return resource.partition("#")[0].partition("?")[0]


def missing_image_message(resource: str) -> str:
    return f"{MISSING_IMAGE} Reference: {reference_preview(resource)!r}. {IMAGE_ATTACHMENT_HELP}"


def decoded_local_path(resource: str) -> PurePosixPath:
    """Decode one local image destination or raise the stable invalid-path error."""

    resource = strip_image_suffix(resource)
    try:
        parsed = urlsplit(resource)
    except ValueError:
        raise validation_error(INVALID_IMAGE_PATH) from None
    if re.search(r"(?i)%(?:2e|2f|5c)", resource):
        raise validation_error(INVALID_IMAGE_PATH)
    try:
        decoded = unquote(parsed.path, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        raise validation_error(INVALID_IMAGE_PATH) from None
    if unquote(decoded, encoding="utf-8", errors="replace") != decoded:
        raise validation_error(INVALID_IMAGE_PATH)
    if (
        not decoded
        or "\0" in decoded
        or "\\" in decoded
        or decoded.startswith("/")
        or "?" in decoded
        or "#" in decoded
    ):
        raise validation_error(INVALID_IMAGE_PATH)
    relative = PurePosixPath(decoded)
    if relative.parts and ":" in relative.parts[0]:
        raise validation_error(INVALID_IMAGE_PATH)
    return relative


def resolve_local_image_path(resource: str, entrypoint: PurePosixPath) -> PurePosixPath:
    """Resolve a local destination relative to the package entrypoint.

    Raises the stable invalid or escaping error. The result may be empty when the
    destination names the entrypoint's own directory.
    """

    relative = decoded_local_path(resource)
    resolved: list[str] = list(entrypoint.parent.parts)
    if resolved == ["."]:
        resolved.clear()
    for part in relative.parts:
        if part in {"", "."}:
            continue
        if part == "..":
            if not resolved:
                raise validation_error(ESCAPING_IMAGE_PATH)
            resolved.pop()
            continue
        resolved.append(part)
    return PurePosixPath(*resolved)


def _image_source(token: Token) -> str:
    source = token.attrGet("src")
    return source if isinstance(source, str) else ""
