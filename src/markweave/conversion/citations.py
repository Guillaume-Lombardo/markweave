"""Select local citation inputs and bind citation clusters in the CommonMark AST."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from markdown_it.rules_inline import StateInline
from yaml.nodes import ScalarNode

from markweave.conversion.bibliography import (
    MAX_BIBLIOGRAPHY_BYTES,
    invalid_bibliography,
)
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorDetail,
    validation_error,
)
from markweave.conversion.html_policy import (
    _line_offsets,
    _source_environment,
    _source_parser,
    _SourceMarkup,
)
from markweave.conversion.image_references import MARKDOWN, yaml_mapping
from markweave.conversion.link_policy import link_action
from markweave.templates.errors import (
    TemplateIntegrityError,
    TemplateStorageError,
    TemplateUnavailableError,
    TemplateValidationError,
)

if TYPE_CHECKING:
    from markweave.conversion.archive import ApprovedDocument

_STYLE_FILES = {
    "ieee@1": "ieee-1.csl",
    "harvard-cite-them-right@1": "harvard-cite-them-right-1.csl",
}
_DEFAULT_STYLE = "harvard-cite-them-right@1"
_SELECTORS = frozenset({"bibliography", "csl"})
_STRING_TAG = "tag:yaml.org,2002:str"
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_MAX_SELECTOR = 512
_MAX_CLUSTER_LENGTH = 1024
_MAX_CITATIONS = 4096
_MAX_CLUSTER_ITEMS = 32
_CLUSTER_PROGRESS_INTERVAL = 64
_CLUSTER_START = re.compile(r"\[")
_SOURCE_KEY = r"\w(?:[\w.:/+?#$%&~_-]*\w)?"
_ITEM = re.compile(
    rf"(?P<prefix>[^@]*?)(?P<suppress>-?)@(?P<key>{_SOURCE_KEY})(?P<suffix>[^@]*)"
)
_UNSAFE_CLUSTER = re.compile(r"[\[\]\\`<>\r\n]")
_RESERVED_PREFIXES = ("fig:", "tbl:", "eq:")
_STYLE_ID = re.compile(r"[0-9a-f-]{36}/[0-9a-f-]{36}")

StyleResolver = Callable[[UUID, UUID], bytes]


@dataclass(frozen=True)
class CitationInputs:
    """The selected byte snapshots, independent of user-supplied paths."""

    bibliography: bytes
    bibtex: bool
    style: bytes
    default_style: bool = False


def _selector_error(node: ScalarNode, message: str) -> ConversionError:
    mark = node.start_mark
    location = (mark.line + 2, mark.column + 1) if mark is not None else (1, 1)
    return validation_error(message, category="citations", location=location)


def _selected_metadata(markdown: str) -> dict[str, ScalarNode]:
    if not markdown.startswith("---"):
        return {}
    front = next(
        (token for token in MARKDOWN.parse(markdown) if token.type == "front_matter"),
        None,
    )
    if front is None:
        return {}
    root = yaml_mapping(front.content, 1)
    if root is None:
        return {}
    selectors: dict[str, ScalarNode] = {}
    for key, value in root.value:
        if not isinstance(key, ScalarNode) or key.value not in _SELECTORS:
            continue
        if (
            key.value in selectors
            or not isinstance(value, ScalarNode)
            or value.tag != _STRING_TAG
            or not 1 <= len(value.value) <= _MAX_SELECTOR
            or _CONTROL.search(value.value)
        ):
            raise _selector_error(
                key,
                "Specify each citation setting once as a text value.",
            )
        selectors[key.value] = value
    if "csl" in selectors and "bibliography" not in selectors:
        raise _selector_error(
            selectors["csl"], "Specify a bibliography in front matter when using csl."
        )
    return selectors


def selected_catalogue_style(markdown: str) -> tuple[UUID, UUID] | None:
    """Return only explicit catalogue references for atomic job admission."""
    try:
        style = _selected_metadata(markdown).get("csl")
        if style is not None and _STYLE_ID.fullmatch(style.value):
            template_id, version_id = style.value.split("/")
            return UUID(template_id), UUID(version_id)
    except ConversionError as error:
        if error.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY:
            raise
    except ValueError:
        pass
    # Other invalid inputs retain their worker-side validation diagnostics.
    return None


def _bibliography_path(bibliography: ScalarNode) -> PurePosixPath:
    relative = PurePosixPath(bibliography.value)
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or any(char in bibliography.value for char in "\\:%?#")
        or relative.suffix.casefold() not in {".bib", ".json"}
    ):
        raise _selector_error(
            bibliography,
            "Select a .bib or CSL-JSON file inside the archive.",
        )
    return relative


def bibliography_path(markdown: str) -> PurePosixPath | None:
    """Return the validated archive-relative bibliography named in Markdown."""
    bibliography = _selected_metadata(markdown).get("bibliography")
    return _bibliography_path(bibliography) if bibliography is not None else None


def select_citation_inputs(
    document: ApprovedDocument,
    resolve_style: StyleResolver | None,
) -> CitationInputs | None:
    if not document.citations_allowed:
        return None
    selectors = _selected_metadata(document.markdown)
    if not selectors:
        return None
    bibliography = selectors["bibliography"]
    path = document.entrypoint.parent / _bibliography_path(bibliography)
    if path in document.skipped_archive_paths:
        raise invalid_bibliography()
    content = next(
        (data for member, data in document.bibliographies if member == path), None
    )
    if content is None:
        raise _selector_error(
            bibliography,
            "The bibliography file is unavailable. Include the .bib or CSL-JSON file "
            "in the archive at the path specified by bibliography, relative to the Markdown file.",
        )
    if len(content) > MAX_BIBLIOGRAPHY_BYTES:
        raise invalid_bibliography()

    style = selectors.get("csl")
    selector = style.value if style is not None else _DEFAULT_STYLE
    try:
        if selector in _STYLE_FILES:
            style_content = (
                files("markweave.conversion")
                .joinpath("csl", _STYLE_FILES[selector])
                .read_bytes()
            )
        elif resolve_style is not None and _STYLE_ID.fullmatch(selector):
            template_id, version_id = selector.split("/")
            selected_id = UUID(version_id)
            if selected_id != document.citation_style_version_id:
                raise TemplateUnavailableError
            style_content = resolve_style(UUID(template_id), selected_id)
        else:
            raise TemplateUnavailableError
    except (
        OSError,
        ValueError,
        TemplateUnavailableError,
        TemplateIntegrityError,
        TemplateStorageError,
        TemplateValidationError,
    ):
        raise _selector_error(
            style or bibliography,
            "Select an available version from the CSL style catalogue.",
        ) from None
    return CitationInputs(
        content, path.suffix.casefold() == ".bib", style_content, style is None
    )


@dataclass(frozen=True)
class _Citation:
    key: str
    prefix: str
    suffix: str
    suppress_author: bool

    def ast(self) -> dict[str, Any]:
        return {
            "citationId": self.key,
            "citationPrefix": _inlines(self.prefix),
            "citationSuffix": _inlines(self.suffix),
            "citationMode": {
                "t": "SuppressAuthor" if self.suppress_author else "NormalCitation"
            },
            "citationNoteNum": 0,
            "citationHash": 0,
        }


def _inlines(text: str) -> list[dict[str, Any]]:
    return [
        {"t": "Space"} if word.isspace() else {"t": "Str", "c": word}
        for word in re.findall(r"\s+|\S+", text)
    ]


@dataclass(frozen=True)
class CitationCluster:
    source: str
    citations: tuple[_Citation, ...]

    def ast(self) -> dict[str, Any]:
        return {
            "t": "Cite",
            "c": [[cite.ast() for cite in self.citations], _inlines(self.source)],
        }


def _parse_cluster(text: str) -> CitationCluster | None:
    if _UNSAFE_CLUSTER.search(text):
        return None
    items = text.split(";")
    if len(items) > _MAX_CLUSTER_ITEMS:
        return None
    citations = []
    for item in items:
        if item.count("@") != 1:
            return None
        match = _ITEM.fullmatch(item.strip())
        if match is None:
            return None
        key, prefix = match["key"], match["prefix"]
        if key.startswith(_RESERVED_PREFIXES) or (prefix and prefix[-1].isalnum()):
            return None
        citations.append(
            _Citation(key, prefix, match["suffix"], bool(match["suppress"]))
        )
    return CitationCluster(f"[{text}]", tuple(citations))


def _track_cluster(state: StateInline, silent: bool) -> bool:
    start = state.pos
    if (
        silent
        or state.src[start] != "["
        or state.linkLevel
        or start < state.env["math_end"].get(state.env["inline_scope"], 0)
    ):
        return False
    check_progress = state.env["citation_progress"]
    if check_progress is not None:
        candidate_count = state.env["citation_candidates"] + 1
        state.env["citation_candidates"] = candidate_count
        if candidate_count % _CLUSTER_PROGRESS_INTERVAL == 0:
            check_progress()
    end = state.src.find("]", start + 1, min(state.posMax, start + _MAX_CLUSTER_LENGTH))
    if end == -1 or state.src.startswith("{", end + 1):
        return False
    cluster = _parse_cluster(state.src[start + 1 : end])
    if cluster is None:
        return False
    positions = state.env["inline_positions"]
    base = state.env["inline_offset"]
    first, last = positions[base + start], positions[base + end]
    if first is None or last is None or last - first != end - start:
        return False
    edits = state.env["citation_edits"]
    count = state.env["citation_count"] + len(cluster.citations)
    if count > _MAX_CITATIONS:
        raise validation_error(
            "Document exceeds the citation limit.", category="citations"
        )
    state.env["citation_count"] = count
    key = f"{state.env['citation_marker']}-{len(edits)}"
    edits.append((first, last + 1, key, cluster))
    state.pos = end + 1
    return True


_CITATION_SOURCE = _source_parser(metadata=False)
_CITATION_SOURCE.inline.ruler.before("bare_bracket", "citation_cluster", _track_cluster)


def mark_citation_clusters(
    markdown: str, check_progress: Callable[[], None] | None = None
) -> tuple[str, dict[str, CitationCluster]]:
    """Mark plain bracketed clusters while respecting code, links, and escapes."""
    if check_progress is not None:
        check_progress()
    markdown = markdown.replace("\r\n", "\n").replace("\r", "\n")
    environment = _source_environment(
        _SourceMarkup(_line_offsets(markdown), False), "reject", _CLUSTER_START
    )
    edits: list[tuple[int, int, str, CitationCluster]] = []
    environment.update(
        citation_edits=edits,
        citation_marker=f"mw-cite-{uuid4().hex}",
        citation_count=0,
        citation_progress=check_progress,
        citation_candidates=0,
    )
    _CITATION_SOURCE.parse(markdown, environment)
    if check_progress is not None:
        check_progress()
    clusters = {}
    pieces = []
    cursor = 0
    for start, end, key, cluster in sorted(edits):
        pieces.extend((markdown[cursor:start], f"[ ]{{#{key}}}"))
        clusters[key] = cluster
        cursor = end
    return "".join((*pieces, markdown[cursor:])), clusters


def _is_bibliography_placeholder(identifier: str) -> bool:
    return identifier == "refs" or identifier.endswith("__refs")


def bind_citation_clusters(
    value: Any,
    clusters: dict[str, CitationCluster],
    cited: set[str],
    bibliography_placeholders: dict[str, int],
) -> Any:
    """Bind marked clusters and record the original contents of bibliography placeholders."""
    if isinstance(value, list):
        for index, child in enumerate(value):
            value[index] = bind_citation_clusters(
                child, clusters, cited, bibliography_placeholders
            )
    elif isinstance(value, dict):
        if value.get("t") == "Span":
            attributes, _inlines = value["c"]
            cluster = clusters.get(attributes[0])
            if cluster is not None:
                cited.update(cite.key for cite in cluster.citations)
                return cluster.ast()
        elif value.get("t") == "Div":
            attributes, contents = value["c"]
            if _is_bibliography_placeholder(attributes[0]):
                marker = f"mw-refs-{uuid4().hex}-{len(bibliography_placeholders)}"
                attributes[1].append(marker)
                bibliography_placeholders[marker] = len(contents)
        for key, child in value.items():
            value[key] = bind_citation_clusters(
                child, clusters, cited, bibliography_placeholders
            )
    return value


def sanitize_citeproc_links(
    value: Any, bibliography_placeholders: dict[str, int]
) -> bool:
    """Unlink unsafe destinations in rendered citations and new bibliography blocks."""
    removed_links = False

    def visit(node: Any, generated: bool = False) -> None:
        nonlocal removed_links
        if isinstance(node, list):
            for child in node:
                visit(child, generated)
        elif isinstance(node, dict):
            kind = node.get("t")
            contents = node.get("c")
            if kind == "Cite":
                visit(contents[0], generated)
                visit(contents[1], True)
            elif kind == "Div" and _is_bibliography_placeholder(contents[0][0]):
                attributes, blocks = contents
                original_count = 0
                for label in attributes[1][:]:
                    if label in bibliography_placeholders:
                        original_count = bibliography_placeholders[label]
                        attributes[1].remove(label)
                is_bibliography = (
                    "references" in attributes[1] and "csl-bib-body" in attributes[1]
                )
                for index, block in enumerate(blocks):
                    visit(
                        block,
                        generated or (is_bibliography and index >= original_count),
                    )
            else:
                for child in node.values():
                    visit(child, generated)
                if (
                    generated
                    and kind == "Link"
                    and link_action(contents[2][0]) != "keep"
                ):
                    node.update(t="Span", c=[["", [], []], contents[1]])
                    removed_links = True

    visit(value)
    return removed_links
