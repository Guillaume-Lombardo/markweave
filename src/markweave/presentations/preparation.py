"""Prepare a documented Markdown/Marp subset without executing input directives."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Literal

import yaml
from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.rules_inline import StateInline, image
from markdown_it.token import Token
from mdit_py_plugins.utils import is_code_block
from yaml.nodes import ScalarNode

from markweave.conversion.archive import (
    ApprovedDocument,
    ArchiveLimits,
    prepare_archive,
)
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorDetail,
    diagnostic,
    validation_error,
)
from markweave.conversion.html_policy import (
    _STRUCTURE_SPAN,
    HtmlPolicy,
    escape_literal_html_starts,
    sanitize_html,
)
from markweave.conversion.image_references import (
    FRONT_MATTER_CLOSE_MESSAGE,
    front_matter_close_row,
    image_destinations,
    markdown_lines,
    pandoc_front_matter_plugin,
    yaml_mapping,
)
from markweave.conversion.images import ImageLimits
from markweave.conversion.markdown_blockquote import (
    blockquote_error_locations,
    bounded_blockquote_plugin,
)
from markweave.conversion.markdown_html import linear_html_plugin
from markweave.conversion.source_format import (
    INVALID_ENCODING,
    decode_markdown,
    normalize_markdown_source,
)
from markweave.conversion.validation import (
    MetadataLocations,
    _SourcePositions,
    validate_document,
)
from markweave.presentations.models import PresentationDialect, PresentationOptions

_PARSER = (
    MarkdownIt("commonmark", {"html": True})
    .use(bounded_blockquote_plugin)
    .use(linear_html_plugin)
    .use(pandoc_front_matter_plugin)
)


def _track_outline_structure(state: StateInline, silent: bool) -> bool:
    offsets = state.env.get("outline_structure")
    if offsets is None or not state.src.startswith(
        _STRUCTURE_SPAN, state.pos, state.posMax
    ):
        return False
    if not silent:
        offsets.append(state.env["outline_offset"] + state.pos)
    state.pos += len(_STRUCTURE_SPAN)
    return True


def _track_outline_image(state: StateInline, silent: bool) -> bool:
    if silent or "outline_offset" not in state.env:
        return image(state, silent)
    # Markdown-it tokenizes image labels as separate strings. Keep their source
    # positions relative to the complete title, including nested image labels.
    base = state.env["outline_offset"]
    state.env["outline_offset"] = base + state.pos + 2
    try:
        return image(state, silent)
    finally:
        state.env["outline_offset"] = base


_PARSER.inline.ruler.before("link", "outline_structure", _track_outline_structure)
_PARSER.inline.ruler.at("image", _track_outline_image)


def _outline_title(text: str) -> str:
    """Remove structural spans recognized as markup within a slide title."""

    if _STRUCTURE_SPAN not in text:
        return text
    offsets: list[int] = []
    _PARSER.inline.parse(
        text, _PARSER, {"outline_structure": offsets, "outline_offset": 0}, []
    )
    parts = []
    cursor = 0
    for start in offsets:
        parts.append(text[cursor:start])
        cursor = start + len(_STRUCTURE_SPAN)
    return "".join((*parts, text[cursor:]))


_CROWDED_SLIDE_WORDS = 150
_METADATA = frozenset(
    {"title", "author", "date", "subtitle", "description", "keywords"}
)
_DIRECTIVE = re.compile(r"^_?([A-Za-z][\w-]*)\s*:")
_FENCE = re.compile(r"(:{3,})(.*)")
_BARE_CLASS = re.compile(r"[^\s]+")
_SPACES = re.compile(r"[ \t]*")
_ATTRIBUTE = re.compile(
    r'(?:(?P<class_name>\.[\w-]+)|#[\w.:_-]+|[^\s={}<>]+=(?:"[^"]*"|[^\s=<>`}{\'"]+))'
)

_ALLOWED_DIV = re.compile(
    r"^(?:notes|columns|column|\{\.(?:notes|columns|column)(?:\s+width=\"?(?:100|[1-9][0-9]?)%\"?)?\})$"
)


def _div_marker(state: StateBlock, start: int, _end: int, silent: bool) -> bool:
    """Tokenize only Pandoc div markers within the current Markdown container."""
    if is_code_block(state, start):
        return False
    offset = state.bMarks[start] + state.tShift[start]
    match = _FENCE.fullmatch(state.src[offset : state.eMarks[start]])
    if match is None:
        return False
    info = match[2].strip(" \t")
    if (classes := _div_classes(info)) is None:
        return False
    if not silent:
        token = state.push("presentation_div", "", 0)
        token.map = [start, start + 1]
        token.markup = match[1]
        token.info = info
        token.meta["classes"] = classes
        token.meta["column"] = offset - state.src.rfind("\n", 0, offset)
        state.line = start + 1
    return True


def _bare_class(attributes: str) -> frozenset[str] | None:
    return frozenset({attributes}) if _BARE_CLASS.fullmatch(attributes) else None


def _div_classes(attributes: str) -> frozenset[str] | None:
    if not attributes:
        return frozenset()
    if not attributes.startswith("{"):
        return _bare_class(attributes)
    offset = 0
    classes: set[str] = set()
    while offset < len(attributes) and attributes[offset] == "{":
        offset += 1
        values = 0
        while offset < len(attributes):
            whitespace = _SPACES.match(attributes, offset)
            if whitespace is not None:
                offset = whitespace.end()
            if offset < len(attributes) and attributes[offset] == "}" and values:
                offset += 1
                break
            match = _ATTRIBUTE.match(attributes, offset)
            if match is None or (
                match.end() < len(attributes) and attributes[match.end()] not in " \t}"
            ):
                return _bare_class(attributes)
            if name := match["class_name"]:
                classes.add(name[1:])
            offset = match.end()
            values += 1
        else:
            return _bare_class(attributes)
    if offset == len(attributes):
        return frozenset(classes)
    return _bare_class(attributes)


_PARSER.block.ruler.before(
    "fence",
    "presentation_div",
    _div_marker,
    {"alt": ["paragraph", "reference", "blockquote", "list"]},
)


@dataclass(frozen=True, slots=True)
class _Div:
    opener: Token
    closer: Token | None
    end: int


@dataclass(frozen=True, slots=True)
class PresentationPlan:
    document: ApprovedDocument
    options: PresentationOptions
    titles: tuple[str, ...]
    warnings: tuple[str, ...]
    explicit_breaks: bool


def prepare_source(  # noqa: PLR0913 - explicit presentation and input policy
    source: bytes,
    *,
    archive: bool,
    archive_limits: ArchiveLimits,
    image_limits: ImageLimits,
    raster_policy: Literal["resize", "reject"] | None = None,
    dialect: PresentationDialect = PresentationDialect.AUTO,
    forward: bool = True,
    discover_images: Callable[[str], tuple[str, ...]] | None = None,
) -> ApprovedDocument:
    if archive:
        return prepare_archive(
            source,
            archive_limits,
            image_limits,
            raster_policy=raster_policy,
            forward=forward,
            discover_images=discover_images
            or (lambda markdown: presentation_images(markdown, dialect)),
        )
    if len(source) > archive_limits.max_archive_bytes:
        raise validation_error("Document source exceeds configured limits.")
    try:
        text = decode_markdown(source)
    except UnicodeError:
        raise validation_error(INVALID_ENCODING) from None
    return ApprovedDocument(text, PurePosixPath("document.md"), ())


def plan_presentation(
    document: ApprovedDocument,
    options: PresentationOptions,
    *,
    html_policy: HtmlPolicy = "sanitize",
    strict: bool = False,
) -> PresentationPlan:
    """Normalize only known syntax, preserving code and warning about ignored styling."""
    normalized, dialect, warnings, source_lines, metadata_locations = _apply_marp(
        document.markdown, options.dialect
    )
    approved = validate_document(
        replace(document, markdown=normalized, source_lines=source_lines),
        html_policy=html_policy,
        strict=strict,
        metadata_locations=metadata_locations,
    )
    warnings.extend(approved.warnings)
    normalized, source_lines, tokens = _normalize_divs(
        approved.text, approved.source_lines, warnings
    )
    prepared = replace(
        document, markdown=normalized, source_lines=source_lines, warnings=()
    )
    final = validate_document(prepared, html_policy="reject", strict=strict)
    warnings.extend(final.warnings)
    if final.text != normalized:
        with blockquote_error_locations(final.source_lines):
            tokens = _PARSER.parse(final.text)
    prepared = replace(prepared, markdown=final.text, source_lines=final.source_lines)
    outline_tokens = _visible_tokens(tokens, len(final.source_lines))
    explicit = any(t.type == "hr" and t.level == 0 for t in outline_tokens)
    titles, crowded = _outline(
        outline_tokens, final.text, options.slide_level, explicit
    )
    if crowded:
        warnings.append(
            diagnostic(
                "slide_density",
                "Some slides contain substantial text. Check their layout in PowerPoint and split them if necessary.",
            )
        )
    warnings.append(
        diagnostic(
            "slide_layout",
            "Layout overflow is not measured automatically. Review the generated slides before presenting.",
        )
    )
    return PresentationPlan(
        prepared,
        replace(options, dialect=dialect),
        titles,
        tuple(dict.fromkeys(warnings)),
        explicit,
    )


def _normalize_divs(
    markdown: str, original_lines: tuple[int, ...], warnings: list[str]
) -> tuple[str, tuple[int, ...], list[Token]]:
    lines = markdown_lines(markdown)
    source_lines = list(original_lines)
    div_edits, synthetic_quote_lines = _div_edits(lines, source_lines, warnings)
    _apply_edits(lines, source_lines, div_edits)
    with blockquote_error_locations(source_lines):
        tokens = _PARSER.parse("".join(lines))
        if _remove_empty_quote_wrappers(
            lines, source_lines, tokens, synthetic_quote_lines
        ):
            tokens = _PARSER.parse("".join(lines))
    return "".join(lines), tuple(source_lines), tokens


def presentation_images(markdown: str, dialect: PresentationDialect) -> tuple[str, ...]:
    """Return the image destinations a presentation of ``markdown`` can read.

    Discovery uses the sanitize policy to include images from supported HTML.
    The packaged Markdown is preserved, and presentation planning applies the
    configured HTML policy to that source before rendering.
    """
    text, _, warnings, source_lines, _ = _apply_marp(
        markdown, dialect, allow_invalid_html=True
    )
    html_edits: list[tuple[int, int, str]] = []
    with blockquote_error_locations(source_lines):
        try:
            sanitized, _ = sanitize_html(text, source_edits=html_edits)
        except ConversionError as error:
            if error.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY:
                raise
            sanitized = text
    if text != sanitized:
        positions = _SourcePositions.from_edits(
            text, sanitized, html_edits, source_lines
        )
        source_lines = tuple(
            positions.original_line(index)
            for index in range(1, len(markdown_lines(sanitized)) + 1)
        )
    normalized, normalized_lines, _ = _normalize_divs(sanitized, source_lines, warnings)
    with blockquote_error_locations(source_lines):
        destinations = image_destinations(sanitized)
    with blockquote_error_locations(normalized_lines):
        return (*destinations, *image_destinations(normalized))


def _apply_marp(
    markdown: str, dialect: PresentationDialect, *, allow_invalid_html: bool = False
) -> tuple[str, PresentationDialect, list[str], tuple[int, ...], MetadataLocations]:
    markdown = normalize_markdown_source(markdown)
    lines = markdown_lines(markdown)
    tokens = _PARSER.parse(markdown)
    warnings: list[str] = []
    edits: list[tuple[int, int, str]] = []
    dialect, edits, metadata_locations = _metadata_edits(
        tokens, lines, dialect, warnings
    )
    if dialect is PresentationDialect.AUTO:
        dialect = PresentationDialect.MARKDOWN
    if dialect is PresentationDialect.MARP:
        tokens = _marp_view_tokens(
            markdown, tokens, allow_invalid_html=allow_invalid_html
        )
    note_locations: dict[tuple[int, int], tuple[int, ...]] = {}
    for token in tokens:
        if token.type != "html_block" or token.map is None:
            continue
        comment = token.content.strip()
        if dialect is not PresentationDialect.MARP:
            continue
        start, end = token.map
        if not (comment.startswith("<!--") and comment.endswith("-->")):
            _warn_hidden_comment(token.content, start, lines, warnings)
            continue
        body = comment[4:-3]
        note = body.lstrip()
        directive = _DIRECTIVE.match(note)
        if directive and directive.group(1) != "notes":
            warnings.append(
                diagnostic(
                    "marp_directive",
                    "Unsupported Marp directive is not applied; the PowerPoint template controls appearance.",
                    (start + 1, 1),
                )
            )
            replacement = ""
        else:
            if directive:
                note = note[directive.end() :].lstrip()
            first_line = start + 1 + body.count("\n", 0, len(body) - len(note))
            note = note.rstrip()
            replacement = "::: notes\n" + note + "\n:::\n"
            note_locations[start, end] = (
                start + 1,
                *range(first_line, first_line + note.count("\n") + 1),
                end,
            )
        edits.append((start, end, replacement))
    source_lines = list(range(1, len(lines) + 1))
    _apply_edits(lines, source_lines, edits, locations=note_locations)
    return "".join(lines), dialect, warnings, tuple(source_lines), metadata_locations


def _marp_view_tokens(
    markdown: str, tokens: list[Token], *, allow_invalid_html: bool
) -> list[Token]:
    """Parse Marp comments as they remain after D3's literal escapes."""
    if not any(
        token.type == "html_block" and not token.content.lstrip().startswith("<!--")
        for token in tokens
    ):
        return tokens
    try:
        # An HTML block that D3 renders literally, such as an unfinished
        # `<script`, a `<pre>` without a closing tag, or `<!ELEMENT`, can own
        # the lines of a later note. Change only the parser's view. D3 still
        # sees the submitted text and produces its warning or rejection at the
        # original location.
        visible = escape_literal_html_starts(markdown)
    except ConversionError as error:
        if (
            not allow_invalid_html
            or error.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
        ):
            raise
        return tokens
    return tokens if visible == markdown else _PARSER.parse(visible)


