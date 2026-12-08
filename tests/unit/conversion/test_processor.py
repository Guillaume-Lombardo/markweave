"""Unit coverage for the package-native production conversion processor."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from xml.etree.ElementTree import Element, SubElement

import pytest

from markweave.config import ConfigurationError, Settings
from markweave.conversion import markdown_blockquote
from markweave.conversion.archive import ArchiveLimits
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorCode,
    ConversionErrorDetail,
)
from markweave.conversion.images import ImageLimits
from markweave.conversion.libreoffice import (
    PdfArtifact,
    PdfPage,
    PdfTraceabilityManifest,
)
from markweave.conversion.markdown_footnotes import (
    DEFAULT_FOOTNOTE_EXPANSION_MAX_BYTES,
    FOOTNOTE_EXPANSION_CATEGORY,
)
from markweave.conversion.processor import (
    TEMPLATE_FAILURE_DETAILS,
    ProcessorTraceability,
    ProductionTemplateAwareProcessor,
    build_production_processor,
)
from markweave.conversion.validation import validate_markdown
from markweave.jobs.errors import JobProcessingCancelled
from markweave.jobs.models import (
    ConversionJob,
    JobOutput,
    JobProcessResult,
    JobState,
    JobStep,
    SourceKind,
)
from markweave.presentations.templates import (
    PRESENTATION_NS,
    REQUIRED_LAYOUTS,
    inspect_layouts,
)
from markweave.storage import ObjectKey, ObjectNotFoundError, ObjectScope
from markweave.templates.errors import (
    TemplateValidationError,
    TemplateValidationErrorCode,
)
from markweave.templates.models import TemplateVersion
from markweave.templates.validation import TemplateLimits, ValidatedTemplate
from tests.settings import template_settings

pytestmark = pytest.mark.unit


class _Cancellation:
    budget = None

    def __init__(self, *values: bool) -> None:
        self._values = list(values)

    def __call__(self) -> bool:
        return self._values.pop(0) if self._values else False


def _job(
    output: JobOutput,
    source: bytes = b"# Frozen\n",
    *,
    filename: str = "source.md",
    kind: SourceKind = SourceKind.MARKDOWN,
) -> ConversionJob:
    now = datetime(2026, 8, 25, tzinfo=UTC)
    return ConversionJob(
        id=uuid4(),
        owner_id=uuid4(),
        source_object_id=uuid4(),
        template_id=uuid4(),
        template_version_id=uuid4(),
        output=output,
        component_versions=(
            ("chromium", "151.0.7922.173"),
            ("libreoffice", "26.2.5.2"),
            ("md-converter", "0.1.0"),
            ("mermaid-cli", "11.17.0"),
            ("pandoc", "3.10.2"),
        ),
        state=JobState.RUNNING,
        step=JobStep.VALIDATING,
        progress=0,
        request_digest="1" * 64,
        idempotency_digest=None,
        created_at=now,
        updated_at=now,
        attempt=1,
        lease_owner="worker-1",
        lease_token=uuid4(),
        lease_expires_at=now + timedelta(minutes=1),
        source_filename=filename,
        source_kind=kind,
        source_sha256=hashlib.sha256(source).hexdigest(),
        source_size=len(source),
    )


def _template(job: ConversionJob, content: bytes) -> TemplateVersion:
    assert job.template_version_id is not None
    assert job.template_id is not None
    return TemplateVersion(
        id=job.template_version_id,
        template_id=job.template_id,
        number=3,
        object_owner_id=uuid4(),
        sha256=hashlib.sha256(content).hexdigest(),
        size=len(content),
        created_at=datetime(2026, 8, 25, tzinfo=UTC),
        created_by=uuid4(),
    )


def _manifest() -> PdfTraceabilityManifest:
    return PdfTraceabilityManifest(
        schema_version=1,
        application_version="0.1.0",
        conversion_contract_version="1",
        template_id=str(uuid4()),
        template_version="3",
        template_sha256="2" * 64,
        source_docx_sha256="3" * 64,
        output_pdf_sha256="4" * 64,
        output_pdf_bytes=3,
        pages=(PdfPage(612, 792),),
        pandoc_version="3.10.2",
        pandoc_reader="commonmark_x",
        mermaid_version="11.17.0",
        chromium_version="151.0.7922.173",
        libreoffice_version="26.2.5.2",
        font_manifest_sha256="5" * 64,
        export_filter="pdf:writer_pdf_Export",
        output_format="pdf",
    )


def _processor(
    mocker,
    source: bytes,
    *,
    reference_limits: TemplateLimits | None = None,
    blockquote_timeout_seconds: float = markdown_blockquote.DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS,
    footnote_expansion_max_bytes: int = DEFAULT_FOOTNOTE_EXPANSION_MAX_BYTES,
):
    objects = mocker.Mock()
    objects.get.return_value = source
    docx = mocker.Mock()
    docx.convert.return_value = b"docx"
    docx.convert_document.return_value = b"archive-docx"
    pdf = mocker.Mock()
    pdf.convert.return_value = PdfArtifact(b"pdf", _manifest())
    processor = ProductionTemplateAwareProcessor(
        objects=objects,
        docx=docx,
        pdf=pdf,
        reference_limits=reference_limits,
        blockquote_timeout_seconds=blockquote_timeout_seconds,
        footnote_expansion_max_bytes=footnote_expansion_max_bytes,
        archive_limits=ArchiveLimits(1000, 10, 1000, 2000, 100, 1000, 3),
        image_limits=ImageLimits(1000, 100, 100, 10_000, 100, 10),
        traceability=ProcessorTraceability("0.1.0", "1", "commonmark_x", "5" * 64),
    )
    return processor, objects, docx, pdf


@pytest.mark.parametrize("output", [JobOutput.PDF, JobOutput.BOTH])
def test_processor_uses_frozen_source_template_and_traceability(
    mocker, output: JobOutput
) -> None:
    job = _job(output)
    template_content = b"template"
    processor, objects, docx, pdf = _processor(mocker, b"# Frozen\n")
    progress = mocker.Mock()

    result = processor.process_with_template(
        job,
        _template(job, template_content),
        template_content,
        cancelled=_Cancellation(),
        deadline_monotonic=42.0,
        progress=progress,
    )

    objects.get.assert_called_once_with(
        ObjectKey(ObjectScope.UPLOAD, job.owner_id, job.source_object_id)
    )
    docx.convert.assert_called_once_with(
        "# Frozen\n",
        template_content,
        document_options=None,
        deadline_monotonic=42.0,
        cancellation_requested=mocker.ANY,
        warnings=[],
        strict=False,
    )
    context = pdf.convert.call_args.args[1]
    assert context.template_id == str(job.template_id)
    assert context.template_version == "3"
    assert context.template_sha256 == hashlib.sha256(template_content).hexdigest()
    assert (
        result.progress_manifest == pdf.convert.return_value.manifest.canonical_json()
    )
    assert progress.call_args_list[-1].args == (JobStep.PUBLISHING, 95)
    if output is JobOutput.PDF:
        assert result.content == b"pdf"
    else:
        with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
            assert archive.namelist() == [
                "document.docx",
                "document.pdf",
                "traceability.json",
            ]
            assert archive.read("document.docx") == b"docx"


def test_worker_uses_sanitized_reference_and_publishes_its_warning(mocker) -> None:
    job = _job(JobOutput.DOCX)
    original = b"frozen template"
    frozen = _template(job, original)
    warning = "[template_attached_template] Removed attached template relationships before conversion."
    validation = mocker.patch(
        "markweave.conversion.processor.validate_template",
        return_value=ValidatedTemplate(
            frozen.sha256,
            (),
            (),
            (),
            (),
            engine_content=b"clean template",
            warnings=(warning,),
        ),
    )
    limits = mocker.Mock(spec=TemplateLimits)
    processor, _, docx, _ = _processor(mocker, b"# Frozen\n", reference_limits=limits)
    result = processor.process_with_template(
        job,
        frozen,
        original,
        cancelled=_Cancellation(),
        deadline_monotonic=None,
        progress=mocker.Mock(),
    )
    assert validation.call_args.args[0] == original
    assert validation.call_args.args[2] is limits
    assert docx.convert.call_args.args[1] == b"clean template"
    assert result.warnings == (warning,)


def test_worker_blocks_invalid_reference_before_reading_source(mocker) -> None:
    job = _job(JobOutput.DOCX)
    original = b"invalid template"
    mocker.patch(
        "markweave.conversion.processor.validate_template",
        side_effect=TemplateValidationError(
            TemplateValidationErrorCode.EXTERNAL_RELATIONSHIP,
            "Word template contains an external relationship.",
        ),
    )
    limits = mocker.Mock(spec=TemplateLimits)
    processor, objects, docx, _ = _processor(
        mocker, b"# Frozen\n", reference_limits=limits
    )
    with pytest.raises(ConversionError, match=r"\[external_relationship\]") as error:
        processor.process_with_template(
            job,
            _template(job, original),
            original,
            cancelled=_Cancellation(),
            deadline_monotonic=None,
            progress=mocker.Mock(),
        )
    assert error.value.code is ConversionErrorCode.TEMPLATE_INTEGRITY
    objects.get.assert_not_called()
    docx.convert.assert_not_called()


@pytest.mark.parametrize("code", list(TemplateValidationErrorCode))
def test_template_failure_job_message_contains_no_template_content(
    mocker, code: TemplateValidationErrorCode
) -> None:
    job = _job(JobOutput.DOCX)
    original = b"invalid template"
    font = "Confidential Template Font"
    mocker.patch(
        "markweave.conversion.processor.validate_template",
        side_effect=TemplateValidationError(
            code, f"Template font {font!r} is unavailable."
        ),
    )
    processor, *_ = _processor(
        mocker, b"# Frozen\n", reference_limits=mocker.Mock(spec=TemplateLimits)
    )
    with pytest.raises(ConversionError) as error:
        processor.process_with_template(
            job,
            _template(job, original),
            original,
            cancelled=_Cancellation(),
            deadline_monotonic=None,
            progress=mocker.Mock(),
        )
    message = str(error.value)
    assert message.startswith(f"[{code.value}] Template ")
    assert font not in message
    assert error.value.code is ConversionErrorCode.TEMPLATE_INTEGRITY
    assert error.value.detail is ConversionErrorDetail(f"template_{code.value}")


def test_every_template_failure_code_has_a_detail() -> None:
    assert set(TEMPLATE_FAILURE_DETAILS) == set(TemplateValidationErrorCode)


def test_presentation_missing_layout_message_reaches_the_job(mocker) -> None:
    job = _job(JobOutput.PPTX)
    layouts = {}
    for index, name in enumerate(
        sorted(REQUIRED_LAYOUTS - {"Comparison", "Title Slide"})
    ):
        root = Element(f"{{{PRESENTATION_NS}}}sldLayout")
        SubElement(root, f"{{{PRESENTATION_NS}}}cSld", name=name)
        layouts[f"ppt/slideLayouts/slideLayout{index}.xml"] = root
    with pytest.raises(TemplateValidationError) as missing:
        inspect_layouts(layouts)
    reason = str(missing.value)
    assert reason == (
        "PowerPoint template is missing required Pandoc layouts: Comparison, "
        "Title Slide."
    )
    mocker.patch(
        "markweave.conversion.processor.validate_template",
        side_effect=missing.value,
    )
    processor, objects, docx, _ = _processor(
        mocker, b"# Frozen\n", reference_limits=mocker.Mock(spec=TemplateLimits)
    )
    with pytest.raises(ConversionError) as error:
        processor.process_with_template(
            job,
            _template(job, b"template"),
            b"template",
            cancelled=_Cancellation(),
            deadline_monotonic=None,
            progress=mocker.Mock(),
        )
    assert str(error.value) == (
        f"[required_styles] {reason} "
        "Choose another template or ask its owner to update it."
    )
    assert error.value.code is ConversionErrorCode.TEMPLATE_INTEGRITY
    assert error.value.detail is ConversionErrorDetail.TEMPLATE_REQUIRED_STYLES
    objects.get.assert_not_called()
    assert docx.mock_calls == []


def test_processor_uses_configured_blockquote_time_budget(mocker) -> None:
    source = b"> A quotation from the report.\n"
    job = replace(
        _job(JobOutput.DOCX, source), template_id=None, template_version_id=None
    )
    processor, _objects, docx, pdf = _processor(
        mocker, source, blockquote_timeout_seconds=0.5
    )
    docx.convert.side_effect = lambda text, *_args, **_kwargs: validate_markdown(text)
    mocker.patch.object(
        markdown_blockquote, "thread_time", side_effect=[10, 11, 11, 11]
    )

    with pytest.raises(ConversionError) as raised:
        processor.process_without_template(
            job,
            cancelled=_Cancellation(),
            deadline_monotonic=None,
            progress=mocker.Mock(),
        )
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    pdf.convert.assert_not_called()


@pytest.mark.parametrize("with_template", [False, True])
def test_processor_uses_configured_footnote_expansion_budget(
    mocker, with_template: bool
) -> None:
    source = b"a" + b"[^1]" * 20 + b"\n\n[^1]: " + b"x" * 100 + b"\n"
    job = _job(JobOutput.DOCX, source)
    if not with_template:
        job = replace(job, template_id=None, template_version_id=None)
    processor, _objects, docx, pdf = _processor(
        mocker, source, footnote_expansion_max_bytes=len(source) + 100
    )
    docx.convert.side_effect = lambda text, *_args, **_kwargs: validate_markdown(text)

    with pytest.raises(ConversionError) as raised:
        if with_template:
            processor.process_with_template(
                job,
                _template(job, b"reference"),
                b"reference",
                cancelled=_Cancellation(),
                deadline_monotonic=None,
                progress=mocker.Mock(),
            )
        else:
            processor.process_without_template(
                job,
                cancelled=_Cancellation(),
                deadline_monotonic=None,
                progress=mocker.Mock(),
            )
    assert raised.value.category == FOOTNOTE_EXPANSION_CATEGORY
    pdf.convert.assert_not_called()


def test_processor_uses_pandoc_default_and_nullable_traceability(mocker) -> None:
    job = replace(_job(JobOutput.PDF), template_id=None, template_version_id=None)
    processor, _objects, docx, pdf = _processor(mocker, b"# Frozen\n")

    processor.process_without_template(
        job,
        cancelled=_Cancellation(),
        deadline_monotonic=None,
        progress=mocker.Mock(),
    )

    assert docx.convert.call_args.args[1] is None
    context = pdf.convert.call_args.args[1]
    assert context.template_mode == "pandoc-default"
    assert context.template_id is None
    assert context.template_version is None
    assert context.template_sha256 is None


def test_processor_archive_and_combined_output_are_deterministic(mocker) -> None:
    source_buffer = io.BytesIO()
    with zipfile.ZipFile(source_buffer, "w") as archive:
        archive.writestr("document.md", "# Archive")
    source = source_buffer.getvalue()
    job = _job(
        JobOutput.BOTH,
        source,
        filename="source.zip",
        kind=SourceKind.ARCHIVE,
    )
    processor, _objects, docx, _pdf = _processor(mocker, source)
    template = _template(job, b"template")
    arguments = (job, template, b"template")
    keywords = {
        "cancelled": _Cancellation(),
        "deadline_monotonic": None,
        "progress": mocker.Mock(),
    }

    first = processor.process_with_template(*arguments, **keywords).content
    keywords["cancelled"] = _Cancellation()
    second = processor.process_with_template(*arguments, **keywords).content

    assert first == second
    docx.convert_document.assert_called_with(
        mocker.ANY,
        b"template",
        document_options=None,
        deadline_monotonic=None,
        cancellation_requested=mocker.ANY,
        warnings=[],
        strict=False,
    )
    assert docx.convert_document.call_args.args[0].markdown == "# Archive"


def test_processor_accepts_ordinary_markdown_starting_with_pk(mocker) -> None:
    source = b"PK prose is ordinary Markdown.\n"
    job = _job(JobOutput.DOCX, source)
    processor, _objects, docx, _pdf = _processor(mocker, source)

    assert processor.process_with_template(
        job,
        _template(job, b"template"),
        b"template",
        cancelled=_Cancellation(),
        deadline_monotonic=None,
        progress=mocker.Mock(),
    ) == JobProcessResult(b"docx")
    docx.convert.assert_called_once_with(
        "PK prose is ordinary Markdown.\n",
        b"template",
        document_options=None,
        deadline_monotonic=None,
        cancellation_requested=mocker.ANY,
        warnings=[],
        strict=False,
    )


def test_docx_manifest_records_frozen_structure_options(mocker) -> None:
    source = b"# Frozen\n"
    options = DocumentOptions(True, 2, True)
    job = replace(_job(JobOutput.DOCX, source), document_options=options)
    processor, _objects, docx, _pdf = _processor(mocker, source)
    result = processor.process_with_template(
        job,
        _template(job, b"template"),
        b"template",
        cancelled=_Cancellation(),
        deadline_monotonic=None,
        progress=mocker.Mock(),
    )
    assert docx.convert.call_args.kwargs["document_options"] == options
    assert result.progress_manifest is not None
    manifest = json.loads(result.progress_manifest)
    assert manifest["schema_version"] == 3
    assert manifest["output_docx_sha256"] == hashlib.sha256(b"docx").hexdigest()
    assert manifest["document_options"] == {
        "toc": True,
        "toc_depth": 2,
        "number_sections": True,
    }


@pytest.mark.parametrize("signature", (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"))
def test_processor_rejects_real_zip_signatures_for_markdown(
    mocker, signature: bytes
) -> None:
    source = signature + b"payload"
    job = _job(JobOutput.DOCX, source)
    processor, _objects, _docx, _pdf = _processor(mocker, source)

    with pytest.raises(ConversionError) as caught:
        processor.process_with_template(
            job,
            _template(job, b"template"),
            b"template",
            cancelled=_Cancellation(),
            deadline_monotonic=None,
            progress=mocker.Mock(),
        )
    assert caught.value.code is ConversionErrorCode.SOURCE_INTEGRITY


def test_processor_publishes_docx_without_starting_pdf(mocker) -> None:
    source = b"# Document\n"
    job = _job(JobOutput.DOCX, source)
    processor, _objects, _docx, pdf = _processor(mocker, source)

    result = processor.process_with_template(
        job,
        _template(job, b"template"),
        b"template",
        cancelled=_Cancellation(),
        deadline_monotonic=None,
        progress=mocker.Mock(),
    )

    assert result == JobProcessResult(b"docx")
    pdf.convert.assert_not_called()


def test_processor_rejects_missing_non_utf8_and_cancelled_sources(mocker) -> None:
    job = _job(JobOutput.DOCX, b"\xff")
    processor, objects, _docx, _pdf = _processor(mocker, b"\xff")
    template = _template(job, b"template")
    call = {
        "cancelled": _Cancellation(),
        "deadline_monotonic": None,
        "progress": mocker.Mock(),
    }
    with pytest.raises(ConversionError) as invalid:
        processor.process_with_template(job, template, b"template", **call)
    assert invalid.value.code is ConversionErrorCode.VALIDATION

    objects.get.side_effect = ObjectNotFoundError
    with pytest.raises(ConversionError) as missing:
        processor.process_with_template(job, template, b"template", **call)
    assert missing.value.code is ConversionErrorCode.SOURCE_INTEGRITY

    with pytest.raises(JobProcessingCancelled):
        processor.process_with_template(
            job,
            template,
            b"template",
            cancelled=_Cancellation(True),
            deadline_monotonic=None,
            progress=mocker.Mock(),
        )


def test_processor_maps_active_docx_engine_interruption_to_worker_cancellation(
    mocker,
) -> None:
    source = b"# Blocking\n"
    job = _job(JobOutput.DOCX, source)
    processor, _objects, docx, _pdf = _processor(mocker, source)
    docx.convert.side_effect = ConversionError(
        ConversionErrorCode.PANDOC_FAILURE, "Pandoc conversion was interrupted."
    )

    with pytest.raises(JobProcessingCancelled):
        processor.process_with_template(
            job,
            _template(job, b"template"),
            b"template",
            cancelled=_Cancellation(False, False, True),
            deadline_monotonic=None,
            progress=mocker.Mock(),
        )


@pytest.mark.parametrize("tamper", ["hash", "size", "filename_kind", "content_kind"])
def test_processor_rejects_every_frozen_source_integrity_mismatch(
    mocker, tamper: str
) -> None:
    source = b"# Immutable\n"
    job = _job(JobOutput.DOCX, source)
    if tamper == "hash":
        object.__setattr__(job, "source_sha256", "f" * 64)
    elif tamper == "size":
        object.__setattr__(job, "source_size", len(source) + 1)
    elif tamper == "filename_kind":
        object.__setattr__(job, "source_filename", "source.zip")
    else:
        object.__setattr__(job, "source_kind", SourceKind.ARCHIVE)
        object.__setattr__(job, "source_filename", "source.zip")
    processor, _objects, _docx, _pdf = _processor(mocker, source)

    with pytest.raises(ConversionError) as caught:
        processor.process_with_template(
            job,
            _template(job, b"template"),
            b"template",
            cancelled=_Cancellation(),
            deadline_monotonic=None,
            progress=mocker.Mock(),
        )

    assert caught.value.code is ConversionErrorCode.SOURCE_INTEGRITY


def test_production_processor_assembles_locked_adapters_and_manifest(
    mocker, tmp_path: Path
) -> None:
    manifest = tmp_path / "font-manifest.json"
    manifest.write_bytes(b'{"fonts":[]}')
    settings = Settings(
        initial_admin_username="admin",
        initial_admin_password="test-" + "password",
        conversion_upload_max_bytes=1_000_000,
        conversion_request_max_bytes=1_100_000,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3600,
        storage_profile="standalone",
        standalone_data_directory=tmp_path / "data",
        **template_settings(conversion_font_manifest_path=manifest),
    )

    processor = build_production_processor(settings, mocker.Mock())

    assert isinstance(processor, ProductionTemplateAwareProcessor)
    assert (
        processor._traceability.font_manifest_sha256
        == hashlib.sha256(manifest.read_bytes()).hexdigest()
    )

    manifest.unlink()
    with pytest.raises(ConfigurationError, match="font manifest"):
        build_production_processor(settings, mocker.Mock())
