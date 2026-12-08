"""Isolated Pandoc subprocess adapter for DOCX generation."""

from __future__ import annotations

import io
import json
import math
import os
import re
import selectors
import signal
import stat
import subprocess
import tempfile
import time
import unicodedata
import zipfile
from collections import deque
from collections.abc import Callable, Generator, Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import BinaryIO

import ijson

from markweave.conversion.archive import ApprovedDocument
from markweave.conversion.bibliography import (
    MAX_NORMALIZED_BIBLIOGRAPHY_BYTES,
    Bibliography,
    bibliography_normalization_limit,
    invalid_bibliography,
    read_bibliography,
)
from markweave.conversion.citations import (
    CitationCluster,
    CitationInputs,
    bind_citation_clusters,
    mark_citation_clusters,
    sanitize_citeproc_links,
)
from markweave.conversion.engine_launcher import (
    ENGINE_UNAVAILABLE_EXIT_STATUS,
    isolated_engine_command,
)
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorCode,
    ConversionErrorDetail,
    invalid_pandoc_ast,
    validation_error,
)
from markweave.conversion.image_references import resolve_local_image_path
from markweave.conversion.markdown_resources import rewrite_destinations
from markweave.conversion.validation import (
    PANDOC_READER,
    ApprovedMarkdown,
    validate_document,
    validate_pandoc_ast,
)

_CROSS_REFERENCE_FILTER = Path(__file__).resolve().with_name("cross_references.lua")
_PAGE_BREAK_FILTER = Path(__file__).resolve().with_name("page_breaks.lua")
_HTML_FORMATTING_FILTER = Path(__file__).resolve().with_name("html_formatting.lua")
PANDOC_AST_VALIDATION_CAP = 64 * 1024 * 1024
# Citeproc preparation materializes the AST instead of just streaming it.
PANDOC_CITATION_AST_CAP = 32 * 1024 * 1024
MIB = 1024 * 1024
# Pandoc's GHC heap caps. Writers get the worker budget less room for the
# worker itself; the AST read and citeproc need far less. See docs/configuration.md.
PANDOC_WRITER_HEAP_BYTES = 640 * MIB
PANDOC_READER_HEAP_BYTES = 384 * MIB
LOCAL_PANDOC_WRITER_HEAP_BYTES = 1024 * MIB
LOCAL_PANDOC_READER_HEAP_BYTES = 512 * MIB
PANDOC_PROBE_HEAP_BYTES = 128 * MIB
PANDOC_WORKER_HEAP_RESERVE_BYTES = 128 * MIB
# GHC's runtime exits with these statuses on heap and stack exhaustion.
GHC_HEAP_EXHAUSTED_STATUSES = frozenset({251, 252})
_PANDOC_PARSE_ERROR_STATUS = 64
_MISSING_CITATION_WARNING = (
    "[citations_missing] Some citation keys were absent from the bibliography."
)
_BIBLIOGRAPHY_LINKS_WARNING = (
    "[bibliography_links] Some bibliography links were removed."
)
_DEFAULT_STYLE_WARNING = (
    "[citation_style_default] The bundled Harvard citation style was used."
)
_AST_MAX_DEPTH = 256
_AST_CHUNK_BYTES = 64 * 1024
_JSON_STRUCTURE = re.compile(rb'["\\\[\]{}]')

_REQUIRED_DOCX_PARTS = frozenset(
    {"[Content_Types].xml", "_rels/.rels", "word/document.xml"}
)


@dataclass(frozen=True)
class PandocConfig:
    """Pandoc executable, deadlines, cancellation polling, and workspace root."""

    executable: str
    timeout_seconds: float
    termination_grace_seconds: float
    workspace_root: Path | None = None
    cancellation_poll_seconds: float = 0.1
    ast_max_bytes: int = PANDOC_AST_VALIDATION_CAP
    citation_ast_max_bytes: int = PANDOC_CITATION_AST_CAP
    writer_heap_bytes: int = PANDOC_WRITER_HEAP_BYTES
    reader_heap_bytes: int = PANDOC_READER_HEAP_BYTES

    def __post_init__(self) -> None:
        if not self.executable or "\0" in self.executable:
            raise ValueError("Pandoc executable must be a non-empty path or command")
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
                raise ValueError("Pandoc deadlines must be finite and positive")
        if self.workspace_root is not None and not self.workspace_root.is_dir():
            raise ValueError("Pandoc workspace root must be an existing directory")
        if self.ast_max_bytes <= 0 or self.citation_ast_max_bytes <= 0:
            raise ValueError("Pandoc AST limit must be positive")
        for heap in (self.writer_heap_bytes, self.reader_heap_bytes):
            if type(heap) is not int or heap < MIB:
                raise ValueError("Pandoc heap caps must be at least one MiB")


