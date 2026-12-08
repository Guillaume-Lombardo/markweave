"""Deterministic unit coverage for the final-image service E2E driver."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import stat
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pytest_mock import MockerFixture

from markweave.templates.errors import (
    TemplateValidationError,
    TemplateValidationErrorCode,
)
from markweave.templates.validation import (
    APPROVED_FONT_POLICY,
    TemplateFontDeclaration,
    TemplateLimits,
    validate_template,
)
from tests.e2e import service_workflow as workflow


def identifier() -> str:
    return str(uuid.uuid4())


def checkpoint() -> dict[str, str]:
    job_id = identifier()
    return {
        "schema": "t59-service-checkpoint-v2",
        "profile": "standalone",
        "owner": "e2e-admin",
        "location": f"/api/v1/conversions/{job_id}",
        "output": "both",
        "job_id": job_id,
        "correlation_id": identifier(),
        "template_id": identifier(),
        "template_version_id": identifier(),
        "result_sha256": "a" * 64,
        "policy_user_idle_minutes": "25",
        "policy_admin_idle_minutes": "10",
        "policy_revision": "2",
        "policy_audit_id": identifier(),
        "policy_audit_actor_id": identifier(),
        "policy_audit_operation": "idle_session_policy_update",
        "policy_audit_created_at": "2026-09-01T12:00:00+00:00",
        "policy_audit_old_user_idle_minutes": "30",
        "policy_audit_old_admin_idle_minutes": "15",
        "policy_audit_new_user_idle_minutes": "25",
        "policy_audit_new_admin_idle_minutes": "10",
        "policy_audit_revision": "2",
    }


def legacy_checkpoint() -> dict[str, str]:
    payload = checkpoint()
    return {
        key: value for key, value in payload.items() if not key.startswith("policy_")
    } | {"schema": "t21-service-checkpoint-v1"}


@pytest.mark.unit
def test_service_client_requires_safe_absolute_http_url() -> None:
    client = workflow.ServiceClient("https://example.test/service")
    assert client._prefix == "/service"
    for invalid in ("example.test", "ftp://example.test", "https:///missing"):
        with pytest.raises(ValueError, match="absolute HTTP"):
            workflow.ServiceClient(invalid)
    with pytest.raises(ValueError, match="query or fragment"):
        workflow.ServiceClient("https://example.test/?secret=no")


@pytest.mark.unit
def test_short_absolute_final_image_scenario_performs_no_policy_update(mocker) -> None:
    client = mocker.Mock()
    client.request.side_effect = (
        workflow.HttpResult(200, {}, b"{}", ()),
        workflow.HttpResult(
            401,
            {},
            b'{"error":{"code":"AUTHENTICATION_REQUIRED","message":"required"}}',
            (),
        ),
    )
    constructor = mocker.patch.object(workflow, "ServiceClient", return_value=client)
    sleep = mocker.patch.object(workflow.time, "sleep")
    arguments = argparse.Namespace(
        base_url="http://service.test",
        admin_username="admin",
        admin_password="password",  # noqa: S106 - test-only credential
    )

    workflow.verify_session_expiration(arguments)

    constructor.assert_called_once_with("http://service.test")
    client.login.assert_called_once_with("admin", "password")
    assert [call.args for call in client.request.call_args_list] == [
        ("GET", "/api/v1/session"),
        ("GET", "/api/v1/session"),
    ]
    sleep.assert_called_once_with(3)


@pytest.mark.unit
def test_parser_preserves_every_worker_metrics_endpoint() -> None:
    arguments = workflow.build_parser().parse_args(
        [
            "exercise",
            "--base-url",
            "https://api.test",
            "--profile",
            "distributed",
            "--worker-metrics-url",
            "https://worker-one.test/metrics",
            "--worker-metrics-url",
            "https://worker-two.test/metrics",
        ]
    )
    assert arguments.worker_metrics_url == [
        "https://worker-one.test/metrics",
        "https://worker-two.test/metrics",
    ]


@pytest.mark.unit
@pytest.mark.parametrize("attempt", (1, 3))
def test_recovery_rejects_missing_or_duplicate_reclaims(attempt: int) -> None:
    with pytest.raises(workflow.WorkflowFailure, match="reclaimed exactly once"):
        workflow.validate_recovery_attempt({"attempt": attempt}, previous_attempt=1)


@pytest.mark.unit
def test_recovery_accepts_exactly_one_reclaim() -> None:
    workflow.validate_recovery_attempt({"attempt": 2}, previous_attempt=1)


@pytest.mark.unit
def test_conversion_artifact_is_private_and_bounded_to_job_identity(
    tmp_path: Path,
) -> None:
    job_id = identifier()
    workflow.retain_conversion_artifact(
        tmp_path, job_id=job_id, output="both", content=b"synthetic result"
    )
    directory = tmp_path / "conversion-results"
    artifact = directory / f"{job_id}.zip"
    assert artifact.read_bytes() == b"synthetic result"
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(artifact.stat().st_mode) == 0o600


@pytest.mark.unit
def test_expect_reports_only_status_and_stable_code() -> None:
    result = workflow.HttpResult(
        409,
        {},
        b'{"error":{"code":"CONVERSION_CONFLICT","message":"private body"}}',
        (),
    )
    with pytest.raises(workflow.WorkflowFailure) as failure:
        workflow.expect(result, 202, "submit")
    assert str(failure.value) == (
        "submit: HTTP 409, expected 202, code CONVERSION_CONFLICT"
    )
    assert "private body" not in str(failure.value)


@pytest.mark.unit
def test_json_request_forwards_template_precondition_before_auth_check(
    mocker: MockerFixture,
) -> None:
    client = mocker.Mock(spec=workflow.ServiceClient)
    client.request.return_value = workflow.HttpResult(
        403,
        {},
        b'{"error":{"code":"FORBIDDEN","message":"safe"}}',
        (),
    )
    result = workflow.json_request(
        client,
        "PATCH",
        f"/api/v1/templates/{identifier()}",
        {"name": "Forbidden", "description": "Forbidden"},
        expected=403,
        operation="owner denial",
        headers={"If-Match": 'W/"template-revision-1"'},
    )
    assert workflow.error_payload(result)["code"] == "FORBIDDEN"
    assert client.request.call_args.kwargs["headers"] == {
        "If-Match": 'W/"template-revision-1"'
    }
    assert client.request.call_args.kwargs["mutate"] is True


@pytest.mark.unit
def test_submission_contract_is_isolated_under_concurrent_validation() -> None:
    submissions: list[tuple[dict[str, Any], str, str]] = []
    for _index in range(100):
        job_id = identifier()
        correlation = identifier()
        submissions.append(
            (
                {"id": job_id, "correlation_id": correlation},
                f"/api/v1/conversions/{job_id}",
                correlation,
            )
        )

    def validate(submission: tuple[dict[str, Any], str, str]) -> None:
        job, location, correlation = submission
        workflow.validate_submission_contract(job, location, correlation)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(validate, submission) for submission in submissions]
    assert all(future.result() is None for future in futures)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("location", "correlation", "job_correlation", "message"),
    (
        ("", "valid", "valid", "Location header is missing"),
        ("/wrong", "valid", "valid", "Location does not match job identity"),
        ("expected", "", "valid", "correlation header is missing"),
        ("expected", "not-a-uuid", "not-a-uuid", "correlation UUID is invalid"),
        (
            "expected",
            "00000000-0000-1000-8000-000000000001",
            "00000000-0000-1000-8000-000000000001",
            "correlation UUID is not version 4",
        ),
        (
            "expected",
            "generated",
            "different",
            "durable correlation identifiers differ",
        ),
    ),
)
def test_submission_contract_reports_each_invariant_precisely(
    location: str, correlation: str, job_correlation: str, message: str
) -> None:
    job_id = identifier()
    generated = identifier()
    resolved_location = (
        f"/api/v1/conversions/{job_id}" if location == "expected" else location
    )
    resolved_correlation = generated if correlation == "generated" else correlation
    resolved_job_correlation = (
        generated if job_correlation == "valid" else job_correlation
    )
    with pytest.raises(workflow.WorkflowFailure, match=message):
        workflow.validate_submission_contract(
            {"id": job_id, "correlation_id": resolved_job_correlation},
            resolved_location,
            resolved_correlation,
        )


@pytest.mark.unit
def test_checkpoint_round_trip_is_content_free_and_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    expected = checkpoint()
    workflow.write_state(path, expected)
    assert workflow.read_state(path, expected_profile="standalone") == expected
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    rendered = path.read_text(encoding="utf-8")
    assert "password" not in rendered
    assert "source content" not in rendered

    legacy = legacy_checkpoint()
    workflow.write_state(path, legacy)
    assert workflow.read_state(path, expected_profile="standalone") == legacy


@pytest.mark.unit
def test_checkpoint_rejects_profile_schema_and_identifier_changes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state.json"
    payload = checkpoint()
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(workflow.WorkflowFailure, match="profile or version"):
        workflow.read_state(path, expected_profile="distributed")
    payload["job_id"] = "../private"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(workflow.WorkflowFailure, match="location mismatch"):
        workflow.read_state(path, expected_profile="standalone")
    payload = checkpoint() | {"secret": "must-not-be-accepted"}
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(workflow.WorkflowFailure, match="invalid schema"):
        workflow.read_state(path, expected_profile="standalone")


@pytest.mark.unit
def test_recovery_state_requires_exact_durable_identity(tmp_path: Path) -> None:
    job_id = identifier()
    expected = {
        "schema": "t21-service-recovery-v1",
        "profile": "distributed",
        "location": f"/api/v1/conversions/{job_id}",
        "output": "docx",
        "job_id": job_id,
        "correlation_id": identifier(),
        "attempt": "1",
    }
    path = tmp_path / "recovery.json"
    workflow.write_state(path, expected)
    assert (
        workflow.read_recovery_state(path, expected_profile="distributed") == expected
    )
    expected["attempt"] = "not-an-integer"
    path.write_text(json.dumps(expected), encoding="utf-8")
    with pytest.raises(workflow.WorkflowFailure, match="durable identity"):
        workflow.read_recovery_state(path, expected_profile="distributed")


@pytest.mark.unit
def test_docx_validation_accepts_required_parts_and_rejects_other_bytes() -> None:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name in ("[Content_Types].xml", "_rels/.rels", "word/document.xml"):
            archive.writestr(name, b"safe")
    workflow.validate_docx(output.getvalue(), "test document")
    with pytest.raises(workflow.WorkflowFailure, match="invalid OpenXML"):
        workflow.validate_docx(b"not a ZIP", "test document")


def pdf_result_client(
    mocker: MockerFixture, job: dict[str, Any], manifest: dict[str, Any]
) -> tuple[Any, bytes]:
    pdf = b"%PDF-compatible"
    manifest |= {
        "output_format": "pdf",
        "output_pdf_sha256": hashlib.sha256(pdf).hexdigest(),
        "output_pdf_bytes": len(pdf),
    }
    client = mocker.Mock(spec=workflow.ServiceClient)
    client.request.side_effect = (
        workflow.HttpResult(200, {"cache-control": "private, no-store"}, pdf, ()),
        workflow.HttpResult(200, {}, json.dumps(manifest).encode(), ()),
    )
    return client, pdf


@pytest.mark.unit
def test_result_validation_accepts_strict_legacy_versioned_manifest(
    mocker: MockerFixture,
) -> None:
    template_id = identifier()
    job = {"id": identifier(), "template_id": template_id}
    client, _pdf = pdf_result_client(
        mocker,
        job,
        {
            "schema_version": 1,
            "template_id": template_id,
            "template_version": "3",
            "template_sha256": "a" * 64,
        },
    )

    workflow.validate_result(client, job, "pdf")


@pytest.mark.unit
@pytest.mark.parametrize("template_mode", ("pandoc-default", "versioned"))
def test_result_validation_rejects_legacy_manifest_for_current_job(
    mocker: MockerFixture, template_mode: str
) -> None:
    job = {
        "id": identifier(),
        "template_mode": template_mode,
        "template_id": None,
    }
    client, _pdf = pdf_result_client(
        mocker,
        job,
        {
            "schema_version": 1,
            "template_id": identifier(),
            "template_version": "3",
            "template_sha256": "a" * 64,
        },
    )

    with pytest.raises(workflow.WorkflowFailure, match="manifest invariants mismatch"):
        workflow.validate_result(client, job, "pdf")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("schema_version", "job_template_mode"),
    ((True, None), (1.0, None), (2.0, "versioned")),
)
def test_result_validation_rejects_non_integer_manifest_schema(
    mocker: MockerFixture,
    schema_version: object,
    job_template_mode: str | None,
) -> None:
    template_id = identifier()
    job: dict[str, Any] = {"id": identifier(), "template_id": template_id}
    manifest: dict[str, Any] = {
        "schema_version": schema_version,
        "template_id": template_id,
        "template_version": "3",
        "template_sha256": "a" * 64,
    }
    if job_template_mode is not None:
        job["template_mode"] = job_template_mode
        manifest["template_mode"] = job_template_mode
    client, _pdf = pdf_result_client(mocker, job, manifest)

    with pytest.raises(workflow.WorkflowFailure, match="manifest invariants mismatch"):
        workflow.validate_result(client, job, "pdf")


@pytest.mark.unit
def test_result_validation_rejects_mixed_v1_v2_manifest(
    mocker: MockerFixture,
) -> None:
    template_id = identifier()
    job = {"id": identifier(), "template_id": template_id}
    client, _pdf = pdf_result_client(
        mocker,
        job,
        {
            "schema_version": 1,
            "template_mode": "versioned",
            "template_id": template_id,
            "template_version": "3",
            "template_sha256": "a" * 64,
        },
    )

    with pytest.raises(workflow.WorkflowFailure, match="manifest invariants mismatch"):
        workflow.validate_result(client, job, "pdf")


@pytest.mark.unit
def test_final_image_template_rejection_fixtures_have_exact_categories() -> None:
    encoded = Path("examples/quickstart-template.docx.base64").read_bytes()
    template = base64.b64decode(b"".join(encoded.splitlines()), validate=True)
    limits = TemplateLimits(
        1_000_000,
        2_000,
        1_000_000,
        2_000_000,
        200.0,
        250_000,
        100,
        500_000,
        64,
        128,
    )

    fixtures = workflow.template_rejection_fixtures(template)
    assert set(fixtures) == {
        "active_content",
        "external_relationship",
        "required_styles",
        "font_contract",
    }
    for category, (candidate, fonts) in fixtures.items():
        with pytest.raises(TemplateValidationError) as captured:
            validate_template(
                candidate,
                TemplateFontDeclaration(fonts),
                limits,
                APPROVED_FONT_POLICY,
            )
        assert captured.value.code is TemplateValidationErrorCode(category)


@pytest.mark.unit
def test_final_image_archive_failure_fixtures_are_deterministic_and_real() -> None:
    stored = workflow._zip_fixture(
        [("document.md", b"bounded marker")], compression=zipfile.ZIP_STORED
    )
    assert stored == workflow._zip_fixture(
        [("document.md", b"bounded marker")], compression=zipfile.ZIP_STORED
    )
    corrupted = workflow._corrupt_archive(stored, b"bounded marker")
    with (
        zipfile.ZipFile(io.BytesIO(corrupted)) as archive,
        pytest.raises(zipfile.BadZipFile, match="CRC"),
    ):
        archive.read("document.md")

    encrypted = workflow._encrypted_archive(
        workflow._zip_fixture([("document.md", b"safe")])
    )
    with zipfile.ZipFile(io.BytesIO(encrypted)) as archive:
        assert archive.getinfo("document.md").flag_bits & 1
    with (
        zipfile.ZipFile(io.BytesIO(encrypted)) as archive,
        pytest.raises(RuntimeError, match="encrypted"),
    ):
        archive.read("document.md")


@pytest.mark.unit
def test_final_image_runner_invokes_security_boundaries_for_each_profile() -> None:
    runner = Path("scripts/e2e/run.sh").read_text(encoding="utf-8")
    assert runner.count("service_workflow exercise-security-boundaries") == 1
    assert '--base-url "$base_url" --profile "$profile"' in runner
    assert '--template "$evidence_directory/template.docx"' in runner


@pytest.mark.unit
def test_disabled_origin_probe_reaches_authentication_for_each_origin(
    mocker: MockerFixture,
) -> None:
    client_type = mocker.patch("tests.e2e.service_workflow.ServiceClient")
    client_type.return_value.login.return_value = {"code": "INVALID_CREDENTIALS"}

    workflow.verify_disabled_login_origin(
        argparse.Namespace(base_url="http://127.0.0.1:8080")
    )

    assert client_type.call_count == 2
    assert [
        call.kwargs["origin"] for call in client_type.return_value.login.call_args_list
    ] == [
        "null",
        "https://attacker.invalid",
    ]


@pytest.mark.unit
def test_disabled_origin_probe_rejects_an_origin_policy_failure(
    mocker: MockerFixture,
) -> None:
    client_type = mocker.patch("tests.e2e.service_workflow.ServiceClient")
    client_type.return_value.login.return_value = {"code": "LOGIN_ORIGIN_INVALID"}

    with pytest.raises(workflow.WorkflowFailure, match="auth not reached"):
        workflow.verify_disabled_login_origin(
            argparse.Namespace(base_url="http://127.0.0.1:8080")
        )


@pytest.mark.unit
def test_real_engine_failure_sources_are_bounded_and_deterministic() -> None:
    mermaid = workflow.long_mermaid_source(8)
    assert mermaid.count(b"```mermaid") == 8
    assert len(mermaid) < 10_000
    assert mermaid == workflow.long_mermaid_source(8)
    multipage = workflow.multipage_markdown(400)
    assert multipage.count(b"Bounded final-image") == 400 * 8
    assert 50_000 < len(multipage) < 1_000_000
    assert multipage == workflow.multipage_markdown(400)


@pytest.mark.unit
def test_real_engine_failure_sources_reject_unbounded_counts() -> None:
    for diagrams in (0, 21):
        with pytest.raises(ValueError, match="diagram count"):
            workflow.long_mermaid_source(diagrams)
    for paragraphs in (99, 1_001):
        with pytest.raises(ValueError, match="paragraph count"):
            workflow.multipage_markdown(paragraphs)


@pytest.mark.unit
def test_terminal_cancellation_does_not_require_transient_request_flag() -> None:
    job_id = identifier()
    workflow.require_cancelled_terminal(
        {"id": job_id, "state": "cancelled", "cancel_requested": False},
        {"id": job_id, "state": "running", "cancel_requested": False},
    )
    with pytest.raises(workflow.WorkflowFailure, match="cancelled state missing"):
        workflow.require_cancelled_terminal(
            {"id": job_id, "state": "succeeded"},
            {"id": job_id, "state": "running"},
        )
    with pytest.raises(workflow.WorkflowFailure, match="durable identity changed"):
        workflow.require_cancelled_terminal(
            {"id": identifier(), "state": "cancelled"},
            {"id": job_id, "state": "running"},
        )


@pytest.mark.unit
def test_cli_validation_requires_command_inputs_and_positive_timeout(
    tmp_path: Path,
) -> None:
    parser = workflow.build_parser()
    missing_template = parser.parse_args(
        ["checkpoint", "--base-url", "http://service", "--profile", "standalone"]
    )
    with pytest.raises(SystemExit):
        workflow.validate_arguments(parser, missing_template)
    invalid_timeout = parser.parse_args(
        [
            "verify-recovery",
            "--base-url",
            "http://service",
            "--profile",
            "distributed",
            "--state-file",
            str(tmp_path / "state"),
            "--timeout-seconds",
            "0",
        ]
    )
    with pytest.raises(SystemExit):
        workflow.validate_arguments(parser, invalid_timeout)


@pytest.mark.unit
def test_failure_artifact_is_bounded_private_and_sanitized_by_caller(
    tmp_path: Path,
) -> None:
    workflow.write_failure_artifact(
        tmp_path, profile="standalone", message="safe failure" * 100
    )
    path = tmp_path / "service-failure.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["profile"] == "standalone"
    assert len(payload["message"]) == 300
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def _seed_arguments(tmp_path: Path) -> argparse.Namespace:
    template = tmp_path / "template.docx"
    template.write_bytes(b"docx")
    return argparse.Namespace(
        base_url="http://service.test",
        profile="distributed",
        template=template,
        state_file=tmp_path / "seed" / "state.json",
        admin_username="admin",
        admin_password="password",  # noqa: S106 - test-only credential
    )


@pytest.mark.unit
def test_browser_seed_recreates_fallback_and_policy_checkpoint(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    """A fresh browser shard gets the service phase's fallback and policy state."""
    client = mocker.Mock()
    template_id = identifier()
    create_template = mocker.patch.object(
        workflow, "create_template", return_value={"id": template_id}
    )
    client.request.side_effect = (
        workflow.HttpResult(204, {}, b"", ()),
        workflow.HttpResult(
            200,
            {"etag": '"policy-0"'},
            b'{"revision": 0, "user_idle_minutes": 30, "admin_idle_minutes": 15}',
            (),
        ),
    )
    json_request = mocker.patch.object(
        workflow, "json_request", return_value=workflow.HttpResult(200, {}, b"{}", ())
    )
    evidence = checkpoint()
    policy = {key: value for key, value in evidence.items() if key.startswith("policy")}
    mocker.patch.object(workflow, "checkpoint_policy_evidence", return_value=policy)
    mocker.patch.object(workflow, "ServiceClient", return_value=client)
    arguments = _seed_arguments(tmp_path)

    workflow.seed_browser_prerequisites(arguments)

    client.login.assert_called_once_with("admin", "password")
    assert create_template.call_args.args[:2] == (client, arguments.template)
    assert client.request.call_args_list[0].args == (
        "PUT",
        f"/api/v1/templates/{template_id}/system-fallback",
    )
    assert json_request.call_args.args[1:4] == (
        "PUT",
        "/api/v1/admin/session-policy",
        {"user_idle_minutes": 300, "admin_idle_minutes": 60},
    )
    assert json_request.call_args.kwargs["headers"] == {"If-Match": '"policy-0"'}
    state = json.loads(arguments.state_file.read_text(encoding="utf-8"))
    assert state == {
        "schema": "t135-browser-seed-v1",
        "profile": "distributed",
        "template_id": template_id,
        **policy,
    }
    assert stat.S_IMODE(arguments.state_file.stat().st_mode) == 0o600