def _warn_hidden_comment(
    content: str, start: int, lines: list[str], warnings: list[str]
) -> None:
    """Name a complete comment that another HTML block keeps from being a note."""
    opening = content.find("<!--")
    if opening < 0 or content.find("-->", opening + 4) < 0:
        return
    line = start + 1 + content.count("\n", 0, opening)
    column = lines[line - 1].find("<!--") + 1 if line <= len(lines) else 0
    warnings.append(
        diagnostic(
            "marp_note_dropped",
            "HTML comment that shares an HTML block with other content is not used as a speaker note.",
            (line, column or 1),
        )
    )


def _metadata_edits(
    tokens: list,
    lines: list[str],
    dialect: PresentationDialect,
    warnings: list[str],
) -> tuple[PresentationDialect, list[tuple[int, int, str]], MetadataLocations]:
    edits: list[tuple[int, int, str]] = []
    locations: MetadataLocations = {}
    for token in tokens:
        if token.type != "front_matter" or token.map is None:
            continue
        opening_line = token.map[0] + 1
        # Replace only the block Pandoc would also read as metadata.
        closing_row = front_matter_close_row(lines, token)
        if closing_row is not None:
            raise validation_error(
                FRONT_MATTER_CLOSE_MESSAGE,
                category="yaml_front_matter",
                location=(closing_row + 1, 1),
            )
        # Like document validation, refuse aliases before they become copies.
        mapping = yaml_mapping(token.content, opening_line, allow_aliases=False)
        entries = mapping.value if mapping is not None else []
        metadata = {}
        for key_node, value_node in entries:
            location = (
                opening_line + 1 + key_node.start_mark.line,
                key_node.start_mark.column + 1,
            )
            if (
                not isinstance(key_node, ScalarNode)
                or key_node.tag != "tag:yaml.org,2002:str"
            ):
                raise validation_error(
                    "Use text keys in presentation metadata.",
                    category="yaml_front_matter",
                    location=location,
                )
            metadata[key_node.value] = (value_node, location)
        marp_value, _ = metadata.get("marp", (None, None))
        marp = (
            isinstance(marp_value, ScalarNode)
            and marp_value.tag == "tag:yaml.org,2002:bool"
            and marp_value.value.lower() in {"yes", "true", "on"}
        )
        if dialect is PresentationDialect.AUTO:
            dialect = PresentationDialect.MARP if marp else PresentationDialect.MARKDOWN
        accepted = {}
        for key, (node, location) in metadata.items():
            if key == "marp" and dialect is PresentationDialect.MARP:
                if not marp:
                    raise validation_error(
                        "Marp metadata must declare marp: true.",
                        category="marp_metadata",
                        location=location,
                    )
            elif (
                key in _METADATA
                and isinstance(node, ScalarNode)
                and node.tag
                in {
                    "tag:yaml.org,2002:str",
                    "tag:yaml.org,2002:int",
                    "tag:yaml.org,2002:float",
                }
            ):
                accepted[key] = node.value
            else:
                warnings.append(
                    diagnostic(
                        "presentation_metadata",
                        "Unsupported metadata or styling is not applied; the PowerPoint template controls appearance.",
                        location,
                    )
                )
        replacement = ""
        if accepted:
            serialized = yaml.safe_dump(accepted, allow_unicode=True, sort_keys=True)
            replacement = f"---\n{serialized}---\n"
            locations.update(_metadata_locations(serialized, metadata, opening_line))
        edits.append((token.map[0], token.map[1], replacement))
    return dialect, edits, locations


