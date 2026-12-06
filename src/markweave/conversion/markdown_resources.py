"""Rewrite Markdown destinations without reserializing the document."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import quote

from markdown_it import MarkdownIt
from markdown_it.renderer import RendererHTML
from markdown_it.rules_inline import StateInline, autolink, image, link
from markdown_it.token import Token
from yaml.nodes import ScalarNode

from markweave.conversion.errors import validation_error
from markweave.conversion.html_policy import (
    _STRUCTURE_SPAN,
    _front_matter,
    _line_offsets,
    _literal,
    _source_environment,
    _source_parser,
    _SourceMarkup,
)
from markweave.conversion.image_references import (
    is_remote_destination,
    strip_image_suffix,
)
from markweave.conversion.link_policy import (
    is_http_url,
    is_safe_external_link,
    link_action,
)

_ALT_RENDERER = RendererHTML()
_DESTINATION_CANDIDATE = re.compile(r"\]\(|\]:|<")
_INLINE_CANDIDATE = re.compile(r"\[|<")
_DestinationRule = Callable[[StateInline, bool], bool]


@dataclass(frozen=True)
class ResourceWarning:
    category: str
    reason: str
    location: tuple[int, int | None] | None
    metadata: bool

    def summary(self) -> str:
        location = ""
        if self.location is not None:
            line, column = self.location
            location = f" at {line}" if column is None else f" at {line}:{column}"
        return f"{self.category}{location}: {self.reason}"


def _edit(state: StateInline, start: int, end: int, replacement: str) -> None:
    positions = state.env["inline_positions"]
    base = state.env["inline_offset"]
    first = positions[base + start]
    last = positions[base + end - 1]
    if first is None or last is None:
        raise validation_error("Markdown resource could not be located in the source.")
    state.env["resource_edits"].append((first, last + 1, replacement))


def _warn(state: StateInline, start: int, category: str, message: str) -> None:
    position = state.env["inline_positions"][state.env["inline_offset"] + start]
    location = state.env["metadata_location"]
    if location is None and position is not None and not state.env["metadata"]:
        lines = state.env["lines"]
        row = bisect_right(lines, position) - 1
        location = (row + 1, position - lines[row] + 1)
    state.env["warnings"].setdefault(
        category, ResourceWarning(category, message, location, state.env["metadata"])
    )


def _destination(value: str, token: Token) -> str:
    escaped = quote(value, safe=":/?@&=+$,;#%~-_.![]*").replace("&", "&amp;")
    title = token.attrGet("title")
    return f'<{escaped}> "{_literal(str(title))}"' if title else f"<{escaped}>"


def _link_rule(rule: _DestinationRule, state: StateInline, silent: bool) -> bool:
    start, first = state.pos, len(state.tokens)
    if not rule(state, silent):
        return False
    if silent or state.env["inside_image"]:
        return True
    link_token = next(
        token for token in state.tokens[first:] if token.type == "link_open"
    )
    destination = str(link_token.attrGet("href"))
    action = link_action(destination)
    if action == "plain":
        _warn(state, start, "file_link_removed", "File link rendered as text.")
        if rule is autolink:
            _edit(
                state, start, state.pos, _literal(state.src[start + 1 : state.pos - 1])
            )
        else:
            label_end = state.md.helpers.parseLinkLabel(state, start, True)
            # Keep the label inline, even when it starts with a heading or rule
            # marker. The formatter drops these empty structural spans.
            _edit(state, start, start + 1, _STRUCTURE_SPAN)
            _edit(state, label_end, state.pos, _STRUCTURE_SPAN)
    return True


def _track_link(state: StateInline, silent: bool) -> bool:
    return _link_rule(link, state, silent)


def _track_autolink(state: StateInline, silent: bool) -> bool:
    return _link_rule(autolink, state, silent)


def _track_image(state: StateInline, silent: bool) -> bool:
    if silent or state.env["inside_image"]:
        return image(state, silent)
    start = state.pos
    state.env["inside_image"] = True
    try:
        if not image(state, silent):
            return False
    finally:
        state.env["inside_image"] = False
    token = state.tokens[-1]
    destination = str(token.attrGet("src"))
    if is_http_url(destination):
        alt = _ALT_RENDERER.renderInlineAsText(
            token.children, state.md.options, state.env
        )
        label = _literal(" ".join(alt.split()) or "Remote image")
        secure_url = "https:" + destination.partition(":")[2]
        if state.linkLevel == 0 and is_safe_external_link(destination):
            label = f"[{label}]({_destination(secure_url, token)})"
        _warn(
            state,
            start,
            "remote_image_omitted",
            "Remote image replaced with its description.",
        )
        _edit(state, start, state.pos, label)
    elif not is_remote_destination(destination):
        path = strip_image_suffix(destination)
        if path != destination:
            _warn(
                state, start, "image_suffix_removed", "Image query or fragment removed."
            )
        rename_image = state.env["rename_image"]
        if rename_image is not None:
            path = rename_image(path)
        if path != destination:
            label_end = state.md.helpers.parseLinkLabel(state, start + 1)
            _edit(state, label_end + 1, state.pos, f"({_destination(path, token)})")
    return True


def _parser(*, metadata: bool) -> MarkdownIt:
    parser = _source_parser(metadata=metadata)
    parser.inline.ruler.at("link", _track_link)
    parser.inline.ruler.at("autolink", _track_autolink)
    parser.inline.ruler.at("image", _track_image)
    return parser


_SOURCE = _parser(metadata=False)
_SCALAR = _parser(metadata=True)


@dataclass
class _ResourceRewriter:
    rename_image: Callable[[str], str] | None
    warnings: dict[str, ResourceWarning] = field(default_factory=dict)

    def scalar(self, node: ScalarNode, first: int) -> str:
        mark = node.start_mark
        location = (first + 2 + mark.line, mark.column + 1) if mark else (first + 1, 1)
        return _rewrite(node.value, self, metadata=True, metadata_location=location)


def _rewrite(
    text: str,
    rewriter: _ResourceRewriter,
    *,
    metadata: bool,
    source_edits: list[tuple[int, int, str]] | None = None,
    metadata_location: tuple[int, int] | None = None,
) -> str:
    if not _DESTINATION_CANDIDATE.search(text) and (
        metadata or not text.lstrip(" \t").startswith("---")
    ):
        return text
    original = text
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "\ufffd")
    lines = _line_offsets(text)
    edits: list[tuple[int, int, str]] = []
    env = _source_environment(
        _SourceMarkup(lines, metadata), "reject", _INLINE_CANDIDATE
    )
    env.update(
        inside_image=False,
        resource_edits=edits,
        warnings=rewriter.warnings,
        metadata_location=metadata_location,
        rename_image=rewriter.rename_image,
    )
    tokens = (_SCALAR if metadata else _SOURCE).parse(text, env)
    for token in tokens:
        if token.type == "front_matter" and token.map is not None:
            first, last = token.map
            begin, end = lines[first + 1], lines[last - 1]
            replacement = _front_matter(
                text[begin:end],
                lambda node, first=first: rewriter.scalar(node, first),
                opening_line=first + 1,
            )
            if replacement != text[begin:end]:
                edits.append((begin, end, replacement))
    if not edits:
        return original
    parts: list[str] = []
    cursor = 0
    ordered = sorted(edits)
    if source_edits is not None:
        source_edits.extend(ordered)
    for start, end, replacement in ordered:
        parts.extend((text[cursor:start], replacement))
        cursor = end
    return "".join((*parts, text[cursor:]))


def rewrite_destinations(
    markdown: str,
    *,
    rename_image: Callable[[str], str] | None = None,
    metadata: bool = False,
    source_edits: list[tuple[int, int, str]] | None = None,
) -> tuple[str, tuple[ResourceWarning, ...]]:
    """Apply D18 to Markdown after translating HTML images and anchors."""

    rewriter = _ResourceRewriter(rename_image)
    text = _rewrite(
        markdown,
        rewriter,
        metadata=metadata,
        source_edits=source_edits,
    )
    return text, tuple(rewriter.warnings.values())
