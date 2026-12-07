"""Isolated, bounded DOCX-to-PDF conversion through LibreOffice."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import pwd
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import unicodedata
import zipfile
from collections.abc import Callable, Mapping
from contextlib import ExitStack, suppress
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import NoReturn
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring, iterparse
from pypdf import PdfReader, apply_configuration
from pypdf.errors import LimitReachedError, PyPdfError
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    StreamObject,
)

from markweave.conversion.document_options import DocumentOptions, PdfProfile
from markweave.conversion.engine_launcher import (
    ENGINE_UNAVAILABLE_EXIT_STATUS,
    isolated_engine_command,
)
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.link_policy import is_safe_external_link

_PDF_EXPORT_FILTER = "pdf:writer_pdf_Export"
_ODT_EXPORT_FILTER = "odt:writer8"
_ODT_MIMETYPE = b"application/vnd.oasis.opendocument.text"
_ODT_MANIFEST = "META-INF/manifest.xml"
_REQUIRED_ODT_PARTS = frozenset(
    {"mimetype", "content.xml", "styles.xml", _ODT_MANIFEST}
)
_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
_XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"
_ODF_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_ODF_DRAW = "{urn:oasis:names:tc:opendocument:xmlns:drawing:1.0}"
_ODF_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
_ODF_TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_ODF_META_TEMPLATE = "{urn:oasis:names:tc:opendocument:xmlns:meta:1.0}template"
_ODF_MANIFEST = "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}"
_ODF_LINK_ELEMENTS = frozenset({f"{_ODF_TEXT}a", f"{_ODF_DRAW}a"})
_ODF_ACTIVE_ELEMENTS = frozenset(
    {
        f"{_ODF_OFFICE}script",
        f"{_ODF_OFFICE}event-listeners",
        f"{_ODF_OFFICE}dde-source",
        f"{_ODF_TEXT}execute-macro",
        f"{_ODF_TEXT}dde-connection-decl",
        f"{_ODF_TABLE}dde-link",
        f"{_ODF_DRAW}applet",
        f"{_ODF_DRAW}floating-frame",
        f"{_ODF_DRAW}object-ole",
        f"{_ODF_DRAW}plugin",
    }
)
_ODF_SCRIPT_DIRECTORIES = ("Basic/", "Scripts/")
# Word stores an SVG beside a required PNG fallback in this blip extension.
# Removing it makes LibreOffice import the fallback, so no SVG reaches the ODT.
_SVG_BLIP_EXTENSION = re.compile(
    rb"<(?P<prefix>(?:[A-Za-z_][\w.-]*:)?)ext\b[^>]*\buri\s*=\s*(?P<quote>[\"'])"
    rb"\{96DAC541-7B7A-43D3-8B79-37D633B846F1\}(?P=quote)[^>]*(?<!/)>"
    rb".*?</(?P=prefix)ext\s*>",
    re.DOTALL | re.IGNORECASE,
)
ODT_SVG_FALLBACK_WARNING = (
    "[odt_svg_fallback] SVG pictures were exported with their PNG fallback."
)
_SVG_SUFFIXES = (".svg", ".svgz")
_PROFILE_FILTER_OPTIONS = {
    PdfProfile.PDF_A_2B: {"SelectPdfVersion": {"type": "long", "value": "2"}},
    PdfProfile.TAGGED: {"UseTaggedPDF": {"type": "boolean", "value": "true"}},
}
_PDF_A_ID = "{http://www.aiim.org/pdfa/ns/id/}"
_OUTPUT_FORMAT = "pdf"
_READ_CHUNK_BYTES = 64 * 1024
_PROHIBITED_PDF_KEYS = frozenset(
    {
        "/AA",
        "/AcroForm",
        "/AF",
        "/EF",
        "/EmbeddedFiles",
        "/Filespec",
        "/JS",
        "/JavaScript",
        "/OpenAction",
        "/RichMedia",
        "/XFA",
    }
)
_PROHIBITED_ACTIONS = frozenset(
    {
        "/GoTo3DView",
        "/GoToE",
        "/GoToR",
        "/Hide",
        "/ImportData",
        "/JavaScript",
        "/Launch",
        "/Movie",
        "/Named",
        "/Rendition",
        "/ResetForm",
        "/RichMediaExecute",
        "/SetOCGState",
        "/Sound",
        "/SubmitForm",
        "/Thread",
        "/Trans",
    }
)
_SAFE_PDF_ACTIONS = frozenset({"/GoTo", "/URI"})
_HEX_DIGITS = frozenset("0123456789abcdef")
_MAX_METADATA_CHARACTERS = 256
_SHA256_CHARACTERS = 64
_REQUIRED_DOCX_PARTS = frozenset(
    {"[Content_Types].xml", "_rels/.rels", "word/document.xml"}
)
_SUPPORTED_DOCX_COMPRESSION = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_WORD_NAMESPACE = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_INDEX_EXPORT_SCRIPT = Path(__file__).resolve().with_name("update_document_indexes.py")
_UNO_PIPE_BASES = (Path("/tmp"), Path("/var/tmp"))  # noqa: S108 - LibreOffice ABI, private directory below


def _safe_metadata(value: str) -> bool:
    return (
        type(value) is str
        and 0 < len(value) <= _MAX_METADATA_CHARACTERS
        and value == value.strip()
        and not any(unicodedata.category(char).startswith("C") for char in value)
    )


def _is_sha256(value: str) -> bool:
    return len(value) == _SHA256_CHARACTERS and set(value) <= _HEX_DIGITS


@dataclass(frozen=True, slots=True)
class _ExportKind:
    """Stable error identity for one LibreOffice export format."""

    label: str
    timeout: ConversionErrorCode
    cancelled: ConversionErrorCode
    failure: ConversionErrorCode
    limit: ConversionErrorCode
    invalid: ConversionErrorCode


_PDF = _ExportKind(
    "PDF",
    ConversionErrorCode.PDF_TIMEOUT,
    ConversionErrorCode.PDF_CANCELLED,
    ConversionErrorCode.PDF_FAILURE,
    ConversionErrorCode.PDF_LIMIT_EXCEEDED,
    ConversionErrorCode.INVALID_PDF,
)
_ODT = _ExportKind(
    "ODT",
    ConversionErrorCode.ODT_TIMEOUT,
    ConversionErrorCode.ODT_CANCELLED,
    ConversionErrorCode.ODT_FAILURE,
    ConversionErrorCode.ODT_LIMIT_EXCEEDED,
    ConversionErrorCode.INVALID_ODT,
)


@dataclass(frozen=True, slots=True)
class PdfLimits:
    """Configured size and structure limits for DOCX inputs and PDF outputs."""

    max_docx_bytes: int
    max_docx_entries: int
    max_docx_member_uncompressed_bytes: int
    max_docx_total_uncompressed_bytes: int
    max_docx_compression_ratio: float
    max_pdf_bytes: int
    max_pdf_decoded_stream_bytes: int
    max_pages: int
    max_pdf_objects: int
    max_pdf_object_depth: int
    hard_docx_bytes: int | None = None

    def for_confirmed_archive(self, confirmed: bool) -> PdfLimits:
        hard = self.hard_docx_bytes
        if not confirmed or hard is None:
            return self
        return replace(
            self,
            max_docx_bytes=hard,
            max_docx_total_uncompressed_bytes=hard,
            max_docx_member_uncompressed_bytes=min(
                hard,
                self.max_docx_member_uncompressed_bytes
                * hard
                // self.max_docx_total_uncompressed_bytes,
            ),
        )

    def __post_init__(self) -> None:
        if any(
            type(value) is not int or value <= 0
            for value in (
                self.max_docx_bytes,
                self.max_docx_entries,
                self.max_docx_member_uncompressed_bytes,
                self.max_docx_total_uncompressed_bytes,
                self.max_pdf_bytes,
                self.max_pdf_decoded_stream_bytes,
                self.max_pages,
                self.max_pdf_objects,
                self.max_pdf_object_depth,
            )
        ):
            raise ValueError("PDF limits must be positive integers")
        if (
            type(self.max_docx_compression_ratio) not in {int, float}
            or not math.isfinite(self.max_docx_compression_ratio)
            or self.max_docx_compression_ratio < 1.0
        ):
            raise ValueError(
                "DOCX compression ratio must be a finite number at least 1"
            )


@dataclass(frozen=True, slots=True)
class LibreOfficeConfig:
    """Explicit engine identity, deadlines, polling, and workspace root."""

    executable: str
    version: str
    timeout_seconds: float
    termination_grace_seconds: float
    cancellation_poll_seconds: float
    workspace_root: Path | None = None

    def __post_init__(self) -> None:
        if not _safe_metadata(self.executable) or "\0" in self.executable:
            raise ValueError(
                "LibreOffice executable must be a non-empty path or command"
            )
        if not _safe_metadata(self.version):
            raise ValueError("LibreOffice version must be safe non-empty metadata")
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
                raise ValueError("LibreOffice deadlines must be finite and positive")
        if self.workspace_root is not None and not self.workspace_root.is_dir():
            raise ValueError("LibreOffice workspace root must be an existing directory")


@dataclass(frozen=True, slots=True)
class PdfTraceabilityContext:
    """Caller-owned immutable versions needed to reproduce one conversion."""

    application_version: str
    conversion_contract_version: str
    template_id: str | None
    template_version: str | None
    template_sha256: str | None
    pandoc_version: str
    pandoc_reader: str
    mermaid_version: str
    chromium_version: str
    font_manifest_sha256: str
    template_mode: str = "versioned"
    document_options: DocumentOptions | None = None

    def __post_init__(self) -> None:
        metadata = (
            self.application_version,
            self.conversion_contract_version,
            self.template_mode,
            self.pandoc_version,
            self.pandoc_reader,
            self.mermaid_version,
            self.chromium_version,
        )
        if any(not _safe_metadata(value) for value in metadata):
            raise ValueError("PDF traceability metadata must be safe and non-empty")
        template_values = (
            self.template_id,
            self.template_version,
            self.template_sha256,
        )
        if self.template_mode == "versioned":
            template_id = self.template_id
            template_version = self.template_version
            template_sha256 = self.template_sha256
            if (
                template_id is None
                or template_version is None
                or template_sha256 is None
            ):
                raise ValueError("Versioned PDF traceability requires a template")
            if not _safe_metadata(template_id) or not _safe_metadata(template_version):
                raise ValueError("PDF traceability metadata must be safe and non-empty")
            if not _is_sha256(template_sha256):
                raise ValueError("PDF traceability digests must be lowercase SHA-256")
        elif self.template_mode == "local-file":
            # Serverless local conversion (D1) uses an unversioned operator file.
            if self.template_id is not None or self.template_version is not None:
                raise ValueError("Invalid PDF template traceability mode")
            if self.template_sha256 is None or not _is_sha256(self.template_sha256):
                raise ValueError("PDF traceability digests must be lowercase SHA-256")
        elif self.template_mode != "pandoc-default" or any(
            value is not None for value in template_values
        ):
            raise ValueError("Invalid PDF template traceability mode")
        if not _is_sha256(self.font_manifest_sha256):
            raise ValueError("PDF traceability digests must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class PdfPage:
    """One validated PDF page size in points."""

    width_points: float
    height_points: float


@dataclass(frozen=True, slots=True)
class PdfTraceabilityManifest:
    """Canonical, content-free reproduction metadata external to PDF bytes."""

    schema_version: int
    application_version: str
    conversion_contract_version: str
    template_id: str | None
    template_version: str | None
    template_sha256: str | None
    source_docx_sha256: str
    output_pdf_sha256: str
    output_pdf_bytes: int
    pages: tuple[PdfPage, ...]
    pandoc_version: str
    pandoc_reader: str
    mermaid_version: str
    chromium_version: str
    libreoffice_version: str
    font_manifest_sha256: str
    export_filter: str
    output_format: str
    template_mode: str = "versioned"
    document_options: DocumentOptions | None = None
    pdf_profile_applied: bool | None = None

    def canonical_json(self) -> bytes:
        """Serialize without timestamps, paths, user data, or unstable whitespace."""

        fields = asdict(self)
        if self.document_options is None:
            del fields["document_options"]
        else:
            fields["document_options"] = self.document_options.as_dict()
        if self.pdf_profile_applied is None:
            del fields["pdf_profile_applied"]
        return json.dumps(
            fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")


@dataclass(frozen=True, slots=True)
class PdfArtifact:
    """Validated PDF bytes paired with their immutable traceability manifest."""

    pdf: bytes
    manifest: PdfTraceabilityManifest
    warnings: tuple[str, ...] = ()


class _EngineExportError(ConversionError):
    """LibreOffice exited unsuccessfully after starting."""


def _error(code: ConversionErrorCode, message: str) -> NoReturn:
    raise ConversionError(code, message)


def _environment(workspace: Path, host: Mapping[str, str]) -> dict[str, str]:
    environment = {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TZ": "UTC"}
    for name in ("PATH", "FONTCONFIG_FILE", "FONTCONFIG_PATH"):
        if name in host:
            environment[name] = host[name]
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


def _safe_docx_member(
    member: zipfile.ZipInfo, names: set[str], limits: PdfLimits
) -> bool:
    name = member.filename
    path = PurePosixPath(name)
    compressed_size = member.compress_size
    ratio = (
        member.file_size / compressed_size
        if compressed_size
        else math.inf
        if member.file_size
        else 0.0
    )
    return not (
        not name
        or "\0" in name
        or "\\" in name
        or path.is_absolute()
        or ".." in path.parts
        or stat.S_ISLNK(member.external_attr >> 16)
        or member.flag_bits & 1
        or member.compress_type not in _SUPPORTED_DOCX_COMPRESSION
        or name in names
        or member.file_size > limits.max_docx_member_uncompressed_bytes
        or (member.file_size and compressed_size <= 0)
        or ratio > limits.max_docx_compression_ratio
    )


def _safe_docx(data: bytes, limits: PdfLimits) -> bool:
    """Preflight the trusted pipeline DOCX without expanding archive members."""

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except OSError, zipfile.BadZipFile:
        return False
    with archive:
        members = archive.infolist()
        if not members or len(members) > limits.max_docx_entries:
            return False
        names: set[str] = set()
        total_uncompressed = 0
        for member in members:
            if not _safe_docx_member(member, names, limits):
                return False
            total_uncompressed += member.file_size
            if total_uncompressed > limits.max_docx_total_uncompressed_bytes:
                return False
            names.add(member.filename)
        return names >= _REQUIRED_DOCX_PARTS


def _odf_reference_exists(reference: str, names: set[str]) -> bool:
    path = reference.removeprefix("./").rstrip("/")
    parts = PurePosixPath(path).parts
    if (
        not path
        or ":" in path
        or "\\" in path
        or path.startswith("/")
        or any(part in {"", ".", ".."} for part in parts)
    ):
        return False
    return path in names or any(name.startswith(f"{path}/") for name in names)


def _check_odf_part(
    archive: zipfile.ZipFile,
    part: str,
    names: set[str],
    *,
    declared_xml: set[str] | None = None,
) -> None:
    with archive.open(part) as content:
        for _, node in iterparse(content, forbid_dtd=True):
            if node.tag in _ODF_ACTIVE_ELEMENTS or _XML_BASE in node.attrib:
                raise ValueError
            reference = node.get(_XLINK_HREF)
            if reference is not None and not (
                (
                    node.tag in _ODF_LINK_ELEMENTS
                    and (reference.startswith("#") or is_safe_external_link(reference))
                )
                # Writer records the absence of a linked template as an empty href.
                or (node.tag == _ODF_META_TEMPLATE and reference == "")
                or _odf_reference_exists(reference, names)
            ):
                raise ValueError
            if declared_xml is not None and node.tag == f"{_ODF_MANIFEST}file-entry":
                path = node.get(f"{_ODF_MANIFEST}full-path")
                media = node.get(f"{_ODF_MANIFEST}media-type", "")
                media_type = media.partition(";")[0].strip().casefold()
                if path in names and (
                    media_type in {"application/xml", "text/xml"}
                    or media_type.endswith("+xml")
                ):
                    declared_xml.add(path)
            node.clear()


def _without_svg_blips(docx: bytes) -> bytes:
    """Return the bounded DOCX with SVG blip extensions removed from Word parts."""

    output = io.BytesIO()
    changed = False
    with (
        zipfile.ZipFile(io.BytesIO(docx)) as source,
        zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as target,
    ):
        for member in source.infolist():
            content = source.read(member)
            if member.filename.startswith("word/") and member.filename.endswith(".xml"):
                content, count = _SVG_BLIP_EXTENSION.subn(b"", content)
                changed = changed or count > 0
            target.writestr(member, content)
    return output.getvalue() if changed else docx


def _is_svg_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo) -> bool:
    name = member.filename.casefold()
    if name.endswith(_SVG_SUFFIXES):
        return True
    if name.endswith((".xml", "/")) or name == "mimetype":
        return False
    with archive.open(member) as content:
        head = content.read(1024).lstrip(b"\xef\xbb\xbf \t\r\n")
    # Binary pictures may carry markup in metadata; only a markup member is SVG.
    return head.startswith(b"<") and b"<svg" in head.lower()


def _validate_odt(data: bytes, limits: PdfLimits) -> None:
    """Require one bounded, script-free text document with local references."""

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if (
                not members
                or len(members) > limits.max_docx_entries
                or members[0].filename != "mimetype"
                or members[0].compress_type != zipfile.ZIP_STORED
            ):
                raise ValueError
            names: set[str] = set()
            total_uncompressed = 0
            for member in members:
                if (
                    not _safe_docx_member(member, names, limits)
                    or member.filename.startswith(_ODF_SCRIPT_DIRECTORIES)
                    or _is_svg_member(archive, member)
                ):
                    raise ValueError
                total_uncompressed += member.file_size
                if total_uncompressed > limits.max_docx_total_uncompressed_bytes:
                    raise ValueError
                names.add(member.filename)
            if not names >= _REQUIRED_ODT_PARTS or (
                archive.read("mimetype") != _ODT_MIMETYPE
            ):
                raise ValueError
            declared_xml: set[str] = set()
            _check_odf_part(archive, _ODT_MANIFEST, names, declared_xml=declared_xml)
            for member in members:
                name = member.filename
                if name != _ODT_MANIFEST and (
                    name in declared_xml or name.casefold().endswith((".xml", ".rdf"))
                ):
                    _check_odf_part(archive, name, names)
    except (
        DefusedXmlException,
        OSError,
        ParseError,
        ValueError,
        zipfile.BadZipFile,
    ):
        _error(ConversionErrorCode.INVALID_ODT, "LibreOffice produced an invalid ODT.")


def _has_toc_field(docx: bytes) -> bool:
    """Recognize the field in the generated, already-bounded Word document."""
    has_toc = False
    try:
        with (
            zipfile.ZipFile(io.BytesIO(docx)) as archive,
            archive.open("word/document.xml") as document,
        ):
            for _, node in iterparse(document, forbid_dtd=True):
                if node.tag == f"{_WORD_NAMESPACE}instrText" and (
                    node.text or ""
                ).split()[:1] == ["TOC"]:
                    has_toc = True
                node.clear()
    except OSError, zipfile.BadZipFile, ParseError, DefusedXmlException:
        _error(ConversionErrorCode.INVALID_DOCX, "DOCX input is invalid.")
    return has_toc


def _private_uno_pipe(cleanup: ExitStack) -> str:
    # LibreOffice prefixes the supplied pipe name with this directory and, for
    # known accounts, the UID. Some builds chmod sockets for unknown accounts
    # to 0777. A private parent restricts access regardless of the socket mode.
    base = next((path for path in _UNO_PIPE_BASES if os.access(path, os.W_OK)), None)
    if base is None:
        _error(
            ConversionErrorCode.WORKSPACE_FAILURE, "The conversion workspace failed."
        )
    prefix = "OSL_PIPE_"
    with suppress(KeyError):
        prefix += f"{pwd.getpwuid(os.getuid()).pw_uid}_"
    try:
        directory = cleanup.enter_context(
            tempfile.TemporaryDirectory(prefix=f"{prefix}markweave_", dir=base)
        )
    except OSError:
        _error(
            ConversionErrorCode.WORKSPACE_FAILURE, "The conversion workspace failed."
        )
    return f"{Path(directory).name.removeprefix(prefix)}/uno"


def _process_group_exists(process_group: int) -> bool:
    try:
        os.killpg(process_group, 0)
    except ProcessLookupError:
        return False
    return True


def _terminate_group(process: subprocess.Popen[bytes], grace_seconds: float) -> None:
    process_group = process.pid
    try:
        os.killpg(process_group, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + grace_seconds
    while _process_group_exists(process_group):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if process.poll() is None:
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=remaining)
        else:
            time.sleep(min(0.01, remaining))
    if not _process_group_exists(process_group):
        return
    with suppress(ProcessLookupError):
        os.killpg(process_group, signal.SIGKILL)
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=grace_seconds)


def _read_pdf(path: Path, limit: int, kind: _ExportKind = _PDF) -> bytes:
    descriptor = -1
    chunks: list[bytes] = []
    size = 0
    try:
        descriptor = os.open(
            path,
            os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
        )
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size <= 0:
            raise OSError
        if metadata.st_size > limit:
            _error(kind.limit, f"{kind.label} output exceeds configured limits.")
        while size <= limit:
            chunk = os.read(descriptor, min(_READ_CHUNK_BYTES, limit + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except ConversionError:
        raise
    except OSError:
        _error(kind.invalid, f"LibreOffice produced an invalid {kind.label}.")
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if size > limit:
        _error(kind.limit, f"{kind.label} output exceeds configured limits.")
    if size != metadata.st_size:
        _error(kind.invalid, f"LibreOffice produced an invalid {kind.label}.")
    return b"".join(chunks)


@dataclass
class _PdfWalkState:
    limits: PdfLimits
    check_embedded_fonts: bool = False
    missing_embedded_font: bool = False
    structure_elements: set[int] = field(default_factory=set)
    seen_indirect: set[tuple[int, int, bool]] = field(default_factory=set)
    seen_direct: set[tuple[int, bool]] = field(default_factory=set)
    claimed_indirect: set[tuple[int, int]] = field(default_factory=set)
    claimed_direct: set[int] = field(default_factory=set)
    count: int = 0

    def claim(self) -> None:
        self.count += 1
        if self.count > self.limits.max_pdf_objects:
            _error(
                ConversionErrorCode.PDF_LIMIT_EXCEEDED,
                "PDF exceeds configured limits.",
            )


def _pdf_structure_elements(root: DictionaryObject, limits: PdfLimits) -> set[int]:
    """Identify structure elements through the catalog's structure tree child links."""
    state = _PdfWalkState(limits)
    resolved: dict[tuple[int, int], object] = {}

    def resolve(node: object, depth: int) -> tuple[object, int]:
        if isinstance(node, IndirectObject):
            depth += 1
        if depth > limits.max_pdf_object_depth:
            _error(
                ConversionErrorCode.PDF_LIMIT_EXCEEDED, "PDF exceeds configured limits."
            )
        if isinstance(node, IndirectObject):
            identity = (node.idnum, node.generation)
            if identity not in resolved:
                state.claim()
                resolved[identity] = node.get_object()
            return resolved[identity], depth
        return node, depth

    def visit(node: object, depth: int, *, tree_root: bool = False) -> None:
        node, depth = resolve(node, depth)
        if (
            not isinstance(node, (ArrayObject, DictionaryObject))
            or id(node) in state.claimed_direct
        ):
            return
        state.claim()
        state.claimed_direct.add(id(node))
        if isinstance(node, ArrayObject):
            if not tree_root:
                for child in node:
                    visit(child, depth + 1)
        elif tree_root:
            visit(node.get("/K"), depth + 1)
        else:
            kind, _ = resolve(node.get("/Type"), depth + 1)
            if isinstance(kind, NameObject) and kind == "/StructElem":
                state.structure_elements.add(id(node))
                visit(node.get("/K"), depth + 1)

    visit(root.get("/StructTreeRoot"), 0, tree_root=True)
    return state.structure_elements