def _metadata_locations(
    serialized: str, original: dict, opening_line: int
) -> MetadataLocations:
    mapping = yaml_mapping(serialized, opening_line)
    locations: MetadataLocations = {}
    if mapping is not None:
        for key, value in mapping.value:
            submitted = original[key.value][0].start_mark
            normalized = value.start_mark
            if normalized is not None and submitted is not None:
                locations[
                    (opening_line + 1 + normalized.line, normalized.column + 1)
                ] = (
                    opening_line + 1 + submitted.line,
                    submitted.column + 1,
                )
    return locations


def _apply_edits(
    lines: list[str],
    source_lines: list[int],
    edits: list[tuple[int, int, str]],
    *,
    locations: Mapping[tuple[int, int], tuple[int, ...]] | None = None,
) -> None:
    # Reverse equal-position insertions too, so outer prefixes end up first.
    ordered = sorted(edits, key=lambda edit: edit[:2])
    for start, end, replacement in reversed(ordered):
        new_lines = markdown_lines(replacement)
        original = source_lines[start:end] or source_lines[start : start + 1]
        lines[start:end] = new_lines
        if locations is not None and (start, end) in locations:
            source_lines[start:end] = locations[start, end]
        else:
            source_lines[start:end] = [
                original[min(index, len(original) - 1)]
                for index in range(len(new_lines))
            ]


