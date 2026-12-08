"""Production conversion processor for immutable job inputs."""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import Literal

from markweave.config import ConfigurationError, Settings
from markweave.conversion.archive import ArchiveLimits, prepare_archive
from markweave.conversion.citations import StyleResolver
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorCode,
    ConversionErrorDetail,
    validation_error,
)
from markweave.conversion.html_output import HTML_TEMPLATE_WARNING, PandocHtmlConverter
from markweave.conversion.images import ImageLimits
from markweave.conversion.libreoffice import (
    LibreOfficeConfig,
    LibreOfficePdfConverter,
    PdfLimits,
    PdfTraceabilityContext,
)
from markweave.conversion.local_settings import LocalConversionSettings
from markweave.conversion.markdown_blockquote import (
    DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS,
    DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS,
    blockquote_limits,
)
from markweave.conversion.markdown_footnotes import (
    DEFAULT_FOOTNOTE_EXPANSION_MAX_BYTES,
    footnote_expansion_limit,
)
from markweave.conversion.mermaid import (
    MermaidCliRenderer,
    MermaidConfig,
    MermaidLimits,
    MermaidPreprocessingConverter,
)
from markweave.conversion.pandoc import (
    PANDOC_AST_VALIDATION_CAP,
    PANDOC_CITATION_AST_CAP,
    PandocConfig,
    PandocDocxConverter,
)
from markweave.conversion.pandoc_heap import (
    LOCAL_PANDOC_READER_HEAP_BYTES,
    LOCAL_PANDOC_WRITER_HEAP_BYTES,
    PANDOC_PROBE_HEAP_BYTES,
    PANDOC_READER_HEAP_BYTES,
    PANDOC_WORKER_HEAP_RESERVE_BYTES,
    PANDOC_WRITER_HEAP_CEILING_BYTES,
    PANDOC_WRITER_HEAP_FLOOR_BYTES,
)
from markweave.conversion.runtime_manifest import COMPONENT_VERSIONS
from markweave.conversion.service import DocxConversionService
from markweave.conversion.source_format import INVALID_ENCODING, decode_markdown
from markweave.conversion.validation import PANDOC_READER
from markweave.jobs.errors import JobProcessingCancelled
from markweave.jobs.models import (
    ConversionJob,
    JobOutput,
    JobProcessResult,
    JobStep,
    SourceKind,
    TemplateMode,
    source_kind_for_filename,
)
from markweave.jobs.ports import CancellationProbe
from markweave.presentations.processor import PresentationProcessor
from markweave.storage import (
    ObjectKey,
    ObjectNotFoundError,
    ObjectScope,
    ObjectStore,
    ObjectStoreError,
)
from markweave.templates.errors import (
    TemplateValidationError,
    TemplateValidationErrorCode,
)
from markweave.templates.models import TemplateVersion
from markweave.templates.runtime import template_limits
from markweave.templates.validation import (
    APPROVED_FONT_POLICY,
    TemplateFontDeclaration,
    TemplateLimits,
    validate_template,
)
from markweave.version import VERSION

CONVERSION_CONTRACT_VERSION = "2"
# Conversion and Composer authors need not own the template. Use these summaries
# whenever a validator's diagnostic can include template content.
_REPLACE_TEMPLATE = "Choose another template or ask its owner to update it."
_RETRY = "Retry later."
TEMPLATE_FAILURE_DETAILS: dict[TemplateValidationErrorCode, ConversionErrorDetail] = {
    TemplateValidationErrorCode.INVALID_PACKAGE: (
        ConversionErrorDetail.TEMPLATE_INVALID_PACKAGE
    ),
    TemplateValidationErrorCode.LIMIT_EXCEEDED: (
        ConversionErrorDetail.TEMPLATE_LIMIT_EXCEEDED
    ),
    TemplateValidationErrorCode.ACTIVE_CONTENT: (
        ConversionErrorDetail.TEMPLATE_ACTIVE_CONTENT
    ),
    TemplateValidationErrorCode.EXTERNAL_RELATIONSHIP: (
        ConversionErrorDetail.TEMPLATE_EXTERNAL_RELATIONSHIP
    ),
    TemplateValidationErrorCode.REQUIRED_STYLES: (
        ConversionErrorDetail.TEMPLATE_REQUIRED_STYLES
    ),
    TemplateValidationErrorCode.FONT_CONTRACT: (
        ConversionErrorDetail.TEMPLATE_FONT_CONTRACT
    ),
    TemplateValidationErrorCode.ENGINE_UNAVAILABLE: (
        ConversionErrorDetail.TEMPLATE_ENGINE_UNAVAILABLE
    ),
    TemplateValidationErrorCode.ENGINE_TIMEOUT: (
        ConversionErrorDetail.TEMPLATE_ENGINE_TIMEOUT
    ),
    TemplateValidationErrorCode.ENGINE_FAILURE: (
        ConversionErrorDetail.TEMPLATE_ENGINE_FAILURE
    ),
}