def _font_is_embedded(font: DictionaryObject) -> bool:
    # Type 0 delegates to its descendant fonts. Type 3 contains its own glyphs.
    if font.get("/Subtype") in {"/Type0", "/Type3"}:
        return True
    descriptor = font.get("/FontDescriptor")
    if isinstance(descriptor, IndirectObject):
        descriptor = descriptor.get_object()
    return isinstance(descriptor, DictionaryObject) and any(
        key in descriptor and isinstance(descriptor[key], StreamObject)
        for key in ("/FontFile", "/FontFile2", "/FontFile3")
    )


def _walk_pdf_dictionary(
    value: DictionaryObject,
    state: _PdfWalkState,
    depth: int,
    *,
    action_context: bool = False,
) -> None:
    action_value = value.get("/S")
    action = (
        action_value.get_object()
        if isinstance(action_value, IndirectObject)
        else action_value
    )
    action_name = str(action) if action is not None else ""
    dictionary_type = str(value.get("/Type", ""))
    if (
        state.check_embedded_fonts
        and dictionary_type == "/Font"
        and not _font_is_embedded(value)
    ):
        state.missing_embedded_font = True
    is_action = action_context or dictionary_type == "/Action"
    is_structure_element = id(value) in state.structure_elements and not is_action
    # A structure element uses /S for a tag role, which can be a custom style name.
    if (not is_structure_element and action_name in _PROHIBITED_ACTIONS) or (
        is_action and action_name not in _SAFE_PDF_ACTIONS
    ):
        _error(
            ConversionErrorCode.INVALID_PDF,
            "LibreOffice produced an unsafe PDF.",
        )
    if is_action and action_name == "/URI":
        uri_value = value.get("/URI")
        uri = (
            uri_value.get_object()
            if isinstance(uri_value, IndirectObject)
            else uri_value
        )
        if not isinstance(uri, str) or not is_safe_external_link(uri):
            _error(
                ConversionErrorCode.INVALID_PDF,
                "LibreOffice produced an unsafe PDF.",
            )
    for key, child in value.items():
        name = str(key)
        if name in _PROHIBITED_PDF_KEYS:
            _error(
                ConversionErrorCode.INVALID_PDF,
                "LibreOffice produced an unsafe PDF.",
            )
        child_action_context = name == "/A" or (name == "/Next" and is_action)
        if name == "/A" and is_structure_element:
            attributes = child.get_object()
            child_action_context = (
                isinstance(attributes, DictionaryObject) and "/S" in attributes
            )
        _walk_pdf_object(
            child,
            state,
            depth + 1,
            action_context=child_action_context,
        )