def _divs(tokens: list[Token], line_count: int) -> list[_Div]:
    active: list[Token] = []
    divs: list[_Div] = []
    for token in tokens:
        if token.map is not None:
            line = token.map[0]
            while active and active[-1].level > token.level:
                divs.append(_Div(active.pop(), None, line))
        if token.type != "presentation_div" or token.map is None:
            continue
        if token.info:
            active.append(token)
            continue
        owner = next(
            (
                position
                for position in range(len(active) - 1, -1, -1)
                if active[position].level == token.level
                and len(active[position].markup) <= len(token.markup)
            ),
            None,
        )
        if owner is not None:
            divs.extend(
                _Div(opening, None, token.map[0]) for opening in active[owner + 1 :]
            )
            divs.append(_Div(active[owner], token, token.map[0]))
            del active[owner:]
    divs.extend(_Div(opening, None, line_count) for opening in active)
    return sorted(divs, key=lambda div: _marker_line(div.opener))


def _marker_line(token: Token) -> int:
    assert token.map is not None  # noqa: S101 - div marker tokens have a source map
    return token.map[0]


def _first_retained_line(
    lines: list[str], start: int, end: int, removed_markers: set[int]
) -> int | None:
    return next(
        (
            index
            for index in range(start, end)
            if index not in removed_markers and lines[index].strip(" \t\r\n>")
        ),
        None,
    )