_TEMPLATE_FAILURE_SUMMARIES: dict[TemplateValidationErrorCode, str] = {
    TemplateValidationErrorCode.INVALID_PACKAGE: (
        f"Template package is invalid. {_REPLACE_TEMPLATE}"
    ),
    TemplateValidationErrorCode.LIMIT_EXCEEDED: (
        f"Template exceeds configured limits. {_REPLACE_TEMPLATE}"
    ),
    TemplateValidationErrorCode.ACTIVE_CONTENT: (
        f"Template contains active content. {_REPLACE_TEMPLATE}"
    ),
    TemplateValidationErrorCode.EXTERNAL_RELATIONSHIP: (
        f"Template contains a disallowed external relationship. {_REPLACE_TEMPLATE}"
    ),
    TemplateValidationErrorCode.REQUIRED_STYLES: (
        f"Template is missing required styles or layouts. {_REPLACE_TEMPLATE}"
    ),
    TemplateValidationErrorCode.FONT_CONTRACT: (
        f"Template font contract is invalid. {_REPLACE_TEMPLATE}"
    ),
    TemplateValidationErrorCode.ENGINE_UNAVAILABLE: (
        f"Template validation engine is unavailable. {_RETRY}"
    ),
    TemplateValidationErrorCode.ENGINE_TIMEOUT: f"Template validation timed out. {_RETRY}",
    TemplateValidationErrorCode.ENGINE_FAILURE: (
        "Template validation failed. Retry later or choose another template."
    ),
}


@dataclass(frozen=True, slots=True)
class ProcessorTraceability:
    """Immutable application and toolchain identity attached to PDF output."""

    application_version: str
    conversion_contract_version: str
    pandoc_reader: str
    font_manifest_sha256: str