def _walk_pdf_object(
    value: object,
    state: _PdfWalkState,
    depth: int,
    *,
    action_context: bool = False,
) -> None:
    if depth > state.limits.max_pdf_object_depth:
        _error(ConversionErrorCode.PDF_LIMIT_EXCEEDED, "PDF exceeds configured limits.")
    if isinstance(value, IndirectObject):
        identity = (value.idnum, value.generation)
        visit = (*identity, action_context)
        if visit in state.seen_indirect:
            return
        state.seen_indirect.add(visit)
        if identity not in state.claimed_indirect:
            state.claimed_indirect.add(identity)
            state.claim()
        _walk_pdf_object(
            value.get_object(), state, depth + 1, action_context=action_context
        )
        return
    if not isinstance(value, (DictionaryObject, ArrayObject)):
        return
    identity = id(value)
    visit = (identity, action_context)
    if visit in state.seen_direct:
        return
    state.seen_direct.add(visit)
    if identity not in state.claimed_direct:
        state.claimed_direct.add(identity)
        state.claim()
    if isinstance(value, DictionaryObject):
        _walk_pdf_dictionary(value, state, depth, action_context=action_context)
    else:
        for child in value:
            _walk_pdf_object(child, state, depth + 1, action_context=action_context)


def _has_pdfa_output_intent(root: DictionaryObject) -> bool:
    if "/OutputIntents" not in root or not isinstance(
        intents := root["/OutputIntents"], ArrayObject
    ):
        return False
    return any(
        isinstance(intent := reference.get_object(), DictionaryObject)
        and "/S" in intent
        and isinstance(purpose := intent["/S"], NameObject)
        and purpose == "/GTS_PDFA1"
        and "/DestOutputProfile" in intent
        and isinstance(intent["/DestOutputProfile"], StreamObject)
        for reference in intents
    )