@pytest.mark.unit
@pytest.mark.parametrize(
    ("policy", "headers", "message"),
    [
        (b'{"revision": 3}', {"etag": '"policy-3"'}, "deployment is not fresh"),
        (b'{"revision": 0}', {}, "ETag is missing"),
    ],
)
def test_browser_seed_requires_a_fresh_policy_baseline(
    mocker: MockerFixture,
    tmp_path: Path,
    policy: bytes,
    headers: dict[str, str],
    message: str,
) -> None:
    client = mocker.Mock()
    mocker.patch.object(workflow, "create_template", return_value={"id": identifier()})
    client.request.side_effect = (
        workflow.HttpResult(204, {}, b"", ()),
        workflow.HttpResult(200, headers, policy, ()),
    )
    mocker.patch.object(workflow, "ServiceClient", return_value=client)
    arguments = _seed_arguments(tmp_path)

    with pytest.raises(workflow.WorkflowFailure, match=message):
        workflow.seed_browser_prerequisites(arguments)
    assert not arguments.state_file.exists()


@pytest.mark.unit
def test_browser_seed_command_requires_template_and_state_file(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    parser = workflow.build_parser()
    for missing in (
        ["--state-file", str(tmp_path / "state.json")],
        ["--template", str(tmp_path / "missing.docx")],
    ):
        arguments = parser.parse_args(
            [
                "seed-browser-prerequisites",
                "--base-url",
                "http://service.test",
                "--profile",
                "standalone",
                *missing,
            ]
        )
        with pytest.raises(SystemExit):
            workflow.validate_arguments(parser, arguments)
    seed = mocker.patch.object(workflow, "seed_browser_prerequisites")
    template = tmp_path / "template.docx"
    template.write_bytes(b"docx")
    assert (
        workflow.main(
            [
                "seed-browser-prerequisites",
                "--base-url",
                "http://service.test",
                "--profile",
                "standalone",
                "--template",
                str(template),
                "--state-file",
                str(tmp_path / "state.json"),
            ]
        )
        == 0
    )
    seed.assert_called_once()


def _expiration_state(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    job_id = identifier()
    state = workflow.expiration_payload(
        profile="distributed",
        location=f"/api/v1/conversions/{job_id}",
        job={
            "id": job_id,
            "correlation_id": identifier(),
            "expires_at": "2026-10-21T10:01:00+00:00",
        },
    )
    path = tmp_path / "expiration.json"
    workflow.write_state(path, state)
    return path, state


def _job_result(recorded: dict[str, str], /, **changes: str) -> workflow.HttpResult:
    job = {
        "id": recorded["job_id"],
        "correlation_id": recorded["correlation_id"],
        "state": "expired",
        "expires_at": recorded["expires_at"],
        "updated_at": "2026-10-21T10:01:01+00:00",
    } | changes
    return workflow.HttpResult(200, {}, json.dumps(job).encode(), ())


def _clock(*seconds_after_deadline: float) -> Any:
    deadline = datetime.fromisoformat("2026-10-21T10:01:00+00:00")
    values = iter(seconds_after_deadline)
    last = [0.0]

    def now() -> datetime:
        last[0] = next(values, last[0])
        return deadline + timedelta(seconds=last[0])

    return now


@pytest.mark.unit
def test_expiration_state_round_trip_is_content_free_and_strict(
    tmp_path: Path,
) -> None:
    path, state = _expiration_state(tmp_path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert workflow.read_expiration_state(path, expected_profile="distributed") == (
        state
    )
    with pytest.raises(workflow.WorkflowFailure, match="profile or version"):
        workflow.read_expiration_state(path, expected_profile="standalone")
    for key, value, message in (
        ("location", "/api/v1/conversions/other", "location mismatch"),
        ("expires_at", "2026-10-21T10:01:00", "no time zone"),
        ("correlation_id", "not-a-uuid", "invalid durable identity"),
    ):
        workflow.write_state(path, state | {key: value})
        with pytest.raises(workflow.WorkflowFailure, match=message):
            workflow.read_expiration_state(path, expected_profile="distributed")
    workflow.write_state(path, state | {"extra": "value"})
    with pytest.raises(workflow.WorkflowFailure, match="invalid schema"):
        workflow.read_expiration_state(path, expected_profile="distributed")


@pytest.mark.unit
def test_verify_expiration_polls_until_expired_in_place_and_denies_the_result(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    path, state = _expiration_state(tmp_path)
    client = mocker.patch("tests.e2e.service_workflow.ServiceClient").return_value
    client.request.side_effect = [
        _job_result(state, state="succeeded"),
        _job_result(state),
        workflow.HttpResult(409, {}, b'{"error":{"code":"JOB_EXPIRED"}}', ()),
    ]
    sleep = mocker.Mock()

    workflow.verify_expiration(
        argparse.Namespace(
            base_url="http://service",
            profile="distributed",
            state_file=path,
            admin_username="e2e-admin",
            admin_password=identifier(),
        ),
        now=_clock(-5, -5, 2, 2),
        sleep=sleep,
    )

    sleep.assert_called_once_with(0.5)
    assert [call.args for call in client.request.call_args_list] == [
        ("GET", state["location"]),
        ("GET", state["location"]),
        ("GET", f"{state['location']}/result"),
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("responses", "clock", "message"),
    [
        (
            [{"state": "succeeded"}],
            (0, workflow.EXPIRATION_GRACE_SECONDS + 1),
            "did not expire in time",
        ),
        ([{"state": "failed"}], (0, 0), "left succeeded state"),
        ([{"correlation_id": str(uuid.UUID(int=1))}], (0, 0), "expire in place"),
        (
            [{"expires_at": "2026-10-21T10:02:00+00:00"}],
            (0, 0),
            "retention deadline changed",
        ),
        (
            [{"updated_at": "2026-10-21T10:00:59+00:00"}],
            (0, 0),
            "before its retention deadline",
        ),
        (
            [{"updated_at": "2026-10-21T10:01:31+00:00"}],
            (300, 300),
            "after its grace bound",
        ),
    ],
)
def test_verify_expiration_rejects_late_early_or_substituted_expiry(
    tmp_path: Path,
    mocker: MockerFixture,
    responses: list[dict[str, str]],
    clock: tuple[float, ...],
    message: str,
) -> None:
    path, state = _expiration_state(tmp_path)
    client = mocker.patch("tests.e2e.service_workflow.ServiceClient").return_value
    client.request.side_effect = [
        _job_result(state, **changes) for changes in responses
    ]

    with pytest.raises(workflow.WorkflowFailure, match=message):
        workflow.verify_expiration(
            argparse.Namespace(
                base_url="http://service",
                profile="distributed",
                state_file=path,
                admin_username="e2e-admin",
                admin_password=identifier(),
            ),
            now=_clock(*clock),
            sleep=mocker.Mock(),
        )


@pytest.mark.unit
def test_expiration_commands_require_their_state_files(tmp_path: Path) -> None:
    parser = workflow.build_parser()
    template = tmp_path / "template.docx"
    template.write_bytes(b"template")
    exercise = parser.parse_args(
        [
            "exercise",
            "--base-url",
            "http://service",
            "--profile",
            "standalone",
            "--template",
            str(template),
        ]
    )
    with pytest.raises(SystemExit):
        workflow.validate_arguments(parser, exercise)
    verify = parser.parse_args(
        ["verify-expiration", "--base-url", "http://service", "--profile", "standalone"]
    )
    with pytest.raises(SystemExit):
        workflow.validate_arguments(parser, verify)


@pytest.mark.unit
def test_runner_verifies_service_expiry_after_the_recovery_journeys() -> None:
    runner = Path("scripts/e2e/run.sh").read_text(encoding="utf-8")
    service = runner[
        runner.index("e2e_phase_service() {") : runner.index(
            "\n}\n", runner.index("e2e_phase_service() {")
        )
    ]
    assert '--expiration-state-file "$expiration_state_file"' in service
    assert (
        service.index("service_workflow exercise \\")
        < service.index("service_workflow verify-recovery")
        < service.index("service_workflow verify-expiration")
    )
    assert "time.sleep(61)" not in Path("tests/e2e/service_workflow.py").read_text(
        encoding="utf-8"
    )


@pytest.mark.unit
def test_verify_expiration_accepts_a_late_read_of_a_timely_transition(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    path, state = _expiration_state(tmp_path)
    client = mocker.patch("tests.e2e.service_workflow.ServiceClient").return_value
    client.request.side_effect = [
        _job_result(state, updated_at="2026-10-21T10:01:30+00:00"),
        workflow.HttpResult(409, {}, b'{"error":{"code":"JOB_EXPIRED"}}', ()),
    ]

    workflow.verify_expiration(
        argparse.Namespace(
            base_url="http://service",
            profile="distributed",
            state_file=path,
            admin_username="e2e-admin",
            admin_password=identifier(),
        ),
        now=_clock(300, 300),
        sleep=mocker.Mock(),
    )


_EXHAUSTED = "lease_recovery_exhausted"
_FAMILIES = {
    "forward": (
        workflow.FORWARD_EXHAUSTION_LOG,
        "conversions",
        "Conversion could not resume after repeated interruptions.",
    ),
    "reverse": (
        workflow.REVERSE_EXHAUSTION_LOG,
        "reversions",
        "Reverse conversion could not resume after repeated interruptions.",
    ),
}
# Either distributed worker can recover a forward job.
_LOG_CONTAINERS = ["markweave-e2e-worker-1", "markweave-e2e-worker-2"]


def _lease_cap_state(tmp_path: Path, collection: str) -> tuple[Path, str]:
    job_id = identifier()
    path = tmp_path / "lease-cap.json"
    workflow.write_state(
        path,
        {
            "owner": "lease-cap-owner",
            "location": f"/api/v1/{collection}/{job_id}",
            "attempt": "4",
        },
    )
    return path, job_id


def _lease_cap_arguments(path: Path) -> argparse.Namespace:
    return argparse.Namespace(
        base_url="http://service",
        state_file=path,
        timeout_seconds=180,
        log_containers=_LOG_CONTAINERS,
    )


def _exhaustion_record(
    evidence: workflow.ExhaustionLog, job_id: str, **changes: str
) -> str:
    return json.dumps(
        {
            "event": evidence.event,
            "job_id": job_id,
            "operation": evidence.operation,
            "error_code": _EXHAUSTED,
            "level": "ERROR",
        }
        | changes
    )


def _podman_logs(mocker: MockerFixture, *outputs: str) -> Any:
    return mocker.Mock(
        side_effect=[
            mocker.Mock(stdout=output, stderr="not json\n") for output in outputs
        ]
    )


def _verify(family: str) -> Any:
    if family == "forward":
        return workflow.verify_lease_recovery_cap
    return workflow.verify_reverse_lease_recovery_cap


def _patch_lease_cap_service(
    mocker: MockerFixture, family: str, job: dict[str, Any], replay: dict[str, Any]
) -> tuple[Any, Any]:
    client = mocker.patch("tests.e2e.service_workflow.ServiceClient").return_value
    client.request.side_effect = [
        workflow.HttpResult(409, {}, b'{"error":{"code":"JOB_NOT_READY"}}', ()),
        workflow.HttpResult(404, {}, b'{"error":{"code":"NOT_FOUND"}}', ()),
    ]
    mocker.patch("tests.e2e.service_workflow.wait_for_job", return_value=job)
    if family == "forward":
        mocker.patch(
            "tests.e2e.service_workflow.submit_conversion",
            return_value=(replay, f"/api/v1/conversions/{replay.get('id')}"),
        )
    else:
        mocker.patch(
            "tests.e2e.service_workflow._submit_reverse_lease_cap",
            return_value=replay,
        )
    log = mocker.patch("tests.e2e.service_workflow.wait_for_exhaustion_log")
    return client, log


@pytest.mark.unit
@pytest.mark.parametrize("family", sorted(_FAMILIES))
@pytest.mark.parametrize("retained", [True, False])
def test_lease_cap_verification_does_not_depend_on_result_retention(
    tmp_path: Path, mocker: MockerFixture, family: str, *, retained: bool
) -> None:
    evidence, collection, message = _FAMILIES[family]
    path, job_id = _lease_cap_state(tmp_path, collection)
    # Without retention, cleanup already expired the job and cleared its error:
    # the retained attempt and the worker log still prove exhaustion.
    job = {"id": job_id, "attempt": 4} | (
        {"state": "failed", "error_code": _EXHAUSTED, "error_message": message}
        if retained
        else {"state": "expired", "error_code": None, "error_message": None}
    )
    client, log = _patch_lease_cap_service(mocker, family, job, dict(job))

    _verify(family)(_lease_cap_arguments(path))

    location = f"/api/v1/{collection}/{job_id}"
    assert [call.args for call in client.request.call_args_list] == [
        ("GET", f"{location}/result"),
        ("GET", location),
    ]
    log.assert_called_once_with(evidence, _LOG_CONTAINERS, job_id, timeout_seconds=30)


@pytest.mark.unit
@pytest.mark.parametrize("family", sorted(_FAMILIES))
@pytest.mark.parametrize(
    "case",
    [
        ({"state": "expired", "attempt": 5}, {}, "claimed again"),
        ({"state": "succeeded"}, {}, "did not end as failed"),
        (
            {"state": "failed", "error_code": "conversion_failed"},
            {},
            "stable failure",
        ),
        ({"state": "failed", "error_code": _EXHAUSTED}, {}, "stable failure"),
        ({"state": "expired"}, {"id": "other"}, "idempotent submission"),
        ({"state": "expired"}, {"state": "failed"}, "idempotent submission"),
        ({"state": "expired"}, {"state": "queued"}, "idempotent submission"),
        ({"state": "expired"}, {"attempt": 5}, "idempotent submission"),
    ],
)
def test_lease_cap_verification_rejects_a_requeue_or_another_outcome(
    tmp_path: Path,
    mocker: MockerFixture,
    family: str,
    case: tuple[dict[str, Any], dict[str, Any], str],
) -> None:
    job_changes, replay_changes, message = case
    evidence, collection, _ = _FAMILIES[family]
    path, job_id = _lease_cap_state(tmp_path, collection)
    job = {"id": job_id, "attempt": 4} | job_changes
    _, log = _patch_lease_cap_service(mocker, family, job, job | replay_changes)

    with pytest.raises(
        workflow.WorkflowFailure, match=f"^{evidence.label}: .*{message}"
    ):
        _verify(family)(_lease_cap_arguments(path))
    log.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("family", sorted(_FAMILIES))
def test_exhaustion_log_polls_until_one_runtime_records_the_job(
    mocker: MockerFixture, family: str
) -> None:
    evidence = _FAMILIES[family][0]
    job_id = identifier()
    run = _podman_logs(
        mocker,
        # A requeue logs only the job-less recovery summary.
        json.dumps({"event": "job_recovery_completed", "operation": "lease_recovery"}),
        "",
        _exhaustion_record(evidence, identifier()),
        _exhaustion_record(evidence, job_id),
    )
    sleep = mocker.Mock()

    workflow.wait_for_exhaustion_log(
        evidence,
        _LOG_CONTAINERS,
        job_id,
        timeout_seconds=30,
        run=run,
        clock=lambda: 0.0,
        sleep=sleep,
    )

    sleep.assert_called_once_with(0.5)
    assert [call.args[0] for call in run.call_args_list] == [
        ["podman", "logs", container] for container in _LOG_CONTAINERS * 2
    ]
    run.assert_called_with(
        ["podman", "logs", _LOG_CONTAINERS[1]],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )


@pytest.mark.unit
@pytest.mark.parametrize("family", sorted(_FAMILIES))
@pytest.mark.parametrize(
    ("first", "second", "message"),
    [
        ((), (), "may have been rotated"),
        (("requeue",), (), "may have been rotated"),
        (("other-family",), (), "may have been rotated"),
        # Two workers recording the same job is a duplicate, not two outcomes.
        (("exhausted",), ("exhausted",), "does not prove exhaustion"),
        (("exhausted", "exhausted"), (), "does not prove exhaustion"),
        (("other-code",), (), "does not prove exhaustion"),
        (("other-operation",), (), "does not prove exhaustion"),
    ],
)
def test_exhaustion_log_requires_exactly_one_record_across_runtimes(
    mocker: MockerFixture,
    family: str,
    first: tuple[str, ...],
    second: tuple[str, ...],
    message: str,
) -> None:
    evidence = _FAMILIES[family][0]
    other = _FAMILIES["reverse" if family == "forward" else "forward"][0]
    job_id = identifier()
    rendered = {
        "requeue": json.dumps({"event": "job_recovery_completed"}),
        "exhausted": _exhaustion_record(evidence, job_id),
        "other-family": _exhaustion_record(other, job_id),
        "other-code": _exhaustion_record(
            evidence, job_id, error_code="conversion_failed"
        ),
        "other-operation": _exhaustion_record(evidence, job_id, operation="claim"),
    }
    outputs = [
        "\n".join(rendered[record] for record in logs) for logs in (first, second)
    ]
    run = _podman_logs(mocker, *outputs, *outputs)
    times = iter([0.0, 0.0, 31.0])

    with pytest.raises(
        workflow.WorkflowFailure, match=f"^{evidence.label}: .*{message}"
    ):
        workflow.wait_for_exhaustion_log(
            evidence,
            _LOG_CONTAINERS,
            job_id,
            timeout_seconds=30,
            run=run,
            clock=lambda: next(times),
            sleep=mocker.Mock(),
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    "command", ["verify-lease-recovery-cap", "verify-reverse-lease-recovery-cap"]
)
def test_lease_cap_verification_requires_its_log_containers(
    tmp_path: Path, command: str
) -> None:
    parser = workflow.build_parser()
    common = ["--base-url", "http://service", "--profile", "distributed"]
    state = ["--state-file", str(tmp_path / "state")]
    missing = parser.parse_args([command, *common, *state])
    with pytest.raises(SystemExit):
        workflow.validate_arguments(parser, missing)
    complete = parser.parse_args(
        [
            command,
            *common,
            *state,
            *("--log-container", _LOG_CONTAINERS[0]),
            *("--log-container", _LOG_CONTAINERS[1]),
        ]
    )
    workflow.validate_arguments(parser, complete)
    assert complete.log_containers == _LOG_CONTAINERS


@pytest.mark.unit
def test_forward_lease_cap_seed_records_the_seeded_attempt(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    admin = mocker.patch("tests.e2e.service_workflow.ServiceClient").return_value
    mocker.patch("tests.e2e.service_workflow.create_user")
    job_id = identifier()
    mocker.patch(
        "tests.e2e.service_workflow.submit_conversion",
        return_value=({"id": job_id}, f"/api/v1/conversions/{job_id}"),
    )
    run = mocker.patch("tests.e2e.service_workflow.subprocess.run")
    run.return_value.stdout = "4\n"
    path = tmp_path / "state.json"
    arguments = argparse.Namespace(
        base_url="http://service",
        admin_username="e2e-admin",
        admin_password=identifier(),
        application_container="markweave-e2e-application",
        state_file=path,
    )

    workflow.prepare_lease_recovery_cap(arguments)

    assert admin.login.call_count == 2
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state["attempt"] == "4"
    assert state["location"] == f"/api/v1/conversions/{job_id}"
    assert run.call_args.kwargs["capture_output"] is True
    assert (
        "print(settings.worker_max_lease_recoveries + 1)"
        in (run.call_args.kwargs["input"])
    )
    run.return_value.stdout = "unexpected\n"
    with pytest.raises(workflow.WorkflowFailure, match="seeded attempt is invalid"):
        workflow.prepare_lease_recovery_cap(arguments)
