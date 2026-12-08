"""Serverless local conversion through the service's document pipeline (D1).

The operator's own local file is converted without the HTTP API, an account,
persistence, or malware scanning. Input validation, archive and image handling,
Mermaid rendering, Pandoc, LibreOffice, and the editable PowerPoint presentation
pipeline (D22) are the exact service adapters, composed with the same
``MARKWEAVE_*`` limits by ``build_document_engines``.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from markweave.conversion.archive import ApprovedDocument, prepare_archive
from markweave.conversion.document_options import (
    DEFAULT_DOCUMENT_OPTIONS,
    DocumentOptions,
)
from markweave.conversion.engine_versions import (
    EngineObservation,
    EngineProbeConfig,
    EngineProbeError,
    EngineVersionProbe,
    EngineVersionStatus,
    engine_display_name,
)
from markweave.conversion.errors import validation_error
from markweave.conversion.html_output import HTML_TEMPLATE_WARNING
from markweave.conversion.html_policy import sanitize_html
from markweave.conversion.image_references import image_destinations
from markweave.conversion.libreoffice import PdfTraceabilityContext
from markweave.conversion.local_settings import LocalConversionSettings
from markweave.conversion.markdown_blockquote import blockquote_limits
from markweave.conversion.markdown_footnotes import footnote_expansion_limit
from markweave.conversion.mermaid import contains_mermaid
from markweave.conversion.processor import (
    CONVERSION_CONTRACT_VERSION,
    DocumentEngines,
    build_document_engines,
)
from markweave.conversion.service import DocxConversionService
from markweave.conversion.source_format import INVALID_ENCODING, decode_markdown
from markweave.conversion.validation import PANDOC_READER, validate_markdown
from markweave.jobs.models import SourceKind
from markweave.presentations.models import PresentationOptions
from markweave.presentations.preparation import PresentationPlan, presentation_images
from markweave.templates.errors import TemplateValidationError
from markweave.templates.models import TemplateKind
from markweave.templates.runtime import template_limits
from markweave.templates.validation import (
    APPROVED_FONT_POLICY,
    TemplateFontDeclaration,
    ValidatedTemplate,
    validate_template,
)
from markweave.version import VERSION

LOCAL_MANIFEST_SCHEMA_VERSION = 1
_ZIP_SIGNATURES = frozenset({b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"})
_NOT_USED = "not-used"


class LocalOutput(StrEnum):
    """Document formats the local command can publish."""

    DOCX = "docx"
    PDF = "pdf"
    HTML = "html"
    ODT = "odt"
    PPTX = "pptx"


_DOCUMENT_OUTPUTS = frozenset(set(LocalOutput) - {LocalOutput.PPTX})
WORD_TEMPLATE_FOR_PPTX = (
    "A Word (.docx) template cannot style PPTX output. Use a PowerPoint (.pptx) "
    "reference template for --to pptx, or convert PPTX in a separate run without "
    "the Word template."
)
POWERPOINT_TEMPLATE_FOR_DOCUMENTS = (
    "A PowerPoint (.pptx) template styles only PPTX output. Request --to pptx "
    "alone, or use a Word (.docx) template for docx, pdf, html, and odt outputs."
)


class LocalConversionError(RuntimeError):
    """A safe local failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class LocalConversionRequest:
    """One operator-owned source, optional reference template, and requested outputs.

    A Word template styles the document outputs; a PowerPoint template styles a
    PPTX-only request. ``presentation_options`` applies only to PPTX output.
    """

    source: bytes
    source_kind: SourceKind
    outputs: frozenset[LocalOutput]
    template: bytes | None = None
    require_pinned: bool = False
    allow_large_archive: bool = False
    document_options: DocumentOptions | None = None
    strict: bool = False
    presentation_options: PresentationOptions | None = None

    def __post_init__(self) -> None:
        if not self.outputs or not self.outputs <= set(LocalOutput):
            raise ValueError("At least one supported local output is required")
        if (
            self.presentation_options is not None
            and LocalOutput.PPTX not in self.outputs
        ):
            raise ValueError("Presentation options require PPTX output")
        if self.document_options is not None and not self.outputs & _DOCUMENT_OUTPUTS:
            raise ValueError("Document options require a document output")