def _has_profile(reader: PdfReader, profile: PdfProfile) -> bool:
    root = reader.root_object
    if profile is PdfProfile.TAGGED:
        mark = root.get("/MarkInfo")
        structure = root.get("/StructTreeRoot")
        if isinstance(mark, IndirectObject):
            mark = mark.get_object()
        if isinstance(structure, IndirectObject):
            structure = structure.get_object()
        marked = mark.get("/Marked") if isinstance(mark, DictionaryObject) else None
        if not (
            isinstance(marked, BooleanObject)
            and marked.value
            and isinstance(structure, DictionaryObject)
            and "/K" in structure
        ):
            return False
        children = structure["/K"]
        entries = children if isinstance(children, ArrayObject) else (children,)
        return any(
            isinstance(element := entry.get_object(), DictionaryObject)
            and isinstance(element.get("/S"), NameObject)
            for entry in entries
        )
    metadata = root.get("/Metadata")
    if isinstance(metadata, IndirectObject):
        metadata = metadata.get_object()
    if not isinstance(metadata, StreamObject) or not _has_pdfa_output_intent(root):
        return False
    try:
        xmp = fromstring(metadata.get_data(), forbid_dtd=True)
    except DefusedXmlException, NotImplementedError, ParseError:
        return False
    # XMP can express the identification fields as either RDF attributes or elements.
    return all(
        xmp.findtext(f".//{field}") == expected
        or any(element.get(field) == expected for element in xmp.iter())
        for field, expected in (
            (f"{_PDF_A_ID}part", "2"),
            (f"{_PDF_A_ID}conformance", "B"),
        )
    )


