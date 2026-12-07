"""Unit coverage for HTML and ODT branches of the production processor."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from markweave.config import Settings
from markweave.conversion.archive import ArchiveLimits
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.html_output import HTML_TEMPLATE_WARNING
from markweave.conversion.images import ImageLimits
from markweave.conversion.libreoffice import ODT_SVG_FALLBACK_WARNING
from markweave.conversion.processor import (
    ProcessorTraceability,
    ProductionTemplateAwareProcessor,
    build_document_engines,
)
from markweave.jobs.errors import JobProcessingCancelled
from markweave.jobs.models import JobOutput, JobStep, SourceKind
from tests.settings import template_settings
from tests.unit.conversion.test_processor import _Cancellation, _job, _template

pytestmark = pytest.mark.unit


def _processor(mocker, source: bytes, *, html: bool = True):
    objects = mocker.Mock()
    objects.get.return_value = source
    docx = mocker.Mock()
    docx.convert.return_value = b"docx"
    html_service = mocker.Mock()
    html_service.convert.return_value = b"<html>"
    pdf = mocker.Mock()
    pdf.convert_odt.return_value = b"odt"
    pdf.version = "26.2.5.2"
    processor = ProductionTemplateAwareProcessor(
        objects=objects,
        docx=docx,
        pdf=pdf,
        html=html_service if html else None,
        archive_limits=ArchiveLimits(1000, 10, 1000, 2000, 100, 1000, 3),
        image_limits=ImageLimits(1000, 100, 100, 10_000, 100, 10),
        traceability=ProcessorTraceability("0.1.0", "1", "commonmark_x", "5" * 64),
    )
    return processor, docx, html_service, pdf


def test_html_job_uses_html_writer_without_word_reference(mocker) -> None:
    source = b"# Frozen\n"
    options = DocumentOptions(True, 2, True)
    job = replace(_job(JobOutput.HTML, source), document_options=options)
    processor, docx, html, pdf = _processor(mocker, source)

    def convert(*_args, warnings, **_kwargs):
        warnings.append("[image_resized] One image was resized.")
        return b"<html>"

    html.convert.side_effect = convert
    progress = mocker.Mock()
    result = processor.process_with_template(
        job,
        _template(job, b"template"),
        b"template",
        cancelled=_Cancellation(),
        deadline_monotonic=None,
        progress=progress,
    )

    assert result.content == b"<html>"
    assert result.warnings == (
        HTML_TEMPLATE_WARNING,
        "[image_resized] One image was resized.",
    )
    assert html.convert.call_args.args[1] is None
    assert html.convert.call_args.kwargs["document_options"] == options
    docx.convert.assert_not_called()
    pdf.convert.assert_not_called()
    pdf.convert_odt.assert_not_called()
    progress.assert_called_with(JobStep.PUBLISHING, 95)
    assert result.progress_manifest is not None
    manifest = json.loads(result.progress_manifest)
    assert manifest["schema_version"] == 3
    assert manifest["output_format"] == "html"
    assert manifest["output_html_sha256"] == hashlib.sha256(b"<html>").hexdigest()
    assert "output_docx_sha256" not in manifest


def test_html_job_without_template_or_options_has_no_warning_or_manifest(
    mocker,
) -> None:
    source = b"# Frozen\n"
    job = replace(
        _job(JobOutput.HTML, source), template_id=None, template_version_id=None
    )
    processor, _docx, _html, _pdf = _processor(mocker, source)
    result = processor.process_with_template(
        job,
        None,
        None,
        cancelled=_Cancellation(),
        deadline_monotonic=None,
        progress=mocker.Mock(),
    )
    assert result.content == b"<html>"
    assert result.warnings == ()
    assert result.progress_manifest is None


def test_html_job_requires_the_html_engine(mocker) -> None:
    source = b"# Frozen\n"
    job = _job(JobOutput.HTML, source)
    processor, _docx, _html, _pdf = _processor(mocker, source, html=False)
    with pytest.raises(ConversionError) as captured:
        processor.process_with_template(
            job,
            _template(job, b"template"),
            b"template",
            cancelled=_Cancellation(),
            deadline_monotonic=None,
            progress=mocker.Mock(),
        )
    assert captured.value.code is ConversionErrorCode.PANDOC_UNAVAILABLE


@pytest.mark.parametrize(
    ("cancelled", "expected"),
    [((False, False, True), JobProcessingCancelled), ((), ConversionError)],
)
def test_html_engine_failure_respects_worker_cancellation(
    mocker, cancelled: tuple[bool, ...], expected: type[Exception]
) -> None:
    source = b"# Frozen\n"
    job = _job(JobOutput.HTML, source)
    processor, _docx, html, _pdf = _processor(mocker, source)
    html.convert.side_effect = ConversionError(
        ConversionErrorCode.INVALID_HTML, "invalid"
    )
    with pytest.raises(expected):
        processor.process_with_template(
            job,
            _template(job, b"template"),
            b"template",
            cancelled=_Cancellation(*cancelled),
            deadline_monotonic=None,
            progress=mocker.Mock(),
        )


@pytest.mark.parametrize(
    ("options", "kind", "confirmed", "populate", "confirmed_export"),
    [
        (None, SourceKind.MARKDOWN, False, False, False),
        (DocumentOptions(True, 2, False), SourceKind.MARKDOWN, True, True, False),
        (DocumentOptions(False, None, True), SourceKind.ARCHIVE, True, False, True),
    ],
)
def test_odt_job_exports_the_template_styled_docx(  # noqa: PLR0913, PLR0917 - matrix
    mocker,
    options: DocumentOptions | None,
    kind: SourceKind,
    confirmed: bool,
    populate: bool,
    confirmed_export: bool,
) -> None:
    archive = kind is SourceKind.ARCHIVE
    source = b"PK\x03\x04payload" if archive else b"# Frozen\n"
    job = replace(
        _job(
            JobOutput.ODT,
            source,
            filename="source.zip" if archive else "source.md",
            kind=kind,
        ),
        document_options=options,
        large_archive_confirmed=confirmed,
    )
    processor, docx, html, pdf = _processor(mocker, source)
    if kind is SourceKind.ARCHIVE:
        mocker.patch.object(
            processor, "_convert_docx", return_value=(b"docx", ("[w] x",))
        )

    def export(*_args, warnings, **_kwargs):
        warnings.append(ODT_SVG_FALLBACK_WARNING)
        return b"odt"

    pdf.convert_odt.side_effect = export
    deadline = 123.0
    result = processor.process_with_template(
        job,
        _template(job, b"template"),
        b"template",
        cancelled=_Cancellation(),
        deadline_monotonic=deadline,
        progress=mocker.Mock(),
    )

    assert result.content == b"odt"
    html.convert.assert_not_called()
    pdf.convert.assert_not_called()
    assert pdf.convert_odt.call_args.args[0] == b"docx"
    assert pdf.convert_odt.call_args.kwargs == {
        "deadline_monotonic": deadline,
        "large_archive_confirmed": confirmed_export,
        "populate_indexes": populate,
        "warnings": [ODT_SVG_FALLBACK_WARNING],
    }
    assert result.warnings[-1] == ODT_SVG_FALLBACK_WARNING
    if kind is SourceKind.MARKDOWN:
        assert docx.convert.call_args.args[1] == b"template"
    if options is None:
        assert result.progress_manifest is None
        return
    assert result.progress_manifest is not None
    manifest = json.loads(result.progress_manifest)
    assert manifest["output_format"] == "odt"
    assert manifest["output_odt_sha256"] == hashlib.sha256(b"odt").hexdigest()
    assert manifest["source_docx_sha256"] == hashlib.sha256(b"docx").hexdigest()
    assert manifest["libreoffice_version"] == "26.2.5.2"


def test_odt_job_stops_when_cancelled_after_export(mocker) -> None:
    source = b"# Frozen\n"
    job = _job(JobOutput.ODT, source)
    processor, _docx, _html, pdf = _processor(mocker, source)
    probe = mocker.Mock(return_value=False)

    def export(*_args, **_kwargs):
        probe.return_value = True
        return b"odt"

    pdf.convert_odt.side_effect = export
    with pytest.raises(JobProcessingCancelled):
        processor.process_with_template(
            job,
            _template(job, b"template"),
            b"template",
            cancelled=probe,
            deadline_monotonic=None,
            progress=mocker.Mock(),
        )


@pytest.mark.parametrize(("configured", "expected"), [(None, 5_000), (700, 700)])
def test_document_engines_bound_html_by_its_own_or_the_pdf_limit(
    mocker, tmp_path: Path, configured: int | None, expected: int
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
        conversion_html_max_bytes=configured,
        **template_settings(
            conversion_font_manifest_path=manifest, conversion_pdf_max_bytes=5_000
        ),
    )
    html = mocker.patch("markweave.conversion.processor.PandocHtmlConverter")

    engines = build_document_engines(
        settings, libreoffice_version="26.2.5.2", environment={}
    )

    assert html.call_args.kwargs == {"max_output_bytes": expected}
    assert engines.html is not engines.docx