def _list_prefix_edit(
    lines: list[str], div: _Div, item_end: int, removed_markers: set[int]
) -> tuple[int, int, str] | None:
    token = div.opener
    start = _marker_line(token)
    first_content = _first_retained_line(lines, start + 1, item_end, removed_markers)
    if first_content is None:
        return None
    # Reopen the list at its first content line, after any slide separators
    # emitted by the removed fences. The content retains its original indent.
    prefix = lines[start][: token.meta["column"] - 1]
    return first_content, first_content, prefix + "\n"


def _is_page_break(token: Token) -> bool:
    return bool({"page-break", ".page-break"} & token.meta["classes"])


def _div_edits(
    lines: list[str], source_lines: list[int], warnings: list[str]
) -> tuple[list[tuple[int, int, str]], set[int]]:
    edits: list[tuple[int, int, str]] = []
    synthetic_quote_lines: set[int] = set()
    with blockquote_error_locations(source_lines):
        tokens = _PARSER.parse("".join(lines))
    item_ends = {
        token.map[0]: token.map[1]
        for token in tokens
        if token.type == "list_item_open" and token.map is not None
    }
    removed = [
        div
        for div in _divs(tokens, len(lines))
        if not _ALLOWED_DIV.fullmatch(div.opener.info)
    ]
    removed_markers = {
        _marker_line(token)
        for div in removed
        for token in (div.opener, div.closer)
        if token is not None
    }
    # An unwrapped div may itself open a nested list item. Its source line
    # retains the nested marker and is a valid place to reopen the outer list.
    removed_markers.difference_update(
        index
        for div in removed
        if not _is_page_break(div.opener)
        and (index := _marker_line(div.opener)) in item_ends
    )
    for div in removed:
        token = div.opener
        index = _marker_line(token)
        column = token.meta["column"]
        prefix = lines[index][: column - 1]
        replacement = prefix + "\n"
        page_break = _is_page_break(token)
        if page_break:
            replacement = "\n---\n\n"
            if index in item_ends and (
                prefix_edit := _list_prefix_edit(
                    lines, div, item_ends[index], removed_markers
                )
            ):
                edits.append(prefix_edit)
        else:
            warnings.append(
                diagnostic(
                    "presentation_div",
                    "Unsupported fenced div was unwrapped. Its content was kept.",
                    (source_lines[index], column),
                )
            )
        if not page_break and ">" in prefix and not prefix.strip(" \t>"):
            synthetic_quote_lines.add(source_lines[index])
        edits.append((index, index + 1, replacement))
        if div.closer is not None:
            index = _marker_line(div.closer)
            column = div.closer.meta["column"]
            prefix = lines[index][: column - 1]
            if ">" in prefix:
                synthetic_quote_lines.add(source_lines[index])
            edits.append((index, index + 1, prefix + "\n"))
    return edits, synthetic_quote_lines