def _validate_pdf(
    data: bytes, limits: PdfLimits, profile: PdfProfile | None = None
) -> tuple[tuple[PdfPage, ...], bool | None]:
    if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
        _error(ConversionErrorCode.INVALID_PDF, "LibreOffice produced an invalid PDF.")
    stream_limit = limits.max_pdf_decoded_stream_bytes
    try:
        with apply_configuration(
            disable_legacy_handling=True,
            maximum_declared_stream_length=stream_limit,
            array_based_stream_maximum_output_length=stream_limit,
            image_maximum_buffer_size=stream_limit,
            jbig2_maximum_output_length=stream_limit,
            lzw_maximum_output_length=stream_limit,
            run_length_maximum_output_length=stream_limit,
            zlib_maximum_output_length=stream_limit,
            zlib_maximum_recovery_input_length=stream_limit,
        ):
            reader = PdfReader(io.BytesIO(data), strict=True)
            if reader.is_encrypted:
                _error(
                    ConversionErrorCode.INVALID_PDF,
                    "LibreOffice produced an encrypted PDF.",
                )
            state = _PdfWalkState(
                limits,
                check_embedded_fonts=profile is not None,
                structure_elements=_pdf_structure_elements(reader.root_object, limits),
            )
            _walk_pdf_object(reader.trailer, state, 0)
            if not reader.pages or len(reader.pages) > limits.max_pages:
                _error(
                    ConversionErrorCode.PDF_LIMIT_EXCEEDED,
                    "PDF exceeds configured limits.",
                )
            pages: list[PdfPage] = []
            for page in reader.pages:
                width = float(page.mediabox.width)
                height = float(page.mediabox.height)
                if not all(
                    math.isfinite(value) and value > 0 for value in (width, height)
                ):
                    _error(
                        ConversionErrorCode.INVALID_PDF,
                        "LibreOffice produced an invalid PDF.",
                    )
                pages.append(PdfPage(width, height))
            profile_applied = (
                not state.missing_embedded_font and _has_profile(reader, profile)
                if profile is not None
                else None
            )
    except ConversionError:
        raise
    except LimitReachedError:
        _error(ConversionErrorCode.PDF_LIMIT_EXCEEDED, "PDF exceeds configured limits.")
    except (
        AssertionError,
        AttributeError,
        LookupError,
        OSError,
        PyPdfError,
        RecursionError,
        TypeError,
        ValueError,
    ):
        _error(ConversionErrorCode.INVALID_PDF, "LibreOffice produced an invalid PDF.")
    return tuple(pages), profile_applied


