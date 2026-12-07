"""Traceability manifest validation for self-contained HTML and ODT results."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import Any

import pytest

from markweave.conversion.document_options import DocumentOptions
from markweave.jobs.models import JobOutput
from markweave.jobs.worker_publication import _validated_manifest
from tests.unit.jobs.test_job_worker import (
    running_job,
    traceability_manifest_v2,
    versioned_result,
)

pytestmark = pytest.mark.unit
_OPTIONS = DocumentOptions(True, 2, False)
_PDF_ONLY = (
    "export_filter",
    "libreoffice_version",
    "output_pdf_bytes",
    "output_pdf_sha256",
    "pages",
    "source_docx_sha256",
)


def _manifest(output: JobOutput, **changes: Any) -> bytes:
    decoded = json.loads(traceability_manifest_v2("versioned"))
    decoded["schema_version"] = 3
    decoded["document_options"] = _OPTIONS.as_dict()
    for name in _PDF_ONLY:
        if output is not JobOutput.ODT or name not in {
            "libreoffice_version",
            "source_docx_sha256",
        }:
            del decoded[name]
    decoded["output_format"] = output.value
    decoded[f"output_{output.value}_sha256"] = hashlib.sha256(b"result").hexdigest()
    for name, value in changes.items():
        if value is None:
            decoded.pop(name, None)
        else:
            decoded[name] = value
    return json.dumps(decoded, sort_keys=True, separators=(",", ":")).encode()


@pytest.mark.parametrize("output", [JobOutput.HTML, JobOutput.ODT])
def test_single_output_manifest_is_bound_to_its_format_and_content(
    output: JobOutput,
) -> None:
    job = replace(running_job(), output=output, document_options=_OPTIONS)
    manifest = _manifest(output)
    assert _validated_manifest(job, versioned_result(b"result", manifest)) == manifest
    assert (
        _validated_manifest(
            replace(job, document_options=None), versioned_result(b"result", None)
        )
        is None
    )


@pytest.mark.parametrize(
    ("output", "changes"),
    [
        (JobOutput.HTML, {"output_format": "docx"}),
        (JobOutput.HTML, {"output_html_sha256": "0" * 64}),
        (JobOutput.HTML, {"output_docx_sha256": "0" * 64}),
        (JobOutput.HTML, {"libreoffice_version": "26.2.5.2"}),
        (JobOutput.HTML, {"font_manifest_sha256": "invalid"}),
        (JobOutput.HTML, {"schema_version": 4}),
        (JobOutput.ODT, {"source_docx_sha256": "invalid"}),
        (JobOutput.ODT, {"libreoffice_version": ""}),
        (JobOutput.ODT, {"libreoffice_version": 7}),
        (JobOutput.ODT, {"libreoffice_version": None}),
        (JobOutput.ODT, {"output_odt_sha256": "0" * 64}),
    ],
)
def test_single_output_manifest_rejects_mismatched_evidence(
    output: JobOutput, changes: dict[str, Any]
) -> None:
    job = replace(running_job(), output=output, document_options=_OPTIONS)
    with pytest.raises(RuntimeError, match="traceability manifest"):
        _validated_manifest(
            job, versioned_result(b"result", _manifest(output, **changes))
        )


@pytest.mark.parametrize("output", [JobOutput.HTML, JobOutput.ODT])
def test_single_output_manifest_requires_frozen_document_options(
    output: JobOutput,
) -> None:
    job = replace(running_job(), output=output, document_options=None)
    with pytest.raises(RuntimeError, match="invalid traceability manifest"):
        _validated_manifest(job, versioned_result(b"result", _manifest(output)))