def _remove_empty_quote_wrappers(
    lines: list[str], source_lines: list[int], tokens: list[Token], synthetic: set[int]
) -> bool:
    """Keep inserted continuation markers only inside a quote with real content."""
    if not synthetic:
        return False
    retained: set[int] = set()
    for token in tokens:
        if token.type != "blockquote_open" or token.map is None:
            continue
        indices = range(*token.map)
        if any(lines[index].strip(" \t\r\n>") for index in indices):
            retained.update(
                index for index in indices if source_lines[index] in synthetic
            )

    literal_lines = {
        index
        for token in tokens
        if token.type in {"code_block", "fence", "inline", "html_block"} and token.map
        for index in range(*token.map)
        if source_lines[index] in synthetic
    }
    retained.difference_update(literal_lines)
    removed = {
        index
        for index, source_line in enumerate(source_lines)
        if source_line in synthetic
        and index not in retained
        and ">" in lines[index]
        and not lines[index].strip(" \t\r\n>")
    }
    # Removing a whole top-level block must not join its neighbors. In
    # particular, a slide rule adjacent to text can become a Setext heading.
    separators = {
        token.map[1] - 1
        for token in tokens
        if token.type in {"blockquote_open", "code_block"}
        and token.level == 0
        and token.map is not None
        and removed.issuperset(range(*token.map))
    }
    for index in sorted(removed, reverse=True):
        if index in separators:
            lines[index] = "\n"
        else:
            del lines[index]
            del source_lines[index]
    return bool(removed)