class LibreOfficePdfConverter:
    """Convert trusted pipeline DOCX bytes to a validated PDF artifact."""

    def __init__(
        self,
        config: LibreOfficeConfig,
        limits: PdfLimits,
        host_environment: Mapping[str, str],
    ) -> None:
        self._config = config
        self._limits = limits
        self._host_environment = dict(host_environment)

    def convert(
        self,
        docx: bytes,
        traceability: PdfTraceabilityContext,
        cancellation_requested: Callable[[], bool] | None = None,
        *,
        deadline_monotonic: float | None = None,
        large_archive_confirmed: bool = False,
    ) -> PdfArtifact:
        """Export and validate the PDF, with a bounded fallback for optional profiles."""

        cancelled = cancellation_requested or (lambda: False)
        if type(docx) is not bytes or not docx:
            _error(ConversionErrorCode.INVALID_DOCX, "DOCX input is invalid.")
        limits = self._limits.for_confirmed_archive(large_archive_confirmed)
        if len(docx) > limits.max_docx_bytes:
            _error(
                ConversionErrorCode.PDF_LIMIT_EXCEEDED,
                "DOCX input exceeds configured limits.",
            )
        if not _safe_docx(docx, limits):
            _error(ConversionErrorCode.INVALID_DOCX, "DOCX input is invalid.")
        if self._cancelled(cancelled):
            self._cancelled_error()
        try:
            temporary = tempfile.TemporaryDirectory(
                prefix="md-converter-pdf-", dir=self._config.workspace_root
            )
        except OSError:
            self._workspace_error()
        try:
            result = self._convert_in_workspace(
                Path(temporary.name),
                docx,
                traceability,
                cancelled,
                deadline_monotonic=deadline_monotonic,
            )
        except Exception:
            try:
                temporary.cleanup()
            except OSError:
                self._workspace_error()
            raise
        try:
            temporary.cleanup()
        except OSError:
            self._workspace_error()
        return result

    @property
    def version(self) -> str:
        """Return the LibreOffice version recorded in traceability metadata."""

        return self._config.version

    def convert_odt(  # noqa: PLR0913 - explicit export bounds
        self,
        docx: bytes,
        cancellation_requested: Callable[[], bool] | None = None,
        *,
        deadline_monotonic: float | None = None,
        large_archive_confirmed: bool = False,
        populate_indexes: bool = False,
        warnings: list[str] | None = None,
    ) -> bytes:
        """Export the pipeline DOCX, with its template styles, as validated ODT."""

        cancelled = cancellation_requested or (lambda: False)
        if type(docx) is not bytes or not docx:
            _error(ConversionErrorCode.INVALID_DOCX, "DOCX input is invalid.")
        limits = self._limits.for_confirmed_archive(large_archive_confirmed)
        if len(docx) > limits.max_docx_bytes:
            _error(
                ConversionErrorCode.ODT_LIMIT_EXCEEDED,
                "DOCX input exceeds configured limits.",
            )
        if not _safe_docx(docx, limits):
            _error(ConversionErrorCode.INVALID_DOCX, "DOCX input is invalid.")
        if self._cancelled(cancelled, _ODT):
            self._cancelled_error(_ODT)
        try:
            temporary = tempfile.TemporaryDirectory(
                prefix="md-converter-odt-", dir=self._config.workspace_root
            )
        except OSError:
            self._workspace_error()
        try:
            source = _without_svg_blips(docx)
            odt = self._convert_odt_in_workspace(
                Path(temporary.name),
                source,
                cancelled,
                limits,
                deadline_monotonic=deadline_monotonic,
                populate_indexes=populate_indexes,
            )
        except Exception:
            try:
                temporary.cleanup()
            except OSError:
                self._workspace_error()
            raise
        try:
            temporary.cleanup()
        except OSError:
            self._workspace_error()
        if source is not docx and warnings is not None:
            warnings.append(ODT_SVG_FALLBACK_WARNING)
        return odt

    def _convert_odt_in_workspace(  # noqa: PLR0913 - explicit export bounds
        self,
        workspace: Path,
        docx: bytes,
        cancelled: Callable[[], bool],
        limits: PdfLimits,
        *,
        deadline_monotonic: float | None,
        populate_indexes: bool,
    ) -> bytes:
        output = workspace / "output"
        try:
            for directory in ("home", "tmp", "cache", "config", "data", "profile"):
                (workspace / directory).mkdir(mode=0o700)
            output.mkdir(mode=0o700)
            (workspace / "source.docx").write_bytes(docx)
        except OSError:
            self._workspace_error()
        with ExitStack() as cleanup:
            if populate_indexes:
                # Save the populated Writer indexes, like the PDF export does.
                arguments = [*self._index_arguments(docx, cleanup), "--prepare-odt"]
                result = workspace / "source.odt"
            else:
                arguments = self._cli_arguments(
                    workspace,
                    workspace / "source.docx",
                    output,
                    export_filter=_ODT_EXPORT_FILTER,
                )
                result = output / "source.odt"
            self._run_export(arguments, workspace, cancelled, deadline_monotonic, _ODT)
        odt = _read_pdf(result, limits.max_docx_bytes, _ODT)
        _validate_odt(odt, limits)
        return odt

    @staticmethod
    def _cancelled(probe: Callable[[], bool], kind: _ExportKind = _PDF) -> bool:
        try:
            result = probe()
        except Exception:
            _error(kind.failure, f"{kind.label} cancellation probe failed.")
        if type(result) is not bool:
            _error(kind.failure, f"{kind.label} cancellation probe failed.")
        return result

    @staticmethod
    def _cancelled_error(kind: _ExportKind = _PDF) -> None:
        _error(kind.cancelled, f"{kind.label} conversion was cancelled.")

    @staticmethod
    def _workspace_error() -> None:
        _error(
            ConversionErrorCode.WORKSPACE_FAILURE,
            "The conversion workspace failed.",
        )

    def _convert_in_workspace(
        self,
        workspace: Path,
        docx: bytes,
        traceability: PdfTraceabilityContext,
        cancelled: Callable[[], bool],
        *,
        deadline_monotonic: float | None,
    ) -> PdfArtifact:
        try:
            for directory in (
                "home",
                "tmp",
                "cache",
                "config",
                "data",
                "output",
                "profile",
            ):
                (workspace / directory).mkdir(mode=0o700)
            source = workspace / "source.docx"
            source.write_bytes(docx)
        except OSError:
            self._workspace_error()
        options = traceability.document_options
        requested = options.pdf_profile if options is not None else None
        if requested is None or requested is PdfProfile.STANDARD:
            pdf, pages = self._standard_pdf(
                workspace, docx, options, cancelled, deadline_monotonic
            )
            profile_applied = None
            warnings = ()
        else:
            pdf, pages, profile_applied = self._try_profile_export(
                workspace,
                docx,
                options,
                requested,
                cancelled=cancelled,
                deadline_monotonic=deadline_monotonic,
            )
            warnings = (
                ()
                if profile_applied
                else (
                    f"[pdf_profile_unavailable] PDF export could not meet the {requested} profile.",
                )
            )
        manifest = PdfTraceabilityManifest(
            schema_version=4
            if profile_applied is not None
            else (3 if options is not None else 2),
            application_version=traceability.application_version,
            conversion_contract_version=traceability.conversion_contract_version,
            template_mode=traceability.template_mode,
            template_id=traceability.template_id,
            template_version=traceability.template_version,
            template_sha256=traceability.template_sha256,
            source_docx_sha256=hashlib.sha256(docx).hexdigest(),
            output_pdf_sha256=hashlib.sha256(pdf).hexdigest(),
            output_pdf_bytes=len(pdf),
            pages=pages,
            pandoc_version=traceability.pandoc_version,
            pandoc_reader=traceability.pandoc_reader,
            mermaid_version=traceability.mermaid_version,
            chromium_version=traceability.chromium_version,
            libreoffice_version=self._config.version,
            font_manifest_sha256=traceability.font_manifest_sha256,
            export_filter=_PDF_EXPORT_FILTER,
            output_format=_OUTPUT_FORMAT,
            document_options=options,
            pdf_profile_applied=profile_applied,
        )
        return PdfArtifact(pdf, manifest, warnings)

    def _try_profile_export(  # noqa: PLR0913 - explicit profile and execution bounds
        self,
        workspace: Path,
        docx: bytes,
        options: DocumentOptions | None,
        profile: PdfProfile,
        *,
        cancelled: Callable[[], bool],
        deadline_monotonic: float | None,
    ) -> tuple[bytes, tuple[PdfPage, ...], bool]:
        export_deadline = time.monotonic() + self._config.timeout_seconds
        if deadline_monotonic is not None:
            export_deadline = min(export_deadline, deadline_monotonic)
        output = workspace / "profile-output"
        try:
            output.mkdir(mode=0o700)
        except OSError:
            self._workspace_error()
        try:
            profile_source = workspace / "source.docx"
            if options is not None and options.toc:
                # Save the populated Writer indexes before applying the CLI PDF filter.
                with ExitStack() as cleanup:
                    self._run_export(
                        [*self._index_arguments(docx, cleanup), "--prepare-odt"],
                        workspace,
                        cancelled,
                        export_deadline,
                    )
                profile_source = workspace / "source.odt"
            arguments = self._cli_arguments(workspace, profile_source, output, profile)
            self._run_export(arguments, workspace, cancelled, export_deadline)
            pdf = _read_pdf(output / "source.pdf", self._limits.max_pdf_bytes)
            pages, applied = _validate_pdf(pdf, self._limits, profile)
        except ConversionError as error:
            if not isinstance(error, _EngineExportError) and error.code not in {
                ConversionErrorCode.INVALID_PDF,
                ConversionErrorCode.PDF_LIMIT_EXCEEDED,
            }:
                raise
            if self._cancelled(cancelled):
                self._cancelled_error()
            pdf, pages = self._standard_pdf(
                workspace, docx, options, cancelled, export_deadline
            )
            return pdf, pages, False
        return pdf, pages, bool(applied)

    def _standard_pdf(
        self,
        workspace: Path,
        docx: bytes,
        options: DocumentOptions | None,
        cancelled: Callable[[], bool],
        deadline_monotonic: float | None,
    ) -> tuple[bytes, tuple[PdfPage, ...]]:
        output = workspace / "output"
        with ExitStack() as cleanup:
            arguments = (
                self._index_arguments(docx, cleanup)
                if options is not None and options.toc
                else self._cli_arguments(workspace, workspace / "source.docx", output)
            )
            self._run_export(arguments, workspace, cancelled, deadline_monotonic)
        pdf = _read_pdf(output / "source.pdf", self._limits.max_pdf_bytes)
        pages, _applied = _validate_pdf(pdf, self._limits)
        return pdf, pages

    def _run_export(
        self,
        arguments: list[str],
        workspace: Path,
        cancelled: Callable[[], bool],
        deadline_monotonic: float | None,
        kind: _ExportKind = _PDF,
    ) -> None:
        process = self._start(arguments, workspace)
        self._wait(process, cancelled, deadline_monotonic=deadline_monotonic, kind=kind)
        if self._cancelled(cancelled, kind):
            self._cancelled_error(kind)

    def _index_arguments(self, docx: bytes, cleanup: ExitStack) -> list[str]:
        if not _has_toc_field(docx):
            _error(
                ConversionErrorCode.INVALID_DOCX,
                "DOCX table of contents field is missing.",
            )
        executable = shutil.which(
            self._config.executable, path=self._host_environment.get("PATH")
        )
        if executable is None:
            _error(
                ConversionErrorCode.LIBREOFFICE_UNAVAILABLE,
                "LibreOffice is unavailable.",
            )
        soffice = Path(executable).resolve()
        bundled_python = soffice.with_name("python")
        uno_python = (
            str(bundled_python) if bundled_python.is_file() else "/usr/bin/python3"
        )
        return [
            uno_python,
            str(_INDEX_EXPORT_SCRIPT),
            str(soffice),
            _private_uno_pipe(cleanup),
        ]

    def _cli_arguments(
        self,
        workspace: Path,
        source: Path,
        output: Path,
        profile: PdfProfile | None = None,
        *,
        export_filter: str = _PDF_EXPORT_FILTER,
    ) -> list[str]:
        installation = workspace / "profile"
        if profile is not None:
            installation = workspace / "profile-export"
            properties = {
                **_PROFILE_FILTER_OPTIONS[profile],
                "EmbedStandardFonts": {"type": "boolean", "value": "true"},
            }
            export_filter += ":" + json.dumps(properties, separators=(",", ":"))
        return [
            self._config.executable,
            "--headless",
            "--nologo",
            "--nodefault",
            "--nofirststartwizard",
            f"-env:UserInstallation={installation.as_uri()}",
            "--convert-to",
            export_filter,
            "--outdir",
            str(output),
            str(source),
        ]

    def _start(self, arguments: list[str], workspace: Path) -> subprocess.Popen[bytes]:
        try:
            return subprocess.Popen(  # noqa: S603 - fixed shell-free arguments
                isolated_engine_command(arguments),
                cwd=workspace,
                env=_environment(workspace, self._host_environment),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
                start_new_session=True,
                close_fds=True,
            )
        except OSError:
            _error(
                ConversionErrorCode.LIBREOFFICE_UNAVAILABLE,
                "LibreOffice is unavailable.",
            )

    def _wait(
        self,
        process: subprocess.Popen[bytes],
        cancelled: Callable[[], bool],
        *,
        deadline_monotonic: float | None,
        kind: _ExportKind = _PDF,
    ) -> None:
        deadline = time.monotonic() + self._config.timeout_seconds
        if deadline_monotonic is not None:
            deadline = min(deadline, deadline_monotonic)
        while True:
            try:
                cancellation_requested = self._cancelled(cancelled, kind)
            except ConversionError:
                _terminate_group(process, self._config.termination_grace_seconds)
                raise
            if cancellation_requested:
                _terminate_group(process, self._config.termination_grace_seconds)
                self._cancelled_error(kind)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _terminate_group(process, self._config.termination_grace_seconds)
                _error(kind.timeout, f"{kind.label} conversion timed out.")
            try:
                return_code = process.wait(
                    timeout=min(self._config.cancellation_poll_seconds, remaining)
                )
            except subprocess.TimeoutExpired:
                continue
            _terminate_group(process, self._config.termination_grace_seconds)
            if return_code == ENGINE_UNAVAILABLE_EXIT_STATUS:
                _error(
                    ConversionErrorCode.LIBREOFFICE_UNAVAILABLE,
                    "LibreOffice is unavailable.",
                )
            if return_code != 0:
                raise _EngineExportError(
                    kind.failure, f"LibreOffice {kind.label} conversion failed."
                )
            return
