"""Bounded local Mermaid rendering before document-engine conversion."""

from __future__ import annotations

import io
import json
import math
import os
import re
import signal
import stat
import subprocess
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path, PurePosixPath
from typing import Literal, Protocol

from markdown_it import MarkdownIt
from markdown_it.token import Token
from PIL import Image, UnidentifiedImageError
from yaml.nodes import ScalarNode

from markweave.conversion.archive import ApprovedDocument, ApprovedResource
from markweave.conversion.engine_launcher import (
    ENGINE_UNAVAILABLE_EXIT_STATUS,
    isolated_engine_command,
)
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorCode,
    diagnostic,
    validation_error,
)
from markweave.conversion.image_references import (
    markdown_lines,
    pandoc_front_matter_plugin,
    yaml_mapping,
)
from markweave.conversion.images import (
    ImageLimits,
    NormalizedImage,
    normalize_conversion_image,
)
from markweave.conversion.markdown_blockquote import (
    blockquote_error_locations,
    bounded_blockquote_plugin,
)
from markweave.conversion.markdown_footnote_ref import linear_footnote_plugin
from markweave.conversion.markdown_html import linear_html_plugin
from markweave.conversion.validation import ApprovedMarkdown, validate_document
from markweave.jobs.policy import DiagramResourceBudget

_GENERATED_DIRECTORY = ".md-converter-mermaid"
_SOURCE_MAP_SIZE = 2
_MARKDOWN = (
    MarkdownIt("commonmark")
    .use(bounded_blockquote_plugin)
    .use(linear_html_plugin)
    .use(pandoc_front_matter_plugin)
    .use(linear_footnote_plugin)
)
_CONFIGURATION_DIRECTIVE = re.compile(r"%%\s*\{")
_DIRECTIVE_END = re.compile(r"\}[ \t]*%%")
_MERMAID_WHITESPACE = "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_SECURE_KEYS = (
    "secure",
    "securityLevel",
    "startOnLoad",
    "maxTextSize",
    "suppressErrorRendering",
    "maxEdges",
    "theme",
    "fontFamily",
    "altFontFamily",
    "themeCSS",
    "themeVariables",
    "htmlLabels",
    "dompurifyConfig",
    "look",
    "layout",
    "elk",
)


class DocumentConverter(Protocol):
    """Downstream document converter contract."""

    def convert(
        self,
        markdown: ApprovedMarkdown,
        reference_docx: bytes | None,
        *,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        warnings: list[str] | None = None,
    ) -> bytes: ...


class MermaidRenderer(Protocol):
    """Render one bounded Mermaid source to an untrusted raster payload."""

    def render(
        self,
        source: str,
        max_output_bytes: int,
        *,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
    ) -> bytes: ...


@dataclass(frozen=True)
class MermaidLimits:
    """Configured limits on diagram input and rendered output."""

    max_diagrams: int
    max_source_bytes: int
    max_total_source_bytes: int
    max_output_bytes: int
    max_total_output_bytes: int
    max_document_width_pixels: int
    max_document_height_pixels: int

    def __post_init__(self) -> None:
        values = (
            self.max_diagrams,
            self.max_source_bytes,
            self.max_total_source_bytes,
            self.max_output_bytes,
            self.max_total_output_bytes,
            self.max_document_width_pixels,
            self.max_document_height_pixels,
        )
        if any(type(value) is not int or value <= 0 for value in values):
            raise ValueError("Mermaid limits must be positive integers")


