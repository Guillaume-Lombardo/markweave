"""Unit coverage for conversion job invariants."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from markweave.conversion.errors import ConversionErrorDetail
from markweave.http.responses import conversion_response
from markweave.jobs.models import (
    ConversionJob,
    JobFailure,
    JobOutput,
    JobProcessResult,
    JobState,
    JobStep,
    TemplateMode,
    result_object_id,
)

pytestmark = pytest.mark.unit
NOW = datetime(2026, 8, 24, tzinfo=UTC)


def job(**changes: object) -> ConversionJob:
    base = ConversionJob(
        id=uuid4(),
        owner_id=uuid4(),
        source_object_id=uuid4(),
        template_id=uuid4(),
        template_version_id=uuid4(),
        output=JobOutput.PDF,
        component_versions=(("md-converter", "0.1.0"),),
        state=JobState.QUEUED,
        step=JobStep.QUEUED,
        progress=0,
        request_digest="1" * 64,
        idempotency_digest=None,
        created_at=NOW,
        updated_at=NOW,
    )
    return replace(base, **changes)


def test_job_accepts_valid_queued_running_succeeded_and_failed_snapshots() -> None:
    assert not job().terminal
    assert not job(
        state=JobState.RUNNING,
        step=JobStep.VALIDATING,
        attempt=1,
        lease_owner="worker-1",
        lease_token=uuid4(),
        lease_expires_at=NOW + timedelta(seconds=10),
        heartbeat_at=NOW,
    ).terminal
    assert job(
        state=JobState.SUCCEEDED,
        step=JobStep.COMPLETE,
        progress=100,
        result_object_id=uuid4(),
        expires_at=NOW + timedelta(days=1),
    ).terminal


def test_job_accepts_pandoc_default_and_rejects_partial_template_pair() -> None:
    assert (
        job(template_id=None, template_version_id=None).template_mode
        is TemplateMode.PANDOC_DEFAULT
    )
    with pytest.raises(ValueError, match="both be present or both be absent"):
        job(template_id=None)
    assert job(
        state=JobState.FAILED,
        error_code="CONVERSION_FAILED",
        error_message="Conversion failed.",
        expires_at=NOW + timedelta(days=1),
    ).terminal
    assert job(
        state=JobState.FAILED,
        error_code="validation",
        error_message="Markdown input contains raw HTML.",
        error_detail="raw_html",
        expires_at=NOW + timedelta(days=1),
    ).terminal


@pytest.mark.parametrize(
    "changes",
    (
        {"progress": -1},
        {"progress": 101},
        {"attempt": -1},
        {"state": JobState.RUNNING},
        {"lease_owner": "worker"},
        {"state": JobState.SUCCEEDED, "progress": 100},
        {"result_object_id": uuid4()},
        {"state": JobState.FAILED},
        {"error_code": "PRIVATE", "error_message": "private"},
        {"error_detail": "raw_html"},
        {"created_at": NOW.replace(tzinfo=None)},
    ),
)
def test_job_rejects_invalid_snapshots(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        job(**changes)


@pytest.mark.parametrize("detail", [None, *ConversionErrorDetail])
def test_failed_job_accepts_registered_error_details(
    detail: ConversionErrorDetail | None,
) -> None:
    value = detail.value if detail is not None else None
    failed = job(
        state=JobState.FAILED,
        error_code="validation",
        error_message="Conversion failed validation.",
        error_detail=value,
    )
    assert failed.error_detail == value


def test_failed_job_rejects_unregistered_error_detail() -> None:
    with pytest.raises(ValueError, match="Job error detail is invalid"):
        job(
            state=JobState.FAILED,
            error_code="validation",
            error_message="Conversion failed validation.",
            error_detail="unknown_detail",
        )


def _failure(detail: str | None) -> JobFailure:
    return JobFailure(
        uuid4(),
        "worker-1",
        uuid4(),
        "template_integrity",
        "[required_styles] Template is missing required styles or layouts.",
        NOW,
        NOW + timedelta(days=1),
        detail=detail,
    )


@pytest.mark.parametrize("detail", [None, *ConversionErrorDetail])
def test_job_failure_accepts_registered_error_details(
    detail: ConversionErrorDetail | None,
) -> None:
    value = detail.value if detail is not None else None
    assert _failure(value).detail == value


def test_job_failure_rejects_unregistered_error_detail() -> None:
    failure = _failure(ConversionErrorDetail.TEMPLATE_REQUIRED_STYLES.value)
    with pytest.raises(ValueError, match="Job error detail is invalid"):
        _failure("unregistered_detail")
    with pytest.raises(ValueError, match="Job error detail is invalid"):
        replace(failure, detail="unregistered_detail")


def test_attempt_result_identifiers_are_distinct_and_component_versions_are_strict() -> (
    None
):
    job_id = uuid4()
    assert result_object_id(job_id, 1) != result_object_id(job_id, 2)
    assert result_object_id(job_id, 1) == result_object_id(job_id, 1)
    with pytest.raises(ValueError, match="positive"):
        result_object_id(job_id, 0)
    with pytest.raises(ValueError, match="sorted"):
        job(component_versions=(("pandoc", "3.10.2"), ("app", "0.1.0")))
    with pytest.raises(ValueError, match="unique"):
        job(component_versions=(("app", "0.1.0"), ("app", "0.2.0")))


def test_process_result_requires_complete_valid_template_evidence() -> None:
    assert (
        JobProcessResult(
            b"result", template_version="7", template_sha256="a" * 64
        ).template_version
        == "7"
    )
    with pytest.raises(ValueError, match="must be complete"):
        JobProcessResult(b"result", template_version="7")
    with pytest.raises(ValueError, match="version is invalid"):
        JobProcessResult(b"result", template_version="", template_sha256="a" * 64)
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        JobProcessResult(b"result", template_version="7", template_sha256="A" * 64)


def test_conversion_response_exposes_error_detail_only_when_present() -> None:
    failed = job(
        state=JobState.FAILED,
        error_code="validation",
        error_message="Markdown input contains raw HTML.",
        expires_at=NOW + timedelta(days=1),
    )
    body = conversion_response(failed).model_dump(mode="json")
    assert body["error_code"] == "validation"
    assert "error_detail" not in body
    detailed = conversion_response(replace(failed, error_detail="raw_html"))
    assert detailed.model_dump(mode="json")["error_detail"] == "raw_html"