@dataclass(frozen=True, slots=True)
class LocalConversionResult:
    """Validated document bytes and their content-free traceability manifest."""

    outputs: dict[LocalOutput, bytes]
    manifest: bytes
    engines: tuple[EngineObservation, ...]
    warnings: tuple[str, ...] = field(default=())

    @property
    def pinned(self) -> bool:
        return all(engine.pinned for engine in self.engines)


class EngineProbe(Protocol):
    """Port observing one required engine's version."""

    def observe(
        self,
        name: str,
        executable: str,
        *,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
    ) -> EngineObservation: ...


class LocalConverter:
    """Run one local conversion with explicit deadline and cancellation probes."""

    def __init__(
        self,
        settings: LocalConversionSettings,
        environment: Mapping[str, str] | None = None,
        *,
        probe: EngineProbe | None = None,
    ) -> None:
        self._settings = settings
        self._environment = dict(os.environ if environment is None else environment)
        self._probe: EngineProbe = probe or EngineVersionProbe(
            EngineProbeConfig(
                settings.template_engine_timeout_seconds,
                settings.template_engine_termination_grace_seconds,
                settings.conversion_pdf_cancellation_poll_seconds,
                settings.template_engine_workspace_root,
            ),
            self._environment,
        )

    def convert(
        self,
        request: LocalConversionRequest,
        *,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
    ) -> LocalConversionResult:
        """Validate, probe required engines, convert, and build the manifest."""

        cancelled = cancellation_requested or (lambda: False)
        with (
            blockquote_limits(
                self._settings.conversion_blockquote_max_line_visits,
                self._settings.conversion_blockquote_timeout_seconds,
                reuse_existing=True,
            ),
            footnote_expansion_limit(self._settings.footnote_expansion_max_bytes),
        ):
            return self._convert(
                request, deadline_monotonic=deadline_monotonic, cancelled=cancelled
            )

    def _convert(
        self,
        request: LocalConversionRequest,
        *,
        deadline_monotonic: float | None,
        cancelled: Callable[[], bool],
    ) -> LocalConversionResult:
        self._checkpoint(deadline_monotonic, cancelled)
        validated_template = self._validate_template(request.template, request.outputs)
        template_sha256 = validated_template.sha256 if validated_template else None
        reference = (
            validated_template.engine_content
            if validated_template is not None
            and validated_template.engine_content is not None
            else request.template
        )
        options = (
            {
                "document_options": request.document_options.resolve(
                    DEFAULT_DOCUMENT_OPTIONS
                )
            }
            if request.document_options is not None
            else {}
        )
        pdf_requested = LocalOutput.PDF in request.outputs
        odt_requested = LocalOutput.ODT in request.outputs
        font_manifest_sha256 = self._font_manifest_sha256() if pdf_requested else ""
        engines = self._observe(
            ("pandoc", "libreoffice")
            if pdf_requested or odt_requested
            else ("pandoc",),
            deadline_monotonic=deadline_monotonic,
            cancelled=cancelled,
        )
        pipeline = build_document_engines(
            self._settings,
            libreoffice_version=_version(engines, "libreoffice"),
            environment=self._environment,
        )
        document, input_warnings, plan, mermaid = self._prepare_sources(
            request,
            pipeline,
            deadline_monotonic=deadline_monotonic,
            cancelled=cancelled,
        )
        if mermaid:
            engines += self._observe(
                ("mermaid-cli", "chromium"),
                deadline_monotonic=deadline_monotonic,
                cancelled=cancelled,
            )
        warnings = [_pin_warning(engine) for engine in engines if not engine.pinned]
        if request.require_pinned and warnings:
            raise LocalConversionError("engine_version_unpinned", warnings[0])
        warnings.extend(input_warnings)
        if validated_template is not None:
            warnings.extend(validated_template.warnings)
        self._checkpoint(deadline_monotonic, cancelled)
        conversion_warnings: list[str] = []
        outputs: dict[LocalOutput, bytes] = {}
        docx = b""
        if request.outputs - {LocalOutput.HTML, LocalOutput.PPTX}:
            docx = _convert_document(
                pipeline.docx,
                request,
                document,
                reference,
                options,
                deadline_monotonic=deadline_monotonic,
                cancelled=cancelled,
                warnings=conversion_warnings,
            )
            self._checkpoint(deadline_monotonic, cancelled)
        if LocalOutput.DOCX in request.outputs:
            outputs[LocalOutput.DOCX] = docx
        if LocalOutput.HTML in request.outputs:
            # Word reference documents do not style HTML; document options do.
            html_warnings = [HTML_TEMPLATE_WARNING] if request.template else []
            outputs[LocalOutput.HTML] = _convert_document(
                pipeline.html,
                request,
                document,
                None,
                options,
                deadline_monotonic=deadline_monotonic,
                cancelled=cancelled,
                warnings=html_warnings,
            )
            self._checkpoint(deadline_monotonic, cancelled)
            # A shared source reports its warnings from both writers; keep one.
            conversion_warnings.extend(
                warning
                for warning in html_warnings
                if warning not in conversion_warnings
            )
        large_archive_confirmed = (
            request.source_kind is SourceKind.ARCHIVE and request.allow_large_archive
        )
        if odt_requested:
            resolved = options.get("document_options")
            outputs[LocalOutput.ODT] = pipeline.pdf.convert_odt(
                docx,
                cancelled,
                deadline_monotonic=deadline_monotonic,
                large_archive_confirmed=large_archive_confirmed,
                populate_indexes=resolved is not None and bool(resolved.toc),
                warnings=conversion_warnings,
            )
            self._checkpoint(deadline_monotonic, cancelled)
        pdf_manifest: dict[str, Any] | None = None
        if pdf_requested:
            artifact = pipeline.pdf.convert(
                docx,
                PdfTraceabilityContext(
                    application_version=VERSION,
                    conversion_contract_version=CONVERSION_CONTRACT_VERSION,
                    template_id=None,
                    template_version=None,
                    template_sha256=template_sha256,
                    pandoc_version=_version(engines, "pandoc"),
                    pandoc_reader=PANDOC_READER,
                    mermaid_version=_version(engines, "mermaid-cli"),
                    chromium_version=_version(engines, "chromium"),
                    font_manifest_sha256=font_manifest_sha256,
                    document_options=options.get("document_options"),
                    template_mode=(
                        "local-file"
                        if template_sha256 is not None
                        else "pandoc-default"
                    ),
                ),
                cancelled,
                deadline_monotonic=deadline_monotonic,
                large_archive_confirmed=large_archive_confirmed,
            )
            self._checkpoint(deadline_monotonic, cancelled)
            conversion_warnings.extend(artifact.warnings)
            outputs[LocalOutput.PDF] = artifact.pdf
            pdf_manifest = json.loads(artifact.manifest.canonical_json())
        if plan is not None:
            outputs[LocalOutput.PPTX] = self._render_presentation(
                pipeline,
                plan,
                reference,
                deadline_monotonic=deadline_monotonic,
                cancelled=cancelled,
                # A combined run reports source warnings from both pipelines once.
                reported=(*warnings, *conversion_warnings),
                warnings=conversion_warnings,
            )
        manifest = _manifest(
            request,
            template=validated_template,
            engines=engines,
            outputs=outputs,
            pdf_manifest=pdf_manifest,
            plan=plan,
        )
        return LocalConversionResult(
            outputs, manifest, engines, (*warnings, *conversion_warnings)
        )

    def _render_presentation(  # noqa: PLR0913 - one explicit pipeline call
        self,
        pipeline: DocumentEngines,
        plan: PresentationPlan,
        reference: bytes | None,
        *,
        deadline_monotonic: float | None,
        cancelled: Callable[[], bool],
        reported: tuple[str, ...],
        warnings: list[str],
    ) -> bytes:
        presentation_warnings = list(plan.warnings)
        content = pipeline.presentations.render(
            plan,
            reference,
            cancelled=cancelled,
            deadline_monotonic=deadline_monotonic,
            warnings=presentation_warnings,
        )
        self._checkpoint(deadline_monotonic, cancelled)
        warnings.extend(
            warning
            for warning in dict.fromkeys(presentation_warnings)
            if warning not in reported
        )
        return content

    def _validate_template(
        self, template: bytes | None, outputs: frozenset[LocalOutput]
    ) -> ValidatedTemplate | None:
        if template is None:
            return None
        try:
            validated = validate_template(
                template,
                TemplateFontDeclaration(()),
                template_limits(self._settings),
                APPROVED_FONT_POLICY,
            )
        except TemplateValidationError as error:
            raise LocalConversionError(
                f"template_{error.code.value}",
                str(error),
            ) from None
        if validated.kind is TemplateKind.PPTX:
            if outputs != {LocalOutput.PPTX}:
                raise LocalConversionError(
                    "template_type_invalid", POWERPOINT_TEMPLATE_FOR_DOCUMENTS
                )
            return validated
        if validated.kind is not TemplateKind.DOCX:
            raise LocalConversionError(
                "template_invalid_package",
                "The template must be a Word or PowerPoint document.",
            )
        if LocalOutput.PPTX in outputs:
            raise LocalConversionError("template_type_invalid", WORD_TEMPLATE_FOR_PPTX)
        return validated

    def _prepare_sources(
        self,
        request: LocalConversionRequest,
        pipeline: DocumentEngines,
        *,
        deadline_monotonic: float | None,
        cancelled: Callable[[], bool],
    ) -> tuple[ApprovedDocument | None, tuple[str, ...], PresentationPlan | None, bool]:
        """Validate the source once per requested pipeline and detect Mermaid."""
        self._check_source(request, pipeline)
        markdown, document, input_warnings = (
            self._prepare_source(request, pipeline)
            if request.outputs & _DOCUMENT_OUTPUTS
            else ("", None, ())
        )
        if LocalOutput.PPTX in request.outputs and request.outputs & _DOCUMENT_OUTPUTS:
            self._checkpoint(deadline_monotonic, cancelled)
        plan = _plan_presentation(request, pipeline)
        mermaid = contains_mermaid(markdown) or (
            plan is not None and contains_mermaid(plan.document.markdown)
        )
        return document, input_warnings, plan, mermaid

    def _check_source(
        self, request: LocalConversionRequest, pipeline: DocumentEngines
    ) -> None:
        """Apply the shared size and container checks before any pipeline reads it."""
        source = request.source
        if not source:
            raise LocalConversionError(
                "source_empty", "The conversion source is empty."
            )
        limits = pipeline.archive_limits.for_confirmed_archive(
            request.allow_large_archive
        )
        if len(source) > limits.max_archive_bytes:
            raise LocalConversionError(
                "source_too_large",
                "The conversion source exceeds the configured upload limit.",
            )
        is_zip = source[:4] in _ZIP_SIGNATURES
        if request.source_kind is SourceKind.ARCHIVE and not is_zip:
            raise validation_error("Document archive is invalid.")
        if request.source_kind is SourceKind.MARKDOWN and is_zip:
            raise validation_error("Markdown input is invalid.")

    def _prepare_source(
        self, request: LocalConversionRequest, pipeline: DocumentEngines
    ) -> tuple[str, ApprovedDocument | None, tuple[str, ...]]:
        source = request.source
        limits = pipeline.archive_limits.for_confirmed_archive(
            request.allow_large_archive
        )
        if request.source_kind is SourceKind.ARCHIVE:
            document = prepare_archive(
                source,
                limits,
                pipeline.image_limits,
                raster_policy=self._settings.conversion_image_oversize_policy,
                discover_images=_shared_images(request) or image_destinations,
            )
            # Detect Mermaid in the same source the renderer will receive, without
            # decoding archive resources again before the conversion service runs.
            markdown, _ = sanitize_html(
                document.markdown, policy=self._settings.conversion_html_policy
            )
            return markdown, document, ()
        try:
            markdown = decode_markdown(source)
        except UnicodeError:
            raise validation_error(INVALID_ENCODING) from None
        approved = validate_markdown(
            markdown,
            html_policy=self._settings.conversion_html_policy,
            strict=request.strict,
        )
        # The converter reprocesses the original text so warning and Mermaid
        # locations refer to the source file, including lines removed by HTML conversion.
        return approved.text, None, ()

    def _font_manifest_sha256(self) -> str:
        path = self._settings.conversion_font_manifest_path
        if path is None:
            raise LocalConversionError(
                "font_manifest_required",
                "PDF output requires MARKWEAVE_CONVERSION_FONT_MANIFEST_PATH.",
            )
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            raise LocalConversionError(
                "font_manifest_unavailable",
                "The conversion font manifest is unavailable.",
            ) from None

    def _observe(
        self,
        required: tuple[str, ...],
        *,
        deadline_monotonic: float | None,
        cancelled: Callable[[], bool],
    ) -> tuple[EngineObservation, ...]:
        settings = self._settings
        executables = {
            "pandoc": settings.template_pandoc_executable,
            "libreoffice": settings.template_libreoffice_executable,
            "mermaid-cli": settings.conversion_mermaid_executable,
            "chromium": settings.conversion_chromium_executable,
        }
        observations: list[EngineObservation] = []
        for name in required:
            try:
                observations.append(
                    self._probe.observe(
                        name,
                        executables[name],
                        deadline_monotonic=deadline_monotonic,
                        cancellation_requested=cancelled,
                    )
                )
            except EngineProbeError as error:
                raise _probe_error(error) from None
        return tuple(observations)

    @staticmethod
    def _checkpoint(
        deadline_monotonic: float | None, cancelled: Callable[[], bool]
    ) -> None:
        if cancelled():
            raise LocalConversionError(
                "conversion_cancelled", "The local conversion was cancelled."
            )
        if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
            raise LocalConversionError(
                "conversion_timeout", "The local conversion timed out."
            )