@dataclass(frozen=True)
class MermaidConfig:
    """Fixed Mermaid CLI and Chromium subprocess configuration."""

    executable: str
    chromium_executable: str
    timeout_seconds: float
    termination_grace_seconds: float
    viewport_width_pixels: int
    viewport_height_pixels: int
    workspace_root: Path | None = None
    cancellation_poll_seconds: float = 0.1

    def __post_init__(self) -> None:
        for executable in (self.executable, self.chromium_executable):
            if not executable or "\0" in executable:
                raise ValueError(
                    "Mermaid executables must be non-empty paths or commands"
                )
        for value in (
            self.timeout_seconds,
            self.termination_grace_seconds,
            self.cancellation_poll_seconds,
        ):
            if (
                type(value) not in {int, float}
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError("Mermaid deadlines must be finite and positive")
        for value in (self.viewport_width_pixels, self.viewport_height_pixels):
            if type(value) is not int or value <= 0:
                raise ValueError(
                    "Mermaid viewport dimensions must be positive integers"
                )
        if self.workspace_root is not None and not self.workspace_root.is_dir():
            raise ValueError("Mermaid workspace root must be an existing directory")


@dataclass(frozen=True)
class _Block:
    start_line: int
    end_line: int
    prefix: str
    source: str


def _walk(tokens: list[Token]) -> Iterator[Token]:
    pending = list(reversed(tokens))
    while pending:
        token = pending.pop()
        yield token
        if token.children:
            pending.extend(reversed(token.children))


def _mermaid_blocks(markdown: str) -> tuple[_Block, ...]:
    try:
        tokens = _MARKDOWN.parse(markdown)
    except RecursionError, ValueError:
        raise validation_error("Markdown contains invalid Mermaid blocks.") from None
    lines = markdown_lines(markdown)
    blocks: list[_Block] = []
    for token in _walk(tokens):
        if token.type != "fence" or token.info.strip().casefold() != "mermaid":
            continue
        if token.map is None or len(token.map) != _SOURCE_MAP_SIZE:
            raise validation_error("Markdown contains invalid Mermaid blocks.")
        start, end = token.map
        if start < 0 or end <= start or end > len(lines):
            raise validation_error("Markdown contains invalid Mermaid blocks.")
        opening = lines[start]
        marker = opening.find(token.markup)
        if marker < 0:
            raise validation_error("Markdown contains invalid Mermaid blocks.")
        blocks.append(_Block(start, end, opening[:marker], token.content))
    blocks.sort(key=lambda block: block.start_line)
    if any(left.end_line > right.start_line for left, right in pairwise(blocks)):
        raise validation_error("Markdown contains invalid Mermaid blocks.")
    return tuple(blocks)


def contains_mermaid(markdown: str) -> bool:
    """Return whether Markdown contains at least one supported Mermaid fence."""

    return any(
        _sanitize_diagram(
            block.source, index, (block.start_line + 1, len(block.prefix) + 1), []
        )
        for index, block in enumerate(_mermaid_blocks(markdown), start=1)
    )


def _resource_key(path: PurePosixPath) -> str:
    return unicodedata.normalize("NFC", path.as_posix()).casefold()


def _package_paths_are_distinct(paths: tuple[PurePosixPath, ...]) -> bool:
    keys = {_resource_key(path) for path in paths}
    if len(keys) != len(paths):
        return False
    for path in paths:
        parent = path.parent
        while parent.parts not in {(), (".",)}:
            if _resource_key(parent) in keys:
                return False
            parent = parent.parent
    return True


def _display_attribute(width: int, height: int, limits: MermaidLimits) -> str:
    if (
        width <= limits.max_document_width_pixels
        and height <= limits.max_document_height_pixels
    ):
        return f"width={width}px"
    if (
        limits.max_document_width_pixels * height
        <= limits.max_document_height_pixels * width
    ):
        return f"width={limits.max_document_width_pixels}px"
    return f"height={limits.max_document_height_pixels}px"


def _png_dimensions(source: bytes) -> tuple[int, int]:
    try:
        with Image.open(io.BytesIO(source)) as image:
            if image.format != "PNG":
                raise ValueError
            return image.size
    except UnidentifiedImageError, OSError, SyntaxError, TypeError, ValueError:
        raise ConversionError(
            ConversionErrorCode.INVALID_MERMAID_OUTPUT,
            "Mermaid produced an invalid diagram.",
        ) from None


def _normalized_diagram(
    output: bytes,
    limits: MermaidLimits,
    image_limits: ImageLimits,
    policy: Literal["resize", "reject"],
) -> NormalizedImage:
    if type(output) is not bytes or not output or len(output) > limits.max_output_bytes:
        raise ConversionError(
            ConversionErrorCode.INVALID_MERMAID_OUTPUT,
            "Mermaid produced an invalid diagram.",
        )
    output_limits = replace(image_limits, max_source_bytes=limits.max_output_bytes)
    try:
        normalized = normalize_conversion_image(
            PurePosixPath("diagram.png"), output, output_limits, policy
        )
    except ConversionError:
        raise ConversionError(
            ConversionErrorCode.INVALID_MERMAID_OUTPUT,
            "Mermaid produced an invalid diagram. Check its dimensions and the configured image limits.",
        ) from None
    if len(normalized.content) > limits.max_output_bytes:
        raise ConversionError(
            ConversionErrorCode.INVALID_MERMAID_OUTPUT,
            "Mermaid produced an invalid diagram.",
        )
    return normalized


def _strip_directives(
    source: str, index: int, location: tuple[int, int], warnings: list[str]
) -> str:
    pieces: list[str] = []
    offset = 0
    while match := _CONFIGURATION_DIRECTIVE.search(source, offset):
        end = _DIRECTIVE_END.search(source, match.end())
        if end is None:
            raise validation_error(
                f"Mermaid diagram {index} contains an unclosed directive. Close it with }}%%.",
                category="mermaid_syntax",
                location=location,
            )
        pieces.extend(
            (
                source[offset : match.start()],
                " " + "\n" * source.count("\n", match.start(), end.start()),
            )
        )
        offset = end.end()
    if pieces:
        warnings.append(
            diagnostic(
                "mermaid_directive",
                f"Removed configuration directives from Mermaid diagram {index}.",
                location,
            )
        )
    return "".join(pieces) + source[offset:]


def _first_content_line(lines: list[str]) -> int:
    return next(
        (index for index, line in enumerate(lines) if line.strip(_MERMAID_WHITESPACE)),
        len(lines),
    )


def _front_matter_end(
    lines: list[str], first: int, index: int, location: tuple[int, int]
) -> tuple[int | None, str]:
    opening = lines[first]
    indent = opening[: opening.index("---")]
    delimiter = indent + "---"
    # An initial BOM can prefix just the source, or both delimiters. Prefer
    # the original pair when present, as Mermaid does for an indented pair.
    bare_delimiter = delimiter.removeprefix("\ufeff") if first == 0 else delimiter
    fallback = None
    for position in range(first + 1, len(lines)):
        candidate = lines[position].rstrip(_MERMAID_WHITESPACE)
        if candidate == delimiter:
            return position, indent
        if fallback is None and candidate == bare_delimiter:
            fallback = position
    if fallback is not None:
        return fallback, indent.removeprefix("\ufeff")
    if opening.removesuffix("\n").removeprefix("\ufeff") == "---":
        raise validation_error(
            f"Mermaid diagram {index} has unclosed YAML front matter. Close it with --- at the opening delimiter's indentation.",
            category="mermaid_syntax",
            location=(location[0] + first + 1, 1),
        )
    # Mermaid trims the source before rendering. Omit an isolated noncanonical
    # delimiter so that trimming cannot turn it into a front matter opener.
    lines[first] = "\n"
    return None, indent


def _sanitize_diagram(  # noqa: PLR0912 - directive and front matter locations
    source: str, index: int, location: tuple[int, int], warnings: list[str]
) -> str:
    lines = markdown_lines(source)
    first = _first_content_line(lines)
    has_front_matter = (
        first < len(lines) and lines[first].strip(_MERMAID_WHITESPACE) == "---"
    )
    if not has_front_matter:
        source = _strip_directives(source, index, location, warnings)
        lines = markdown_lines(source)
        first = _first_content_line(lines)
    title = None
    if first < len(lines) and lines[first].strip(_MERMAID_WHITESPACE) == "---":
        closing, indent = _front_matter_end(lines, first, index, location)
    else:
        closing, indent = None, ""
    if closing is not None:
        body = lines[first + 1 : closing]
        # A delimiter can be indented independently of its YAML body. Only
        # remove a common prefix, preserving indentation inside block scalars.
        if any(
            line.strip(_MERMAID_WHITESPACE) and not line.startswith(indent)
            for line in body
        ):
            indent = ""
        yaml_opening = location[0] + first + 1
        try:
            mapping = yaml_mapping(
                "".join(line.removeprefix(indent) for line in body), yaml_opening
            )
        except ConversionError as error:
            yaml_location = error.location
            if yaml_location is not None:
                line, column = yaml_location
                row = line - yaml_opening - 1
                if (
                    column is not None
                    and 0 <= row < len(body)
                    and body[row].startswith(indent)
                ):
                    yaml_location = (line, column + len(indent))
            raise validation_error(
                f"Mermaid diagram {index} has invalid YAML front matter. Use key: value pairs and check indentation and quotes.",
                category="mermaid_syntax",
                location=yaml_location,
            ) from None
        lines = lines[closing + 1 :]
        ignored = False
        for key, value in mapping.value if mapping is not None else ():
            if (
                isinstance(key, ScalarNode)
                and key.value == "title"
                and isinstance(value, ScalarNode)
            ):
                title = value.value
            else:
                ignored = True
        if ignored:
            warnings.append(
                diagnostic(
                    "mermaid_metadata",
                    f"Removed unsupported front matter from Mermaid diagram {index}.",
                    location,
                )
            )
    source = "".join(lines)
    if has_front_matter:
        source = _strip_directives(source, index, location, warnings)
    source = source.lstrip(_MERMAID_WHITESPACE)
    if (
        source.startswith("---")
        and source.split("\n", 1)[0].strip(_MERMAID_WHITESPACE) == "---"
    ):
        raise validation_error(
            f"Mermaid diagram {index} contains multiple front matter blocks. Keep a single YAML block.",
            category="mermaid_syntax",
            location=location,
        )
    if not any(
        line.strip() and not line.lstrip().startswith("%%")
        for line in source.splitlines()
    ):
        warnings.append(
            diagnostic(
                "mermaid_empty", f"Skipped empty Mermaid diagram {index}.", location
            )
        )
        return ""
    if title is None:
        return source
    escaped_title = json.dumps(title).replace("%", r"\u0025")
    return f"---\ntitle: {escaped_title}\n---\n{source}"


def render_mermaid(  # noqa: PLR0913 - explicit rendering policy and cancellation
    markdown: ApprovedMarkdown,
    renderer: MermaidRenderer,
    limits: MermaidLimits,
    fallback_image_limits: ImageLimits | None = None,
    *,
    deadline_monotonic: float | None = None,
    cancellation_requested: Callable[[], bool] | None = None,
    warnings: list[str] | None = None,
    raster_policy: Literal["resize", "reject"] = "resize",
) -> ApprovedMarkdown:
    """Replace supported Mermaid fences with bounded approved PNG resources."""

    with blockquote_error_locations(markdown.source_lines):
        blocks = _mermaid_blocks(markdown.text)
    if not blocks:
        return markdown
    image_limits = markdown.image_limits or fallback_image_limits
    warnings = warnings if warnings is not None else []
    if len(blocks) > limits.max_diagrams:
        raise validation_error("Document exceeds configured Mermaid limits.")
    encoded_sizes = [len(block.source.encode("utf-8")) for block in blocks]
    if any(size > limits.max_source_bytes for size in encoded_sizes):
        raise validation_error("Document exceeds configured Mermaid limits.")
    if sum(encoded_sizes) > limits.max_total_source_bytes:
        raise validation_error("Document exceeds configured Mermaid limits.")

    generated_paths = tuple(
        markdown.entrypoint.parent / _GENERATED_DIRECTORY / f"{index:04d}.png"
        for index in range(1, len(blocks) + 1)
    )
    package_paths = (
        markdown.entrypoint,
        *(resource.path for resource in markdown.resources),
        *generated_paths,
    )
    if not _package_paths_are_distinct(package_paths):
        raise validation_error("Document package is invalid.")

    lines = markdown_lines(markdown.text)
    generated: list[ApprovedResource] = []
    replacements: list[tuple[_Block, str]] = []
    total_raw_output = 0
    total_normalized_output = 0
    for index, (block, path) in enumerate(
        zip(blocks, generated_paths, strict=True), start=1
    ):
        line = (
            markdown.source_lines[block.start_line]
            if markdown.source_lines
            else block.start_line + 1
        )
        location = (line, len(block.prefix) + 1)
        source = _sanitize_diagram(block.source, index, location, warnings)
        if not source:
            replacements.append((block, "\n"))
            continue
        if image_limits is None:
            raise ConversionError(
                ConversionErrorCode.MERMAID_UNAVAILABLE,
                "Mermaid rendering is unavailable.",
            )
        try:
            output = (
                renderer.render(source, limits.max_output_bytes)
                if deadline_monotonic is None and cancellation_requested is None
                else renderer.render(
                    source,
                    limits.max_output_bytes,
                    deadline_monotonic=deadline_monotonic,
                    cancellation_requested=cancellation_requested,
                )
            )
            normalized = _normalized_diagram(
                output, limits, image_limits, raster_policy
            )
            width, height = _png_dimensions(normalized.content)
        except ConversionError as error:
            raise ConversionError(
                error.code,
                diagnostic(
                    error.code.value,
                    f"Mermaid diagram {index} could not be rendered. {error}",
                    location,
                ),
            ) from None
        total_raw_output += len(output)
        total_normalized_output += len(normalized.content)
        if (
            total_raw_output > limits.max_total_output_bytes
            or total_normalized_output > limits.max_total_output_bytes
        ):
            raise validation_error("Document exceeds configured Mermaid limits.")
        if normalized.warning:
            warnings.append(
                diagnostic(
                    "mermaid_resize",
                    f"Resized Mermaid diagram {index} to {width} x {height} pixels to fit configured limits.",
                    location,
                )
            )
        display_attribute = _display_attribute(width, height, limits)
        relative_path = path.relative_to(markdown.entrypoint.parent).as_posix()
        replacement = (
            f"{block.prefix}![Mermaid diagram {index}]({relative_path})"
            f"{{{display_attribute}}}\n"
        )
        generated.append(ApprovedResource(path, normalized.content))
        replacements.append((block, replacement))

    for block, replacement in reversed(replacements):
        lines[block.start_line : block.end_line] = [replacement]
    document = ApprovedDocument(
        "".join(lines),
        markdown.entrypoint,
        (*markdown.resources, *generated),
        image_limits,
    )
    return replace(
        validate_document(document, html_policy="reject", allow_empty=True),
        document_options=markdown.document_options,
        citations=markdown.citations,
    )


class MermaidPreprocessingConverter:
    """Render Mermaid diagrams before delegating to the DOCX engine."""

    def __init__(  # noqa: PLR0913 - explicit rendering policies
        self,
        converter: DocumentConverter,
        renderer: MermaidRenderer,
        limits: MermaidLimits,
        fallback_image_limits: ImageLimits | None = None,
        diagram_budget: DiagramResourceBudget | None = None,
        *,
        raster_policy: Literal["resize", "reject"] = "resize",
    ) -> None:
        self._converter = converter
        self._renderer = renderer
        self._limits = (
            diagram_budget.constrain(limits) if diagram_budget is not None else limits
        )
        self._fallback_image_limits = fallback_image_limits
        self._raster_policy = raster_policy

    def convert(
        self,
        markdown: ApprovedMarkdown,
        reference_docx: bytes | None,
        *,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        warnings: list[str] | None = None,
    ) -> bytes:
        rendered = render_mermaid(
            markdown,
            self._renderer,
            self._limits,
            self._fallback_image_limits,
            deadline_monotonic=deadline_monotonic,
            cancellation_requested=cancellation_requested,
            warnings=warnings,
            raster_policy=self._raster_policy,
        )
        if (
            deadline_monotonic is None
            and cancellation_requested is None
            and warnings is None
        ):
            return self._converter.convert(rendered, reference_docx)
        return self._converter.convert(
            rendered,
            reference_docx,
            deadline_monotonic=deadline_monotonic,
            cancellation_requested=cancellation_requested,
            warnings=warnings,
        )


class MermaidCliRenderer:
    """Run the pinned local Mermaid CLI and sandboxed Chromium."""

    def __init__(
        self,
        config: MermaidConfig,
        host_environment: Mapping[str, str],
    ) -> None:
        self._config = config
        self._host_environment = dict(host_environment)

    def _environment(self, workspace: Path) -> dict[str, str]:
        environment = {
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TZ": "UTC",
            "HOME": str(workspace / "home"),
            "TMPDIR": str(workspace / "tmp"),
            "XDG_CACHE_HOME": str(workspace / "cache"),
            "XDG_CONFIG_HOME": str(workspace / "config"),
            "XDG_DATA_HOME": str(workspace / "data"),
            "XDG_RUNTIME_DIR": str(workspace / "runtime"),
            "PUPPETEER_SKIP_DOWNLOAD": "true",
            "PUPPETEER_EXECUTABLE_PATH": self._config.chromium_executable,
        }
        if "PATH" in self._host_environment:
            environment["PATH"] = self._host_environment["PATH"]
        return environment

    def render(
        self,
        source: str,
        max_output_bytes: int,
        *,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
    ) -> bytes:
        if type(max_output_bytes) is not int or max_output_bytes <= 0:
            raise ValueError("Mermaid output limit must be a positive integer")
        try:
            temporary = tempfile.TemporaryDirectory(
                prefix="md-converter-mermaid-", dir=self._config.workspace_root
            )
        except OSError:
            raise self._workspace_failure() from None
        try:
            result = self._render_in_workspace(
                Path(temporary.name),
                source,
                max_output_bytes,
                deadline_monotonic=deadline_monotonic,
                cancellation_requested=cancellation_requested,
            )
        except Exception:
            try:
                temporary.cleanup()
            except OSError:
                raise self._workspace_failure() from None
            raise
        try:
            temporary.cleanup()
        except OSError:
            raise self._workspace_failure() from None
        return result

    def _render_in_workspace(
        self,
        workspace: Path,
        source: str,
        max_output_bytes: int,
        *,
        deadline_monotonic: float | None,
        cancellation_requested: Callable[[], bool] | None,
    ) -> bytes:
        input_path = workspace / "diagram.mmd"
        output_path = workspace / "diagram.png"
        puppeteer_path = workspace / "puppeteer.json"
        config_path = workspace / "mermaid.json"
        try:
            for directory in ("home", "tmp", "cache", "config", "data", "runtime"):
                (workspace / directory).mkdir(mode=0o700)
            input_path.write_text(source, encoding="utf-8")
            puppeteer_path.write_text(
                json.dumps(
                    {
                        "executablePath": self._config.chromium_executable,
                        "headless": "shell",
                        "pipe": True,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
            config_path.write_text(
                json.dumps(
                    {
                        "securityLevel": "strict",
                        "secure": _SECURE_KEYS,
                        "theme": "default",
                        "fontFamily": "Liberation Sans",
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
        except OSError:
            raise self._workspace_failure() from None
        arguments = [
            self._config.executable,
            "--quiet",
            "--puppeteerConfigFile",
            str(puppeteer_path),
            "--configFile",
            str(config_path),
            "--input",
            str(input_path),
            "--output",
            str(output_path),
            "--outputFormat",
            "png",
            "--backgroundColor",
            "transparent",
            "--size",
            str(
                min(
                    self._config.viewport_width_pixels,
                    self._config.viewport_height_pixels,
                )
            ),
            "--scale",
            "1",
        ]
        process = self._start(arguments, workspace)
        self._wait(
            process,
            deadline_monotonic=deadline_monotonic,
            cancellation_requested=cancellation_requested,
        )
        descriptor = -1
        try:
            descriptor = os.open(
                output_path,
                os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
            )
            metadata = os.fstat(descriptor)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_size > max_output_bytes
            ):
                raise OSError
            remaining = max_output_bytes + 1
            chunks: list[bytes] = []
            while remaining:
                chunk = os.read(descriptor, remaining)
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            result = b"".join(chunks)
            if len(result) > max_output_bytes:
                raise OSError
            return result
        except OSError:
            raise ConversionError(
                ConversionErrorCode.INVALID_MERMAID_OUTPUT,
                "Mermaid produced an invalid diagram.",
            ) from None
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def _start(self, arguments: list[str], workspace: Path) -> subprocess.Popen[bytes]:
        try:
            return subprocess.Popen(  # noqa: S603 - fixed arguments and no shell
                isolated_engine_command(arguments),
                cwd=workspace,
                env=self._environment(workspace),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
                start_new_session=True,
                close_fds=True,
            )
        except OSError:
            raise ConversionError(
                ConversionErrorCode.MERMAID_UNAVAILABLE,
                "Mermaid rendering is unavailable.",
            ) from None

    def _wait(
        self,
        process: subprocess.Popen[bytes],
        *,
        deadline_monotonic: float | None,
        cancellation_requested: Callable[[], bool] | None,
    ) -> None:
        timeout = self._config.timeout_seconds
        if deadline_monotonic is not None:
            timeout = min(timeout, max(0.0, deadline_monotonic - time.monotonic()))
        if cancellation_requested is None:
            try:
                return_code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._terminate_group(process)
                raise ConversionError(
                    ConversionErrorCode.MERMAID_TIMEOUT,
                    "Mermaid rendering timed out.",
                ) from None
        else:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    cancelled = cancellation_requested()
                except BaseException:
                    self._terminate_group(process)
                    raise
                if cancelled:
                    self._terminate_group(process)
                    raise ConversionError(
                        ConversionErrorCode.MERMAID_FAILURE,
                        "Mermaid rendering was interrupted.",
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._terminate_group(process)
                    raise ConversionError(
                        ConversionErrorCode.MERMAID_TIMEOUT,
                        "Mermaid rendering timed out.",
                    )
                try:
                    return_code = process.wait(
                        timeout=min(self._config.cancellation_poll_seconds, remaining)
                    )
                    break
                except subprocess.TimeoutExpired:
                    continue
        if return_code == ENGINE_UNAVAILABLE_EXIT_STATUS:
            self._terminate_survivors(process.pid)
            raise ConversionError(
                ConversionErrorCode.MERMAID_UNAVAILABLE,
                "Mermaid rendering is unavailable.",
            )
        if return_code != 0:
            self._terminate_survivors(process.pid)
            raise ConversionError(
                ConversionErrorCode.MERMAID_FAILURE,
                "Mermaid rendering failed.",
            )
        self._terminate_survivors(process.pid)

    @staticmethod
    def _terminate_survivors(process_group: int) -> None:
        try:
            os.killpg(process_group, signal.SIGTERM)
            os.killpg(process_group, 0)
            os.killpg(process_group, signal.SIGKILL)
        except ProcessLookupError:
            return

    def _terminate_group(self, process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=self._config.termination_grace_seconds)
            self._terminate_survivors(process.pid)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=self._config.termination_grace_seconds)
        except subprocess.TimeoutExpired:
            return

    @staticmethod
    def _workspace_failure() -> ConversionError:
        return ConversionError(
            ConversionErrorCode.WORKSPACE_FAILURE,
            "The conversion workspace failed.",
        )
