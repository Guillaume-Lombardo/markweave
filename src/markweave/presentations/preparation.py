"""Prepare a documented Markdown/Marp subset without executing input directives."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Literal

import yaml
from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.front_matter import front_matter_plugin
from yaml.nodes import ScalarNode

from markweave.conversion.archive import (
    ApprovedDocument,
    ArchiveLimits,
    prepare_archive,
)
from markweave.conversion.errors import diagnostic, validation_error
from markweave.conversion.image_references import markdown_lines, yaml_mapping
from markweave.conversion.images import ImageLimits
from markweave.conversion.validation import validate_document
from markweave.presentations.models import PresentationDialect, PresentationOptions

_PARSER = MarkdownIt("commonmark", {"html": True}).use(front_matter_plugin)
_CROWDED_SLIDE_WORDS = 150
_METADATA = frozenset(
    {"title", "author", "date", "subtitle", "description", "keywords"}
)
_DIRECTIVE = re.compile(r"^_?([A-Za-z][\w-]*)\s*:")
_FENCE = re.compile(r"^( {0,3})(:{3,})[ \t]*(.*?)[ \t]*$")
_TRAILING_FENCE = re.compile(r"[ \t]+:+$")
_ALLOWED_DIV = re.compile(
    r"^(?:notes|columns|column|\{\.(?:notes|columns|column)(?:\s+width=\"?(?:100|[1-9][0-9]?)%\"?)?\})$"
)


@dataclass(frozen=True, slots=True)
class PresentationPlan:
    document: ApprovedDocument
    options: PresentationOptions
    titles: tuple[str, ...]
    warnings: tuple[str, ...]
    explicit_breaks: bool


def prepare_source(
    source: bytes,
    *,
    archive: bool,
    archive_limits: ArchiveLimits,
    image_limits: ImageLimits,
    raster_policy: Literal["resize", "reject"] | None = None,
) -> ApprovedDocument:
    if archive:
        return prepare_archive(
            source, archive_limits, image_limits, raster_policy=raster_policy
        )
    if len(source) > archive_limits.max_archive_bytes:
        raise validation_error("Document source exceeds configured limits.")
    try:
        text = source.decode("utf-8")
    except UnicodeDecodeError:
        raise validation_error("Markdown input is not valid UTF-8.") from None
    return ApprovedDocument(text, PurePosixPath("document.md"), ())


def plan_presentation(
    document: ApprovedDocument, options: PresentationOptions
) -> PresentationPlan:
    """Normalize only known syntax, preserving code and warning about ignored styling."""
    lines = markdown_lines(document.markdown)
    tokens = _PARSER.parse(document.markdown)
    warnings = list(document.warnings)
    edits: list[tuple[int, int, str]] = []
    dialect = options.dialect
    dialect, edits = _metadata_edits(tokens, dialect, warnings)
    if dialect is PresentationDialect.AUTO:
        dialect = PresentationDialect.MARKDOWN
    for token in tokens:
        if token.type != "html_block" or token.map is None:
            continue
        comment = token.content.strip()
        if dialect is not PresentationDialect.MARP or not (
            comment.startswith("<!--") and comment.endswith("-->")
        ):
            continue  # Existing raw-HTML validation rejects everything else.
        body = comment[4:-3].strip()
        directive = _DIRECTIVE.match(body)
        if directive and directive.group(1) != "notes":
            warnings.append(
                diagnostic(
                    "marp_directive",
                    "Unsupported Marp directive is not applied; the PowerPoint template controls appearance.",
                    (token.map[0] + 1, 1),
                )
            )
            replacement = ""
        else:
            note = body[directive.end() :].strip() if directive else body
            replacement = "::: notes\n" + note + "\n:::\n"
        edits.append((token.map[0], token.map[1], replacement))
    source_lines = list(range(1, len(lines) + 1))
    _apply_edits(lines, source_lines, edits)
    _apply_edits(lines, source_lines, _div_edits(lines, source_lines, warnings))
    normalized = "".join(lines)
    prepared = replace(document, markdown=normalized, source_lines=tuple(source_lines))
    validate_document(prepared)
    outline_tokens = _visible_tokens(normalized)
    explicit = any(t.type == "hr" and t.level == 0 for t in outline_tokens)
    titles, crowded = _outline(
        outline_tokens, normalized, options.slide_level, explicit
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


def _metadata_edits(
    tokens: list, dialect: PresentationDialect, warnings: list[str]
) -> tuple[PresentationDialect, list[tuple[int, int, str]]]:
    edits: list[tuple[int, int, str]] = []
    for token in tokens:
        if token.type != "front_matter" or token.map is None:
            continue
        opening_line = token.map[0] + 1
        mapping = yaml_mapping(token.content, opening_line)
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
        replacement = (
            "---\n"
            + yaml.safe_dump(accepted, allow_unicode=True, sort_keys=True)
            + "---\n"
            if accepted
            else ""
        )
        edits.append((token.map[0], token.map[1], replacement))
    return dialect, edits


def _apply_edits(
    lines: list[str], source_lines: list[int], edits: list[tuple[int, int, str]]
) -> None:
    for start, end, replacement in sorted(edits, reverse=True):
        new_lines = markdown_lines(replacement)
        original = source_lines[start:end]
        lines[start:end] = new_lines
        source_lines[start:end] = [
            original[min(index, len(original) - 1)] for index in range(len(new_lines))
        ]


def _div_markers(text: str, tokens: list[Token]):
    excluded = {
        index
        for token in tokens
        if token.type in {"fence", "code_block", "front_matter", "html_block"}
        and token.map
        for index in range(*token.map)
    }
    for index, line in enumerate(markdown_lines(text)):
        if index not in excluded and (marker := _FENCE.fullmatch(line.rstrip("\r\n"))):
            yield index, len(marker[1]) + 1, _TRAILING_FENCE.sub("", marker[3])


def _is_page_break(attributes: str) -> bool:
    if attributes in {"page-break", ".page-break"}:
        return True
    if attributes.startswith("{") and attributes.endswith("}"):
        try:
            return ".page-break" in shlex.split(attributes[1:-1])
        except ValueError:
            return False
    return False


def _div_edits(
    lines: list[str], source_lines: list[int], warnings: list[str]
) -> list[tuple[int, int, str]]:
    text = "".join(lines)
    edits: list[tuple[int, int, str]] = []
    stack: list[bool] = []
    for index, column, attributes in _div_markers(text, _PARSER.parse(text)):
        if not attributes:
            if stack and stack.pop():
                edits.append((index, index + 1, "\n"))
            continue
        page_break = _is_page_break(attributes)
        unwrap = page_break or not _ALLOWED_DIV.fullmatch(attributes)
        stack.append(unwrap)
        if page_break:
            edits.append((index, index + 1, "\n---\n\n"))
        elif unwrap:
            edits.append((index, index + 1, "\n"))
            warnings.append(
                diagnostic(
                    "presentation_div",
                    "Unsupported fenced div was unwrapped. Its content was kept.",
                    (source_lines[index], column),
                )
            )
    return edits


def _outline(
    tokens: list, text: str, slide_level: int, explicit: bool
) -> tuple[tuple[str, ...], bool]:
    boundaries: list[tuple[int, str]] = [(0, "Untitled slide")]
    for index, token in enumerate(tokens):
        if token.map is None or token.level != 0:
            continue
        if explicit and token.type == "hr":
            boundaries.append((token.map[1], "Untitled slide"))
        elif token.type == "heading_open":
            title = tokens[index + 1].content[:200]
            if not explicit and int(token.tag[1:]) <= slide_level:
                if boundaries[-1][0] == 0 and boundaries[-1][1] == "Untitled slide":
                    boundaries[-1] = (token.map[0], title)
                else:
                    boundaries.append((token.map[0], title))
            elif boundaries[-1][1] == "Untitled slide":
                boundaries[-1] = (boundaries[-1][0], title)
    lines = markdown_lines(text)
    crowded = any(
        len(" ".join(lines[start:end]).split()) > _CROWDED_SLIDE_WORDS
        for (start, _), (end, _) in zip(
            boundaries, [*boundaries[1:], (len(lines), "")], strict=True
        )
    )
    titles = tuple(title for _, title in boundaries)
    metadata = next((t for t in tokens if t.type == "front_matter"), None)
    if metadata is not None:
        title = (yaml.safe_load(metadata.content) or {}).get("title")
        if title:
            titles = (str(title), *titles)
    return titles, crowded


def _visible_tokens(text: str) -> list[Token]:
    """Do not mistake headings, rules or div syntax inside notes/code for slides."""
    tokens = _PARSER.parse(text)
    markers = {index: attributes for index, _, attributes in _div_markers(text, tokens)}
    notes: set[int] = set()
    stack: list[bool] = []
    active_notes = 0
    for index, _ in enumerate(markdown_lines(text)):
        attributes = markers.get(index)
        if attributes == "":
            if stack and stack.pop():
                active_notes -= 1
        elif attributes is not None:
            is_notes = attributes in {"notes", "{.notes}"}
            stack.append(is_notes)
            active_notes += is_notes
        if active_notes:
            notes.add(index)
    return [token for token in tokens if token.map is None or token.map[0] not in notes]