def _shared_images(
    request: LocalConversionRequest,
) -> Callable[[str], tuple[str, ...]] | None:
    """Keep every image either pipeline reads when one source feeds both.

    Each pipeline then accepts the same archive images, so neither reports an
    image only the other one reads as unused.
    """
    if LocalOutput.PPTX not in request.outputs or not (
        request.outputs & _DOCUMENT_OUTPUTS
    ):
        return None
    dialect = (request.presentation_options or PresentationOptions()).dialect

    def discover(markdown: str) -> tuple[str, ...]:
        return (*image_destinations(markdown), *presentation_images(markdown, dialect))

    return discover


def _plan_presentation(
    request: LocalConversionRequest, pipeline: DocumentEngines
) -> PresentationPlan | None:
    """Apply the service's presentation input, Marp, and slide policy (D22)."""
    if LocalOutput.PPTX not in request.outputs:
        return None
    return pipeline.presentations.plan(
        request.source,
        request.presentation_options or PresentationOptions(),
        archive=request.source_kind is SourceKind.ARCHIVE,
        large_archive_confirmed=request.allow_large_archive,
        strict=request.strict,
        discover_images=_shared_images(request),
    )


def _convert_document(  # noqa: PLR0913 - one explicit pipeline call
    service: DocxConversionService,
    request: LocalConversionRequest,
    document: ApprovedDocument | None,
    reference: bytes | None,
    options: Mapping[str, DocumentOptions],
    *,
    deadline_monotonic: float | None,
    cancelled: Callable[[], bool],
    warnings: list[str],
) -> bytes:
    if document is None:
        return service.convert(
            decode_markdown(request.source),
            reference,
            **options,
            deadline_monotonic=deadline_monotonic,
            cancellation_requested=cancelled,
            warnings=warnings,
            strict=request.strict,
        )
    return service.convert_document(
        document,
        reference,
        **options,
        deadline_monotonic=deadline_monotonic,
        cancellation_requested=cancelled,
        warnings=warnings,
        strict=request.strict,
    )