class ProductionTemplateAwareProcessor:
    """Load a frozen source and run the validated document-engine pipeline."""

    def __init__(  # noqa: PLR0913 - explicit adapter composition
        self,
        *,
        objects: ObjectStore,
        docx: DocxConversionService,
        pdf: LibreOfficePdfConverter,
        archive_limits: ArchiveLimits,
        image_limits: ImageLimits,
        traceability: ProcessorTraceability,
        presentations: PresentationProcessor | None = None,
        reference_limits: TemplateLimits | None = None,
        raster_policy: Literal["resize", "reject"] | None = None,
        html: DocxConversionService | None = None,
        blockquote_line_visits: int = DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS,
        blockquote_timeout_seconds: float = DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS,
        footnote_expansion_max_bytes: int = DEFAULT_FOOTNOTE_EXPANSION_MAX_BYTES,
    ) -> None:
        self._objects = objects
        self._docx = docx
        self._html = html
        self._pdf = pdf
        self._archive_limits = archive_limits
        self._image_limits = image_limits
        self._traceability = traceability
        self._presentations = presentations
        self._reference_limits = reference_limits
        self._raster_policy = raster_policy
        self._blockquote_line_visits = blockquote_line_visits
        self._blockquote_timeout_seconds = blockquote_timeout_seconds
        self._footnote_expansion_max_bytes = footnote_expansion_max_bytes

    def process_with_template(  # noqa: PLR0913 - explicit worker boundary
        self,
        job: ConversionJob,
        template: TemplateVersion,
        template_content: bytes,
        *,
        cancelled: CancellationProbe,
        deadline_monotonic: float | None,
        progress: Callable[[JobStep, int], None],
    ) -> JobProcessResult:
        warnings: tuple[str, ...] = ()
        if self._reference_limits is not None:
            self._require_active(cancelled)
            try:
                validated = validate_template(
                    template_content,
                    TemplateFontDeclaration(template.declared_fonts),
                    self._reference_limits,
                    APPROVED_FONT_POLICY,
                )
            except TemplateValidationError as error:
                message = (
                    f"{error} {_REPLACE_TEMPLATE}"
                    if error.safe_for_job
                    else _TEMPLATE_FAILURE_SUMMARIES[error.code]
                )
                raise ConversionError(
                    ConversionErrorCode.TEMPLATE_INTEGRITY,
                    f"[{error.code.value}] {message}",
                    detail=TEMPLATE_FAILURE_DETAILS[error.code],
                ) from None
            template_content = validated.engine_content or template_content
            warnings = validated.warnings
        with (
            blockquote_limits(
                self._blockquote_line_visits, self._blockquote_timeout_seconds
            ),
            footnote_expansion_limit(self._footnote_expansion_max_bytes),
        ):
            result = self._process(
                job,
                template,
                template_content,
                cancelled=cancelled,
                deadline_monotonic=deadline_monotonic,
                progress=progress,
            )
        return replace(result, warnings=(*warnings, *result.warnings))

    def process_without_template(
        self,
        job: ConversionJob,
        *,
        cancelled: CancellationProbe,
        deadline_monotonic: float | None,
        progress: Callable[[JobStep, int], None],
    ) -> JobProcessResult:
        with (
            blockquote_limits(
                self._blockquote_line_visits, self._blockquote_timeout_seconds
            ),
            footnote_expansion_limit(self._footnote_expansion_max_bytes),
        ):
            return self._process(
                job,
                None,
                None,
                cancelled=cancelled,
                deadline_monotonic=deadline_monotonic,
                progress=progress,
            )

    def _process(  # noqa: PLR0913 - explicit worker boundary
        self,
        job: ConversionJob,
        template: TemplateVersion | None,
        template_content: bytes | None,
        *,
        cancelled: CancellationProbe,
        deadline_monotonic: float | None,
        progress: Callable[[JobStep, int], None],
    ) -> JobProcessResult:
        self._require_active(cancelled)
        source = self._load_source(job)
        progress(JobStep.VALIDATING, 10)
        self._require_active(cancelled)
        progress(JobStep.RENDERING, 30)
        if job.output.is_presentation:
            if self._presentations is None:
                raise ConversionError(
                    ConversionErrorCode.PANDOC_UNAVAILABLE,
                    "Presentation conversion is unavailable.",
                )
            return self._presentations.process(
                job,
                source,
                template_content,
                cancelled=cancelled,
                deadline_monotonic=deadline_monotonic,
                progress=progress,
            )
        if job.output is JobOutput.HTML:
            return self._process_html(
                job,
                template,
                source,
                cancelled=cancelled,
                deadline_monotonic=deadline_monotonic,
                progress=progress,
            )
        try:
            docx, warnings = self._convert_docx(
                source,
                job,
                template_content,
                deadline_monotonic=deadline_monotonic,
                cancellation_requested=cancelled,
            )
        except ConversionError:
            self._require_active(cancelled)
            raise
        progress(JobStep.DOCX, 70)
        self._require_active(cancelled)
        if job.output is JobOutput.DOCX:
            progress(JobStep.PUBLISHING, 95)
            return JobProcessResult(
                docx,
                self._single_output_manifest(job, template, "docx", docx),
                warnings=warnings,
            )
        if job.output is JobOutput.ODT:
            options = job.document_options
            odt_warnings: list[str] = []
            odt = self._pdf.convert_odt(
                docx,
                cancelled,
                deadline_monotonic=deadline_monotonic,
                large_archive_confirmed=(
                    job.source_kind is SourceKind.ARCHIVE
                    and job.large_archive_confirmed
                ),
                populate_indexes=options is not None and bool(options.toc),
                warnings=odt_warnings,
            )
            self._require_active(cancelled)
            progress(JobStep.PUBLISHING, 95)
            return JobProcessResult(
                odt,
                self._single_output_manifest(
                    job,
                    template,
                    "odt",
                    odt,
                    source_docx_sha256=hashlib.sha256(docx).hexdigest(),
                    libreoffice_version=self._pdf.version,
                ),
                warnings=(*warnings, *odt_warnings),
            )

        artifact = self._pdf.convert(
            docx,
            self._traceability_context(job, template),
            cancellation_requested=cancelled,
            deadline_monotonic=deadline_monotonic,
            large_archive_confirmed=(
                job.source_kind is SourceKind.ARCHIVE and job.large_archive_confirmed
            ),
        )
        warnings += artifact.warnings
        manifest = artifact.manifest.canonical_json()
        progress(JobStep.PDF, 90)
        self._require_active(cancelled)
        progress(JobStep.PUBLISHING, 95)
        if job.output is JobOutput.PDF:
            return JobProcessResult(artifact.pdf, manifest, warnings=warnings)
        return JobProcessResult(
            _combined_archive(docx, artifact.pdf, manifest),
            manifest,
            warnings=warnings,
        )

    def _process_html(  # noqa: PLR0913 - explicit worker boundary
        self,
        job: ConversionJob,
        template: TemplateVersion | None,
        source: bytes,
        *,
        cancelled: CancellationProbe,
        deadline_monotonic: float | None,
        progress: Callable[[JobStep, int], None],
    ) -> JobProcessResult:
        if self._html is None:
            raise ConversionError(
                ConversionErrorCode.PANDOC_UNAVAILABLE,
                "HTML conversion is unavailable.",
            )
        try:
            # Word reference documents do not style HTML; frozen template
            # document options still apply through the job options.
            html, warnings = self._convert_docx(
                source,
                job,
                None,
                deadline_monotonic=deadline_monotonic,
                cancellation_requested=cancelled,
                service=self._html,
            )
        except ConversionError:
            self._require_active(cancelled)
            raise
        if template is not None:
            warnings = (HTML_TEMPLATE_WARNING, *warnings)
        self._require_active(cancelled)
        progress(JobStep.PUBLISHING, 95)
        return JobProcessResult(
            html,
            self._single_output_manifest(job, template, "html", html),
            warnings=warnings,
        )

    def _single_output_manifest(
        self,
        job: ConversionJob,
        template: TemplateVersion | None,
        output_format: Literal["docx", "html", "odt"],
        content: bytes,
        **evidence: str,
    ) -> bytes | None:
        if job.document_options is None:
            return None
        return json.dumps(
            {
                **asdict(self._traceability_context(job, template)),
                **evidence,
                "document_options": job.document_options.as_dict(),
                "schema_version": 3,
                "output_format": output_format,
                f"output_{output_format}_sha256": hashlib.sha256(content).hexdigest(),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")

    def _load_source(self, job: ConversionJob) -> bytes:
        if (
            job.source_filename is None
            or job.source_kind is None
            or job.source_sha256 is None
            or job.source_size is None
        ):
            raise _source_integrity_error()
        try:
            if source_kind_for_filename(job.source_filename) is not job.source_kind:
                raise _source_integrity_error()
        except ValueError:
            raise _source_integrity_error() from None
        try:
            source = self._objects.get(
                ObjectKey(ObjectScope.UPLOAD, job.owner_id, job.source_object_id)
            )
        except ObjectNotFoundError, ObjectStoreError:
            raise _source_integrity_error() from None
        if (
            len(source) != job.source_size
            or hashlib.sha256(source).hexdigest() != job.source_sha256
        ):
            raise _source_integrity_error()
        return source

    def _convert_docx(  # noqa: PLR0913 - explicit conversion service
        self,
        source: bytes,
        job: ConversionJob,
        template_content: bytes | None,
        *,
        deadline_monotonic: float | None,
        cancellation_requested: CancellationProbe,
        service: DocxConversionService | None = None,
    ) -> tuple[bytes, tuple[str, ...]]:
        service = service or self._docx
        source_kind = job.source_kind
        warnings: list[str] = []
        if source_kind is SourceKind.ARCHIVE:
            if source[:4] not in {b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"}:
                raise _source_integrity_error()
            limits = self._archive_limits.for_confirmed_archive(
                job.large_archive_confirmed
            )
            document = prepare_archive(
                source,
                limits,
                self._image_limits,
                raster_policy=self._raster_policy,
                forward=not job.composer_archive,
            )
            if job.citation_style_version_id is not None:
                document = replace(
                    document, citation_style_version_id=job.citation_style_version_id
                )
            content = service.convert_document(
                document,
                template_content,
                document_options=job.document_options,
                deadline_monotonic=deadline_monotonic,
                cancellation_requested=cancellation_requested,
                warnings=warnings,
                strict=job.strict,
            )
            return content, tuple(warnings)
        if source_kind is not SourceKind.MARKDOWN or source[:4] in {
            b"PK\x03\x04",
            b"PK\x05\x06",
            b"PK\x07\x08",
        }:
            raise _source_integrity_error()
        try:
            markdown = decode_markdown(source)
        except UnicodeError:
            raise validation_error(INVALID_ENCODING) from None
        limits = self._archive_limits.for_confirmed_archive(job.large_archive_confirmed)
        if len(source) > limits.max_archive_bytes:
            raise validation_error("Document source exceeds configured limits.")
        content = service.convert(
            markdown,
            template_content,
            document_options=job.document_options,
            deadline_monotonic=deadline_monotonic,
            cancellation_requested=cancellation_requested,
            warnings=warnings,
            strict=job.strict,
        )

        return content, tuple(warnings)

    def _traceability_context(
        self, job: ConversionJob, template: TemplateVersion | None
    ) -> PdfTraceabilityContext:
        versions = dict(job.component_versions)
        return PdfTraceabilityContext(
            application_version=self._traceability.application_version,
            conversion_contract_version=self._traceability.conversion_contract_version,
            template_mode=(
                TemplateMode.VERSIONED.value
                if template is not None
                else TemplateMode.PANDOC_DEFAULT.value
            ),
            template_id=str(template.template_id) if template is not None else None,
            template_version=str(template.number) if template is not None else None,
            template_sha256=template.sha256 if template is not None else None,
            pandoc_version=versions["pandoc"],
            pandoc_reader=self._traceability.pandoc_reader,
            mermaid_version=versions["mermaid-cli"],
            chromium_version=versions["chromium"],
            font_manifest_sha256=self._traceability.font_manifest_sha256,
            document_options=job.document_options,
        )

    @staticmethod
    def _require_active(cancelled: CancellationProbe) -> None:
        if cancelled():
            raise JobProcessingCancelled


def _source_integrity_error() -> ConversionError:
    return ConversionError(
        ConversionErrorCode.SOURCE_INTEGRITY,
        "Frozen source content could not be verified.",
    )


@dataclass(frozen=True, slots=True)
class DocumentEngines:
    """One validated adapter composition shared by workers and local conversion."""

    docx: DocxConversionService
    pdf: LibreOfficePdfConverter
    archive_limits: ArchiveLimits
    image_limits: ImageLimits
    pandoc: PandocConfig
    renderer: MermaidCliRenderer
    mermaid_limits: MermaidLimits
    html: DocxConversionService
    presentations: PresentationProcessor


def pandoc_heap_caps(settings: Settings | LocalConversionSettings) -> dict[str, int]:
    """Return the Pandoc writer cap and the fixed reader cap lowered to it.

    The service writer cap is half the worker memory budget, clamped between
    256 and 640 MiB. A configured value is clamped to the budget less 256 MiB,
    so the GHC runtime overhead, the worker and its memory-backed storage still
    fit under a container limit equal to the budget. The local CLI runs without
    a container limit.
    """

    configured = settings.conversion_pandoc_heap_max_bytes
    if isinstance(settings, Settings):
        budget = settings.worker_memory_budget_bytes
        if configured is None:
            writer = min(
                max(budget // 2, PANDOC_WRITER_HEAP_FLOOR_BYTES),
                PANDOC_WRITER_HEAP_CEILING_BYTES,
            )
        else:
            writer = min(
                configured,
                max(budget - PANDOC_WORKER_HEAP_RESERVE_BYTES, PANDOC_PROBE_HEAP_BYTES),
            )
        reader = PANDOC_READER_HEAP_BYTES
    else:
        writer = configured or LOCAL_PANDOC_WRITER_HEAP_BYTES
        reader = LOCAL_PANDOC_READER_HEAP_BYTES
    return {"writer_heap_bytes": writer, "reader_heap_bytes": min(reader, writer)}


def build_document_engines(
    settings: Settings | LocalConversionSettings,
    *,
    libreoffice_version: str,
    environment: Mapping[str, str],
    resolve_csl_style: StyleResolver | None = None,
) -> DocumentEngines:
    """Compose the validation, archive, image, Mermaid, Pandoc, and PDF adapters."""

    workspace = settings.template_engine_workspace_root
    image_limits = ImageLimits.from_conversion_settings(settings)
    archive_limits = ArchiveLimits.from_conversion_settings(settings)
    pandoc_config = PandocConfig(
        settings.template_pandoc_executable,
        settings.template_engine_timeout_seconds,
        settings.template_engine_termination_grace_seconds,
        workspace,
        settings.conversion_pdf_cancellation_poll_seconds,
        ast_max_bytes=min(
            PANDOC_AST_VALIDATION_CAP,
            min(
                # Leave space for the parser's largest scalar and the worker.
                max(settings.worker_memory_budget_bytes // 8, 1),
                settings.worker_ephemeral_storage_budget_bytes,
            )
            if isinstance(settings, Settings)
            # A local read expands tables and other compact Markdown constructs.
            # Base the workspace budget on admitted source size for all outputs.
            else 64
            * max(
                settings.effective_conversion_hard_max_decompressed_bytes,
                settings.effective_conversion_upload_hard_max_bytes,
            ),
        ),
        **pandoc_heap_caps(settings),
        citation_ast_max_bytes=min(
            settings.conversion_citation_ast_max_bytes or PANDOC_CITATION_AST_CAP,
            # The loaded AST alone can use about 16 times the JSON size. Leave
            # room for the decoded input, serialization, and other worker state.
            max(settings.worker_memory_budget_bytes // 48, 1)
            if isinstance(settings, Settings)
            else PANDOC_CITATION_AST_CAP,
        ),
    )
    pandoc = PandocDocxConverter(pandoc_config, environment)
    renderer = MermaidCliRenderer(
        MermaidConfig(
            settings.conversion_mermaid_executable,
            settings.conversion_chromium_executable,
            settings.template_engine_timeout_seconds,
            settings.template_engine_termination_grace_seconds,
            settings.conversion_mermaid_max_width_pixels,
            settings.conversion_mermaid_max_height_pixels,
            workspace,
            settings.conversion_pdf_cancellation_poll_seconds,
        ),
        environment,
    )
    mermaid_limits = MermaidLimits(
        settings.conversion_max_diagrams,
        settings.conversion_mermaid_max_source_bytes,
        settings.conversion_mermaid_max_total_source_bytes,
        settings.conversion_mermaid_max_output_bytes,
        settings.conversion_mermaid_max_total_output_bytes,
        settings.conversion_mermaid_max_width_pixels,
        settings.conversion_mermaid_max_height_pixels,
    )
    mermaid = MermaidPreprocessingConverter(
        pandoc,
        renderer,
        mermaid_limits,
        image_limits,
        raster_policy=settings.conversion_image_oversize_policy,
    )
    html_mermaid = MermaidPreprocessingConverter(
        PandocHtmlConverter(
            pandoc_config,
            environment,
            # HTML defaults to the rendered PDF output bound.
            max_output_bytes=(
                settings.conversion_html_max_bytes or settings.conversion_pdf_max_bytes
            ),
        ),
        renderer,
        mermaid_limits,
        image_limits,
        raster_policy=settings.conversion_image_oversize_policy,
    )
    pdf = LibreOfficePdfConverter(
        LibreOfficeConfig(
            settings.template_libreoffice_executable,
            libreoffice_version,
            settings.template_engine_timeout_seconds,
            settings.template_engine_termination_grace_seconds,
            settings.conversion_pdf_cancellation_poll_seconds,
            workspace,
        ),
        PdfLimits(
            max_docx_bytes=settings.conversion_max_decompressed_bytes,
            max_docx_entries=settings.template_max_entries,
            max_docx_member_uncompressed_bytes=settings.template_max_member_bytes,
            max_docx_total_uncompressed_bytes=settings.conversion_max_decompressed_bytes,
            max_docx_compression_ratio=settings.conversion_max_compression_ratio,
            max_pdf_bytes=settings.conversion_pdf_max_bytes,
            max_pdf_decoded_stream_bytes=(
                settings.conversion_pdf_max_decoded_stream_bytes
            ),
            max_pages=settings.conversion_pdf_max_pages,
            max_pdf_objects=settings.conversion_pdf_max_objects,
            max_pdf_object_depth=settings.conversion_pdf_max_object_depth,
            hard_docx_bytes=settings.effective_conversion_hard_max_decompressed_bytes,
        ),
        environment,
    )
    return DocumentEngines(
        docx=DocxConversionService(
            mermaid,
            html_policy=settings.conversion_html_policy,
            resolve_csl_style=resolve_csl_style,
        ),
        pdf=pdf,
        archive_limits=archive_limits,
        image_limits=image_limits,
        pandoc=pandoc_config,
        renderer=renderer,
        mermaid_limits=mermaid_limits,
        html=DocxConversionService(
            html_mermaid,
            html_policy=settings.conversion_html_policy,
            resolve_csl_style=resolve_csl_style,
        ),
        presentations=PresentationProcessor(
            pandoc_config=pandoc_config,
            environment=environment,
            renderer=renderer,
            mermaid_limits=mermaid_limits,
            archive_limits=archive_limits,
            image_limits=image_limits,
            raster_policy=settings.conversion_image_oversize_policy,
            html_policy=settings.conversion_html_policy,
        ),
    )


def build_production_processor(
    settings: Settings,
    objects: ObjectStore,
    *,
    resolve_csl_style: StyleResolver | None = None,
) -> ProductionTemplateAwareProcessor:
    """Compose the locked image toolchain from validated production settings."""

    try:
        font_manifest = settings.conversion_font_manifest_path.read_bytes()
    except OSError:
        raise ConfigurationError("Conversion font manifest is unavailable") from None
    engines = build_document_engines(
        settings,
        libreoffice_version=dict(COMPONENT_VERSIONS)["libreoffice"],
        environment=os.environ,
        resolve_csl_style=resolve_csl_style,
    )
    return ProductionTemplateAwareProcessor(
        objects=objects,
        presentations=engines.presentations,
        docx=engines.docx,
        html=engines.html,
        reference_limits=template_limits(settings),
        pdf=engines.pdf,
        archive_limits=engines.archive_limits,
        image_limits=engines.image_limits,
        raster_policy=settings.conversion_image_oversize_policy,
        blockquote_line_visits=settings.conversion_blockquote_max_line_visits,
        blockquote_timeout_seconds=settings.conversion_blockquote_timeout_seconds,
        footnote_expansion_max_bytes=settings.footnote_expansion_max_bytes,
        traceability=ProcessorTraceability(
            application_version=VERSION,
            conversion_contract_version=CONVERSION_CONTRACT_VERSION,
            pandoc_reader=PANDOC_READER,
            font_manifest_sha256=hashlib.sha256(font_manifest).hexdigest(),
        ),
    )


def _combined_archive(docx: bytes, pdf: bytes, manifest: bytes) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(
        output,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
        strict_timestamps=True,
    ) as archive:
        for name, content in (
            ("document.docx", docx),
            ("document.pdf", pdf),
            ("traceability.json", manifest),
        ):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100600 << 16
            info.create_system = 3
            archive.writestr(info, content, compresslevel=9)
    return output.getvalue()