def _rule_boundaries(  # noqa: PLR0912 - mirror the retained PowerPoint block boundaries
    tokens: list[Token],
) -> list[tuple[int, str]]:
    boundaries: list[tuple[int, str]] = []
    start: int | None = None
    title: str | None = None
    block_count = 0
    after_columns = False
    for index, token in enumerate(tokens):
        if token.map is None or token.level != 0 or token.type == "front_matter":
            continue
        if token.type == "presentation_div":
            if not token.info:
                continue
            if "notes" in token.meta["classes"] and after_columns:
                continue
        after_columns = False
        if token.type == "hr":
            if start is not None:
                boundaries.append((start, title or "Untitled slide"))
            start, title, block_count = None, None, 0
            continue
        if token.type == "presentation_div" and "columns" in token.meta["classes"]:
            if start is not None and (block_count != 1 or title is None):
                boundaries.append((start, title or "Untitled slide"))
                start, title = None, None
            boundaries.append(
                (
                    start if start is not None else token.map[0],
                    title or "Untitled slide",
                )
            )
            start, title, block_count = None, None, 0
            after_columns = True
            continue
        if start is None:
            start = token.map[0]
        if token.type == "heading_open" and title is None:
            title = _outline_title(tokens[index + 1].content)[:200]
        if token.type != "inline":
            block_count += 1
    if start is not None:
        boundaries.append((start, title or "Untitled slide"))
    return boundaries


def _outline(
    tokens: list, text: str, slide_level: int, explicit: bool
) -> tuple[tuple[str, ...], bool]:
    if explicit:
        boundaries = _rule_boundaries(tokens)
    else:
        boundaries = [(0, "Untitled slide")]
        for index, token in enumerate(tokens):
            if token.map is None or token.level != 0 or token.type != "heading_open":
                continue
            title = _outline_title(tokens[index + 1].content)[:200]
            if int(token.tag[1:]) <= slide_level:
                if boundaries[-1] == (0, "Untitled slide"):
                    boundaries[-1] = (token.map[0], title)
                else:
                    boundaries.append((token.map[0], title))
            elif boundaries[-1][1] == "Untitled slide":
                boundaries[-1] = (boundaries[-1][0], title)
    lines = markdown_lines(text)
    crowded = any(
        len(" ".join(lines[start:end]).split()) > _CROWDED_SLIDE_WORDS
        for (start, _), (end, _) in zip(
            boundaries, [*boundaries[1:], (len(lines), "")], strict=False
        )
    )
    titles = tuple(title for _, title in boundaries)
    metadata = next((t for t in tokens if t.type == "front_matter"), None)
    if metadata is not None:
        title = (yaml.safe_load(metadata.content) or {}).get("title")
        if title:
            titles = (_outline_title(str(title)), *titles)
    return titles, crowded


def _visible_tokens(tokens: list[Token], line_count: int) -> list[Token]:
    """Do not mistake headings, rules or div syntax inside notes/code for slides."""
    embedded = {
        index
        for div in _divs(tokens, line_count)
        if div.opener.info and _ALLOWED_DIV.fullmatch(div.opener.info)
        for index in range(_marker_line(div.opener) + 1, div.end)
    }
    return [
        token for token in tokens if token.map is None or token.map[0] not in embedded
    ]