def pandoc_heap_arguments(heap_bytes: int) -> list[str]:
    """Return the GHC runtime options that cap Pandoc's heap."""

    size = f"{heap_bytes // MIB}m" if heap_bytes % MIB == 0 else str(heap_bytes)
    return ["+RTS", f"-M{size}", "-RTS"]


def pandoc_memory_limit() -> ConversionError:
    return ConversionError(
        ConversionErrorCode.PANDOC_FAILURE,
        "The document needs more memory than this server allows. "
        "Split it or reduce repeated content.",
        detail=ConversionErrorDetail.MEMORY_LIMIT,
    )


def _ast_limit_error() -> ConversionError:
    return validation_error("Markdown input exceeds configured conversion limits.")


def _citation_ast_limit_error() -> ConversionError:
    return validation_error(
        "Document exceeds the configured citation rendering limits.",
        category="citations",
    )


@dataclass(slots=True)
class _AstBounds:
    """Track JSON structure across pipe reads without constructing the AST."""

    limit: int
    limit_error: Callable[[], ConversionError] = _ast_limit_error
    size: int = 0
    depth: int = 0
    quoted: bool = False
    escaped_offset: int = -1

    def consume(self, chunk: bytes) -> None:
        if self.size + len(chunk) > self.limit:
            raise self.limit_error()
        for match in _JSON_STRUCTURE.finditer(chunk):
            position = self.size + match.start()
            symbol = match[0]
            if self.quoted:
                if position == self.escaped_offset:
                    continue
                if symbol == b"\\":
                    self.escaped_offset = position + 1
                elif symbol == b'"':
                    self.quoted = False
            elif symbol == b'"':
                self.quoted = True
            else:
                self.depth += 1 if symbol in {b"[", b"{"} else -1
                if not 0 <= self.depth <= _AST_MAX_DEPTH:
                    raise self.limit_error()
        self.size += len(chunk)


def _is_safe_docx(
    data: bytes, required_parts: frozenset[str] = _REQUIRED_DOCX_PARTS
) -> bool:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return False
    with archive:
        members = archive.infolist()
        names: set[str] = set()
        for member in members:
            name = member.filename
            path = PurePosixPath(name)
            if (
                not name
                or "\0" in name
                or "\\" in name
                or path.is_absolute()
                or ".." in path.parts
                or stat.S_ISLNK(member.external_attr >> 16)
                or member.flag_bits & 1
                or name in names
            ):
                return False
            names.add(name)
        return names >= required_parts


def _with_normalized_image_paths(markdown: ApprovedMarkdown) -> ApprovedMarkdown:
    """Give normalized PNG assets matching extensions for Pandoc's MIME detection."""

    renamed = tuple(
        resource.path
        for resource in markdown.resources
        if resource.media_type == "image/png"
        and resource.path.suffix.casefold() != ".png"
    )
    if not renamed:
        return markdown
    parent = markdown.entrypoint.parent
    occupied = {
        unicodedata.normalize("NFC", path.relative_to(parent).parts[0]).casefold()
        for path in (
            markdown.entrypoint,
            *(resource.path for resource in markdown.resources),
        )
        if path.is_relative_to(parent)
    }
    directory = "markweave-images"
    while directory in occupied:
        directory += "-"
    aliases = {
        original: parent / directory / f"image-{index}.png"
        for index, original in enumerate(renamed, 1)
    }

    def rename(destination: str) -> str:
        alias = aliases.get(resolve_local_image_path(destination, markdown.entrypoint))
        return destination if alias is None else alias.relative_to(parent).as_posix()

    text, _ = rewrite_destinations(markdown.text, rename_image=rename)
    return replace(
        markdown,
        text=text,
        resources=tuple(
            replace(resource, path=aliases.get(resource.path, resource.path))
            for resource in markdown.resources
        ),
    )