def _version(engines: tuple[EngineObservation, ...], name: str) -> str:
    """Return safe traceability metadata for one engine, used or not."""

    for engine in engines:
        if engine.name == name:
            return engine.actual_version or "unknown"
    return _NOT_USED


def _probe_error(error: EngineProbeError) -> LocalConversionError:
    display = engine_display_name(error.name)
    if error.reason == "cancelled":
        return LocalConversionError(
            "conversion_cancelled", "The local conversion was cancelled."
        )
    if error.reason == "timeout":
        return LocalConversionError(
            "engine_probe_timeout", f"The {display} version check timed out."
        )
    return LocalConversionError(
        "engine_missing",
        f"The required {display} engine is missing or cannot run.",
    )


def _pin_warning(engine: EngineObservation) -> str:
    display = engine_display_name(engine.name)
    if engine.status is EngineVersionStatus.UNKNOWN:
        return (
            f"The {display} version could not be determined; the approved pin is "
            f"{engine.approved_version}."
        )
    return (
        f"{display} {engine.actual_version} differs from the approved pin "
        f"{engine.approved_version}."
    )


def _manifest(  # noqa: PLR0913 - one explicit content-free record
    request: LocalConversionRequest,
    *,
    template: ValidatedTemplate | None,
    engines: tuple[EngineObservation, ...],
    outputs: dict[LocalOutput, bytes],
    pdf_manifest: dict[str, Any] | None,
    plan: PresentationPlan | None,
) -> bytes:
    """Serialize content-free reproduction metadata without paths or timestamps."""

    payload: dict[str, Any] = {
        "schema_version": LOCAL_MANIFEST_SCHEMA_VERSION,
        "mode": "local",
        "application_version": VERSION,
        "conversion_contract_version": CONVERSION_CONTRACT_VERSION,
        "pandoc_reader": PANDOC_READER,
        "source": {
            "kind": request.source_kind.value,
            "bytes": len(request.source),
            "sha256": hashlib.sha256(request.source).hexdigest(),
        },
        "template": (
            {
                "mode": "local-file",
                "kind": str(template.kind),
                "sha256": template.sha256,
            }
            if template is not None
            else {"mode": "pandoc-default"}
        ),
        "engines": [engine.as_manifest() for engine in engines],
        "engines_pinned": all(engine.pinned for engine in engines),
        "require_pinned": request.require_pinned,
        "outputs": [
            {
                "format": output.value,
                "bytes": len(outputs[output]),
                "sha256": hashlib.sha256(outputs[output]).hexdigest(),
            }
            for output in LocalOutput
            if output in outputs
        ],
        "pdf": pdf_manifest,
    }
    if request.document_options is not None:
        payload["document_options"] = request.document_options.resolve(
            DEFAULT_DOCUMENT_OPTIONS
        ).as_dict()
    if plan is not None:
        payload["presentation"] = {
            "dialect": plan.options.dialect.value,
            "slide_level": plan.options.slide_level,
            "explicit_breaks": plan.explicit_breaks,
        }
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