def _check_exit_status(return_code: int, *, bibtex_reader: bool) -> None:
    if return_code == ENGINE_UNAVAILABLE_EXIT_STATUS:
        raise ConversionError(
            ConversionErrorCode.PANDOC_UNAVAILABLE,
            "Pandoc is unavailable.",
        )
    if bibtex_reader and return_code == _PANDOC_PARSE_ERROR_STATUS:
        raise invalid_bibliography()
    if return_code in GHC_HEAP_EXHAUSTED_STATUSES:
        # Deterministic for the same input: fail the job, never retry it.
        raise pandoc_memory_limit()
    if return_code != 0:
        raise ConversionError(
            ConversionErrorCode.PANDOC_FAILURE,
            "Pandoc conversion failed.",
        )


class PandocDocxConverter:
    """Run Pandoc with fixed arguments inside a disposable per-call workspace."""

    output_format = "docx"
    required_parts = _REQUIRED_DOCX_PARTS
    extra_arguments: tuple[str, ...] = ()
    # Run after the shared structure filters, immediately before the writer.
    final_filters: tuple[Path, ...] = ()
    applies_document_options = True

    def __init__(
        self,
        config: PandocConfig,
        host_environment: Mapping[str, str],
    ) -> None:
        self._config = config
        self._host_environment = dict(host_environment)

    def _environment(self, workspace: Path) -> dict[str, str]:
        environment = {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TZ": "UTC"}
        if "PATH" in self._host_environment:
            environment["PATH"] = self._host_environment["PATH"]
        environment.update(
            {
                "HOME": str(workspace / "home"),
                "TMPDIR": str(workspace / "tmp"),
                "XDG_CACHE_HOME": str(workspace / "cache"),
                "XDG_CONFIG_HOME": str(workspace / "config"),
                "XDG_DATA_HOME": str(workspace / "data"),
            }
        )
        return environment

    def convert(
        self,
        markdown: ApprovedMarkdown,
        reference_docx: bytes | None,
        *,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        warnings: list[str] | None = None,
    ) -> bytes:
        validated = validate_document(
            ApprovedDocument(
                markdown.text,
                markdown.entrypoint,
                markdown.resources,
                markdown.image_limits,
            ),
            allow_empty=True,
            html_policy="reject",
        )
        try:
            temporary = tempfile.TemporaryDirectory(
                prefix="md-converter-pandoc-", dir=self._config.workspace_root
            )
        except OSError:
            raise self._workspace_failure() from None
        workspace = Path(temporary.name)
        try:
            result = self._convert_in_workspace(
                workspace,
                _with_normalized_image_paths(
                    replace(
                        validated,
                        document_options=markdown.document_options,
                        citations=markdown.citations,
                    )
                ),
                reference_docx,
                deadline_monotonic=deadline_monotonic,
                cancellation_requested=cancellation_requested,
                warnings=warnings,
            )
            if warnings is not None:
                warnings.extend(self._workspace_warnings(workspace))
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

    def _finalize_output(
        self, content: bytes, _check_progress: Callable[[], None]
    ) -> bytes:
        return content

    def _workspace_warnings(self, workspace: Path) -> list[str]:
        """Translate fixed, content-free filter markers into job warnings."""

        if (workspace / "unresolved-cross-references").exists():
            return ["Some cross-references could not be resolved."]
        return []

    def _read_output(self, path: Path) -> bytes:
        return path.read_bytes()

    def _check_output(self, content: bytes) -> None:
        if not _is_safe_docx(content, self.required_parts):
            raise ConversionError(
                ConversionErrorCode.INVALID_DOCX
                if self.output_format == "docx"
                else ConversionErrorCode.INVALID_PPTX,
                f"Pandoc produced an invalid {self.output_format.upper()} document.",
            )

    def _convert_in_workspace(  # noqa: PLR0912, PLR0913, PLR0915 - ordered engine pipeline
        self,
        workspace: Path,
        markdown: ApprovedMarkdown,
        reference_docx: bytes | None,
        *,
        deadline_monotonic: float | None,
        cancellation_requested: Callable[[], bool] | None,
        warnings: list[str] | None,
    ) -> bytes:
        engine_deadline = time.monotonic() + self._config.timeout_seconds
        if deadline_monotonic is not None:
            engine_deadline = min(engine_deadline, deadline_monotonic)

        def check_progress() -> None:
            self._check_engine_progress(engine_deadline, cancellation_requested)

        source = markdown.text
        clusters = {}
        if markdown.citations is not None:
            source, clusters = mark_citation_clusters(source, check_progress)
        try:
            for directory in ("home", "tmp", "cache", "config", "data"):
                (workspace / directory).mkdir(mode=0o700)
            package_path = workspace / "package"
            package_path.mkdir(mode=0o700)
            markdown_path = package_path / markdown.entrypoint
            markdown_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            reference_path = workspace / f"reference.{self.output_format}"
            output_path = workspace / f"output.{self.output_format}"
            markdown_path.write_text(source, encoding="utf-8")
            for resource in markdown.resources:
                resource_path = package_path / resource.path
                resource_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if resource_path.exists() or resource_path.is_symlink():
                    raise OSError
                resource_path.write_bytes(resource.content)
            if reference_docx is not None:
                reference_path.write_bytes(reference_docx)
        except OSError:
            raise self._workspace_failure() from None
        ast_path = workspace / "document.json"
        self._validated_json_output(
            markdown,
            [
                f"--from={PANDOC_READER}",
                "--to=json",
                "--sandbox",
                str(markdown_path),
            ],
            ast_path,
            deadline_monotonic=engine_deadline,
            cancellation_requested=cancellation_requested,
        )
        if markdown.citations is not None:
            ast_path, citation_warnings = self._run_citeproc(
                ast_path,
                markdown,
                markdown.citations,
                clusters,
                deadline_monotonic=engine_deadline,
                cancellation_requested=cancellation_requested,
            )
            if warnings is not None:
                warnings.extend(citation_warnings)
        structure_arguments = [
            f"--lua-filter={_HTML_FORMATTING_FILTER}",
            f"--lua-filter={_CROSS_REFERENCE_FILTER}",
        ]
        if self.output_format == "docx":
            structure_arguments.append(f"--lua-filter={_PAGE_BREAK_FILTER}")
        if self.applies_document_options and markdown.document_options is not None:
            structure_arguments.extend(markdown.document_options.pandoc_arguments())
        structure_arguments.extend(
            f"--lua-filter={filter_path}" for filter_path in self.final_filters
        )
        arguments = [
            self._config.executable,
            *pandoc_heap_arguments(self._config.writer_heap_bytes),
            "--from=json",
            f"--to={self.output_format}",
            f"--resource-path={markdown_path.parent}",
            f"--output={output_path}",
            *self.extra_arguments,
            *structure_arguments,
            str(ast_path),
        ]
        if reference_docx is not None:
            arguments.insert(
                arguments.index(f"--to={self.output_format}") + 1,
                f"--reference-doc={reference_path}",
            )
        process = self._start(arguments, workspace)
        self._wait(
            process,
            deadline_monotonic=engine_deadline,
            cancellation_requested=cancellation_requested,
        )
        try:
            if output_path.is_symlink():
                raise OSError
            result = self._read_output(output_path)
        except OSError:
            raise self._workspace_failure() from None
        self._check_output(result)

        return self._finalize_output(result, check_progress)

    def _run_citeproc(  # noqa: PLR0913 - shared deadline and cancellation
        self,
        ast_path: Path,
        markdown: ApprovedMarkdown,
        inputs: CitationInputs,
        clusters: dict[str, CitationCluster],
        *,
        deadline_monotonic: float,
        cancellation_requested: Callable[[], bool] | None,
    ) -> tuple[Path, list[str]]:
        workspace = ast_path.parent
        try:
            bibliography = self._bibliography_records(
                workspace,
                inputs,
                deadline_monotonic=deadline_monotonic,
                cancellation_requested=cancellation_requested,
            )
            document = json.loads(ast_path.read_bytes())
            metadata = document["meta"]
            cited: set[str] = set()
            bibliography_placeholders: dict[str, int] = {}
            bind_citation_clusters(
                document["blocks"], clusters, cited, bibliography_placeholders
            )
            # Citeproc sees only the approved local files and document blocks.
            # In particular, inline references, abbreviation files, and additional
            # bibliography metadata cannot be supplied by the uploaded document.
            document["meta"] = {}
            ast_path.write_bytes(
                json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            )
            del document
            (workspace / "references.json").write_bytes(bibliography.csl_json())
            (workspace / "style.csl").write_bytes(inputs.style)
            rendered = workspace / "cited.json"
            self._validated_json_output(
                markdown,
                [
                    "--from=json",
                    "--to=json",
                    "--sandbox",
                    "--citeproc",
                    "--bibliography=references.json",
                    "--csl=style.csl",
                    ast_path.name,
                ],
                rendered,
                deadline_monotonic=deadline_monotonic,
                cancellation_requested=cancellation_requested,
                defer_link_policy=True,
            )
            result = json.loads(rendered.read_bytes())
            removed_citeproc_links = sanitize_citeproc_links(
                result["blocks"], bibliography_placeholders
            )
            result["meta"] = {
                key: value
                for key, value in metadata.items()
                if key
                not in {
                    "bibliography",
                    "csl",
                    "citation-abbreviations",
                    "references",
                    "suppress-bibliography",
                    "nocite",
                }
            }
            rendered.write_bytes(
                json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            )
            del result
            with rendered.open("rb") as source:
                validate_pandoc_ast(ijson.basic_parse(source), markdown)
        except (
            ijson.JSONError,
            ValueError,
            RecursionError,
            StopIteration,
            IndexError,
            TypeError,
            KeyError,
        ):
            raise invalid_pandoc_ast() from None
        except OSError:
            raise self._workspace_failure() from None
        warnings = []
        if inputs.default_style:
            warnings.append(_DEFAULT_STYLE_WARNING)
        if bibliography.removed_links or removed_citeproc_links:
            warnings.append(_BIBLIOGRAPHY_LINKS_WARNING)
        if cited.difference(record["id"] for record in bibliography.records):
            warnings.append(_MISSING_CITATION_WARNING)
        return rendered, warnings

    def _bibliography_records(
        self,
        workspace: Path,
        inputs: CitationInputs,
        *,
        deadline_monotonic: float,
        cancellation_requested: Callable[[], bool] | None,
    ) -> Bibliography:
        if not inputs.bibtex:
            return read_bibliography(inputs.bibliography)
        try:
            source = inputs.bibliography.decode("utf-8-sig")
        except UnicodeError:
            raise invalid_bibliography() from None
        (workspace / "references.bib").write_text(source, encoding="utf-8")
        normalized = workspace / "bibtex.json"
        with normalized.open("xb") as target:
            reader = self._start(
                [
                    self._config.executable,
                    *pandoc_heap_arguments(
                        min(PANDOC_PROBE_HEAP_BYTES, self._config.reader_heap_bytes)
                    ),
                    "--from=bibtex",
                    "--to=csljson",
                    "--sandbox",
                    "references.bib",
                ],
                workspace,
                stdout=subprocess.PIPE,
            )
            with closing(
                self._capture_ast(
                    reader,
                    target,
                    deadline_monotonic=deadline_monotonic,
                    cancellation_requested=cancellation_requested,
                    bounds=_AstBounds(
                        MAX_NORMALIZED_BIBLIOGRAPHY_BYTES,
                        bibliography_normalization_limit,
                    ),
                    bibtex_reader=True,
                )
            ) as chunks:
                deque(chunks, maxlen=0)
        return read_bibliography(normalized.read_bytes(), from_bibtex=True)

    def _validated_json_output(  # noqa: PLR0913 - explicit stream and link policy
        self,
        markdown: ApprovedMarkdown,
        arguments: list[str],
        ast_path: Path,
        *,
        deadline_monotonic: float,
        cancellation_requested: Callable[[], bool] | None,
        defer_link_policy: bool = False,
    ) -> None:
        bounds = _AstBounds(self._config.ast_max_bytes)
        if markdown.citations is not None:
            bounds = _AstBounds(
                min(
                    self._config.ast_max_bytes,
                    self._config.citation_ast_max_bytes,
                    PANDOC_CITATION_AST_CAP,
                ),
                _citation_ast_limit_error,
            )
        try:
            with ast_path.open("xb") as target:
                reader = self._start(
                    [
                        self._config.executable,
                        *pandoc_heap_arguments(self._config.reader_heap_bytes),
                        *arguments,
                    ],
                    ast_path.parent,
                    stdout=subprocess.PIPE,
                )
                with closing(
                    self._capture_ast(
                        reader,
                        target,
                        deadline_monotonic=deadline_monotonic,
                        cancellation_requested=cancellation_requested,
                        bounds=bounds,
                    )
                ) as chunks:
                    validate_pandoc_ast(
                        ijson.basic_parse(ijson.from_iter(chunks)),
                        markdown,
                        defer_link_policy=defer_link_policy,
                    )
        except ijson.JSONError, ValueError, RecursionError, StopIteration:
            raise invalid_pandoc_ast() from None
        except OSError:
            raise self._workspace_failure() from None

    def _capture_ast(  # noqa: PLR0913 - explicit stream and subprocess limits
        self,
        reader: subprocess.Popen[bytes],
        target: BinaryIO,
        *,
        deadline_monotonic: float,
        cancellation_requested: Callable[[], bool] | None,
        bounds: _AstBounds,
        bibtex_reader: bool = False,
    ) -> Generator[bytes]:
        stdout = reader.stdout
        try:
            if stdout is None:
                raise self._workspace_failure()
            with selectors.DefaultSelector() as selector:
                selector.register(stdout, selectors.EVENT_READ)
                while True:
                    remaining = self._check_engine_progress(
                        deadline_monotonic, cancellation_requested
                    )
                    if not selector.select(
                        min(remaining, self._config.cancellation_poll_seconds)
                    ):
                        continue
                    chunk = os.read(stdout.fileno(), _AST_CHUNK_BYTES)
                    if not chunk:
                        break
                    bounds.consume(chunk)
                    target.write(chunk)
                    yield chunk
            self._wait(
                reader,
                deadline_monotonic=deadline_monotonic,
                cancellation_requested=cancellation_requested,
                bibtex_reader=bibtex_reader,
            )
        except BaseException:
            if reader.poll() is None:
                self._terminate_group(reader)
            raise
        finally:
            if stdout is not None:
                stdout.close()

    @staticmethod
    def _check_engine_progress(
        deadline_monotonic: float,
        cancellation_requested: Callable[[], bool] | None,
    ) -> float:
        if cancellation_requested is not None and cancellation_requested():
            raise ConversionError(
                ConversionErrorCode.PANDOC_FAILURE,
                "Pandoc conversion was interrupted.",
            )
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0:
            raise ConversionError(
                ConversionErrorCode.PANDOC_TIMEOUT,
                "Pandoc conversion timed out.",
            )
        return remaining

    @staticmethod
    def _workspace_failure() -> ConversionError:
        return ConversionError(
            ConversionErrorCode.WORKSPACE_FAILURE,
            "The conversion workspace failed.",
        )

    def _start(
        self, arguments: list[str], workspace: Path, *, stdout: int = subprocess.DEVNULL
    ) -> subprocess.Popen[bytes]:
        try:
            return subprocess.Popen(  # noqa: S603 - fixed arguments and no shell
                isolated_engine_command(arguments),
                cwd=workspace,
                env=self._environment(workspace),
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.DEVNULL,
                shell=False,
                start_new_session=True,
                close_fds=True,
            )
        except OSError:
            raise ConversionError(
                ConversionErrorCode.PANDOC_UNAVAILABLE,
                "Pandoc is unavailable.",
            ) from None

    def _wait(
        self,
        process: subprocess.Popen[bytes],
        *,
        deadline_monotonic: float | None,
        cancellation_requested: Callable[[], bool] | None,
        bibtex_reader: bool = False,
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
                    ConversionErrorCode.PANDOC_TIMEOUT,
                    "Pandoc conversion timed out.",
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
                        ConversionErrorCode.PANDOC_FAILURE,
                        "Pandoc conversion was interrupted.",
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._terminate_group(process)
                    raise ConversionError(
                        ConversionErrorCode.PANDOC_TIMEOUT,
                        "Pandoc conversion timed out.",
                    )
                try:
                    return_code = process.wait(
                        timeout=min(self._config.cancellation_poll_seconds, remaining)
                    )
                    break
                except subprocess.TimeoutExpired:
                    continue
        _check_exit_status(return_code, bibtex_reader=bibtex_reader)

    def _terminate_group(self, process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=self._config.termination_grace_seconds)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        process.wait()
