"""Unit tests for FastAPI wiring with every application port substituted."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.datastructures import DefaultPlaceholder
from fastapi.testclient import TestClient
from httpx2 import Response as HttpxResponse
from pydantic import ValidationError
from pytest_mock import MockerFixture

from markweave.app import AppComponents, create_app
from markweave.auth.errors import (
    AUTHENTICATION_REQUIRED,
    CSRF_REQUIRED,
    INVALID_CREDENTIALS,
)
from markweave.auth.memory import MemoryReadinessProbe
from markweave.auth.models import LoginResult, Role, User
from markweave.auth.policy_errors import (
    IdleSessionPolicyConflictError,
    IdleSessionPolicyPreconditionRequiredError,
)
from markweave.auth.service import AuthenticationService
from markweave.config import Settings
from markweave.http.errors import error_responses
from markweave.http.responses import (
    expected_idle_session_policy_revision,
    idle_session_policy_etag,
)
from markweave.http.routers.conversions import _result_content_disposition
from markweave.http.routers.templates import _expected_fonts_from_form
from markweave.http.schemas import ConversionOptionsResponse, ErrorResponse
from markweave.jobs.errors import (
    JobQueueCapacityExceededError,
    JobUserQuotaExceededError,
)
from markweave.jobs.models import (
    JobOutput,
    JobOutputFamily,
    JobPage,
    JobState,
    JobStep,
    SourceKind,
)
from markweave.jobs.runner import EmbeddedWorker
from markweave.jobs.service import JobService
from markweave.malware import (
    MalwareDetectedError,
    MalwareScannerUnavailableError,
    TrustingUploadScanner,
    UploadScanner,
)
from markweave.observability import QueueObserver
from markweave.persistence.errors import PersistenceError
from markweave.reversions.formats import REVERSE_ADMISSION_POLICY
from markweave.templates.models import (
    TemplateIdentity,
    TemplatePage,
    TemplateSelectionSource,
    TemplateStatus,
    TemplateVersion,
)
from markweave.templates.service import TemplateService
from tests.http_client import fastapi_app
from tests.settings import template_settings
from tests.unit.jobs.test_job_models import job

_HTTP_CONTRACT_FIXTURES = Path(__file__).parents[1] / "fixtures" / "http_contract"


def _assert_template_download_response(
    download: HttpxResponse,
    template: TemplateIdentity,
    version: TemplateVersion,
) -> None:
    assert download.content == b"docx"
    assert download.headers["Cache-Control"] == "private, no-store"
    assert download.headers["Content-Type"] == (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert download.headers["Content-Disposition"] == (
        f'attachment; filename="template-{template.id}-v{version.number}.docx"'
    )
    assert download.headers["ETag"] == f'"sha256-{version.sha256}"'
    assert download.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.unit
def test_template_form_font_sentinel_is_exact_and_order_preserving() -> None:
    assert _expected_fonts_from_form([""]) == ()
    assert _expected_fonts_from_form(["   "]) == ("   ",)
    assert _expected_fonts_from_form(["Calibri", ""]) == ("Calibri", "")
    assert _expected_fonts_from_form(["", "Calibri"]) == ("", "Calibri")
    assert _expected_fonts_from_form(["Cambria", "Calibri"]) == (
        "Cambria",
        "Calibri",
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("template", "version", "source"),
    (
        (None, uuid4(), TemplateSelectionSource.PANDOC_DEFAULT),
        (None, None, TemplateSelectionSource.PREFERRED),
    ),
)
def test_conversion_options_rejects_inconsistent_selection_pairs(
    template, version, source
) -> None:
    with pytest.raises(ValidationError):
        ConversionOptionsResponse(
            conversion_upload_max_bytes=1,
            resolved_template=template,
            template_version_id=version,
            selection_source=source,
        )


@pytest.mark.unit
def test_conversion_options_rejects_a_mismatched_immutable_version() -> None:
    selected_version = uuid4()
    with pytest.raises(ValidationError):
        ConversionOptionsResponse(
            conversion_upload_max_bytes=1,
            resolved_template={
                "id": uuid4(),
                "owner_id": uuid4(),
                "name": "Selected",
                "description": "Runtime selection",
                "status": "active",
                "revision": 1,
                "current_version_id": selected_version,
                "owner_username": "owner",
            },
            template_version_id=uuid4(),
            selection_source=TemplateSelectionSource.PREFERRED,
        )


@pytest.mark.unit
def test_conversion_options_accepts_a_consistent_default_selection() -> None:
    response = ConversionOptionsResponse(
        conversion_upload_max_bytes=1,
        resolved_template=None,
        template_version_id=None,
        selection_source=TemplateSelectionSource.PANDOC_DEFAULT,
    )

    assert response.selection_source is TemplateSelectionSource.PANDOC_DEFAULT


@pytest.mark.unit
def test_idle_session_policy_validator_accepts_only_canonical_etags() -> None:
    assert idle_session_policy_etag(0) == '"idle-session-policy-0"'
    assert expected_idle_session_policy_revision('"idle-session-policy-0"') == 0
    assert expected_idle_session_policy_revision('"idle-session-policy-42"') == 42

    with pytest.raises(IdleSessionPolicyPreconditionRequiredError):
        expected_idle_session_policy_revision(None)
    for validator in (
        "idle-session-policy-0",
        '"other-0"',
        '"idle-session-policy-+0"',
        '"idle-session-policy- 0"',
        '"idle-session-policy-00"',
        '"idle-session-policy-\N{ARABIC-INDIC DIGIT ZERO}"',
        f'"idle-session-policy-{"9" * 65}"',
    ):
        with pytest.raises(IdleSessionPolicyConflictError):
            expected_idle_session_policy_revision(validator)


def _load_http_contract_fixture(filename: str) -> Any:
    return json.loads((_HTTP_CONTRACT_FIXTURES / filename).read_text(encoding="utf-8"))


def _assert_json_contract(actual: Any, expected: Any, *, location: str) -> None:
    assert type(actual) is type(expected), (
        f"{location} type changed: expected {type(expected).__name__}, "
        f"got {type(actual).__name__}"
    )
    if isinstance(expected, dict):
        missing = sorted(set(expected) - set(actual))
        unexpected = sorted(set(actual) - set(expected))
        assert not missing and not unexpected, (
            f"{location} keys changed: missing={missing}, unexpected={unexpected}"
        )
        for key in sorted(expected):
            _assert_json_contract(
                actual[key], expected[key], location=f"{location}/{key}"
            )
        return
    if isinstance(expected, list):
        assert len(actual) == len(expected), (
            f"{location} length changed: expected {len(expected)}, got {len(actual)}"
        )
        for index, (actual_item, expected_item) in enumerate(
            zip(actual, expected, strict=True)
        ):
            _assert_json_contract(
                actual_item, expected_item, location=f"{location}/{index}"
            )
        return
    assert actual == expected, (
        f"{location} changed: expected {expected!r}, got {actual!r}"
    )


def _route_manifest(app: FastAPI) -> list[dict[str, Any]]:
    manifest = []
    for route in app.routes:
        response_class = getattr(route, "response_class", None)
        if isinstance(response_class, DefaultPlaceholder):
            response_class = response_class.value
        response_class_name = getattr(response_class, "__name__", None)
        if response_class is not None and response_class_name is None:
            response_class_name = type(response_class).__name__
        manifest.append(
            {
                "path": getattr(route, "path", None),
                "methods": sorted(getattr(route, "methods", ()) or ()),
                "name": getattr(route, "name", None),
                "include_in_schema": getattr(route, "include_in_schema", None),
                "status_code": getattr(route, "status_code", None),
                "response_class": response_class_name,
            }
        )
    return manifest


def isolated_client(  # noqa: PLR0913 - explicit adapter configuration
    mocker: MockerFixture,
    *,
    ready: bool = True,
    scanner: UploadScanner | None = None,
    public_origin: str | None = None,
    insecure_evaluation_mode: bool = False,
    reversion_upload_max_bytes: int | None = None,
    conversion_upload_max_in_flight: int = 4,
    conversion_upload_body_timeout_seconds: float = 120,
) -> tuple[TestClient, Any, User, User]:
    """Assemble only the HTTP adapter while replacing all application ports."""
    password = "admin-" + "password"
    settings = Settings(
        **template_settings(
            template_max_archive_bytes=1_000,
            template_request_max_bytes=5_000,
        ),
        initial_admin_username="admin",
        initial_admin_password=password,
        storage_profile="standalone",
        standalone_data_directory="/data",
        conversion_upload_max_bytes=1_000_000,
        conversion_request_max_bytes=1_100_000,
        conversion_upload_max_in_flight=conversion_upload_max_in_flight,
        conversion_upload_body_timeout_seconds=conversion_upload_body_timeout_seconds,
        reversion_upload_max_bytes=reversion_upload_max_bytes,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3_600,
        public_origin=public_origin,
        insecure_evaluation_mode=insecure_evaluation_mode,
    )
    admin = User(uuid4(), "admin", "admin", "admin-hash", Role.ADMIN)
    alice = User(uuid4(), "Alice", "alice", "alice-hash", Role.USER)
    auth = mocker.Mock(spec=AuthenticationService)
    auth.bootstrap_admin.return_value = admin
    auth.login.return_value = LoginResult(admin, "session-token", "csrf-token")
    auth.authenticate.return_value = admin
    auth.effective_idle_minutes.side_effect = lambda role: (
        15 if role is Role.ADMIN else 30
    )
    auth.list_users.return_value = [admin, alice]
    auth.create_user.return_value = alice
    auth.set_active.return_value = alice
    auth.set_password_change_required.return_value = alice
    app = create_app(
        settings,
        components=AppComponents(
            authentication=auth,
            readiness=MemoryReadinessProbe(ready=ready),
            object_store=mocker.Mock(),
            jobs=mocker.Mock(spec=JobService),
            scanner=scanner if scanner is not None else TrustingUploadScanner(),
        ),
    )
    return TestClient(app, base_url="https://testserver"), auth, admin, alice


def _lifecycle_settings() -> Settings:
    return Settings(
        **template_settings(),
        initial_admin_username="admin",
        initial_admin_password="admin-" + "password",
        storage_profile="standalone",
        standalone_data_directory="/data",
        conversion_upload_max_bytes=1_000_000,
        conversion_request_max_bytes=1_100_000,
        reversion_upload_max_bytes=1_000_000,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3_600,
    )


def _distributed_http_settings() -> Settings:
    return Settings(
        **template_settings(),
        initial_admin_username="admin",
        initial_admin_password="admin-" + "password",
        storage_profile="distributed",
        distributed_database_url="postgresql+psycopg://database/app",
        s3_bucket="objects",
        conversion_upload_max_bytes=1_000_000,
        conversion_request_max_bytes=1_100_000,
        reversion_upload_max_bytes=1_000_000,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3_600,
    )


@pytest.mark.unit
def test_reversion_capabilities_are_authenticated_content_free_and_deterministic(
    mocker: MockerFixture,
) -> None:
    client, auth, admin, alice = isolated_client(
        mocker, reversion_upload_max_bytes=4_194_304
    )
    auth.authenticate.side_effect = (alice, admin)
    before_anydoc_modules = {
        name for name in sys.modules if name == "anydoc" or name.startswith("anydoc.")
    }

    with client:
        regular = client.get(
            "/api/v1/reversions/capabilities",
            headers={"Cookie": "md_converter_session=regular-session"},
        )
        administrator = client.get(
            "/api/v1/reversions/capabilities",
            headers={"Cookie": "md_converter_session=admin-session"},
        )

    assert regular.status_code == administrator.status_code == 200
    assert regular.content == administrator.content
    assert regular.headers["Cache-Control"] == "private, no-store"
    assert regular.headers["X-Content-Type-Options"] == "nosniff"
    payload = regular.json()
    assert payload == {
        "schema_version": 1,
        "format_families": [
            {
                "family": approved.family.value,
                "extensions": list(approved.extensions),
                "detected_formats": list(approved.detected_formats),
                "content_detection": approved.content_detection,
                "selected_parser_format": approved.selected_parser_format,
            }
            for approved in REVERSE_ADMISSION_POLICY.formats
        ],
        "admission": {
            "extension_is_hint": True,
            "mismatch_policy": REVERSE_ADMISSION_POLICY.mismatch_policy,
            "undetected_policy": REVERSE_ADMISSION_POLICY.undetected_policy,
            "csv_policy": REVERSE_ADMISSION_POLICY.csv_policy,
            "scanner_order": REVERSE_ADMISSION_POLICY.scanner_order,
        },
        "maximum_upload_bytes": 4_194_304,
        "result_package_modes": [
            "markdown",
            "markdown_with_assets",
            "markdown_with_unavailable_assets",
        ],
        "pdf": {
            "contract": "text extraction only",
            "document_model_available": False,
            "embedded_assets_available": False,
            "image_preservation": False,
            "mixed_or_image_only_pages": (
                "reject the complete input as needs_ocr when any page yields no text"
            ),
            "warning": (
                "PDF images, layout, and source-position image links are not preserved"
            ),
        },
        "execution": {"local": True, "ocr": False, "hosted_fallback": False},
        "extraction": {
            "modes": ["anydoc", "slides", "marp"],
            "default_mode": "anydoc",
            "structured_extensions": [".pptx"],
            "include_notes_default": True,
            "include_images_default": True,
        },
    }
    assert {
        name for name in sys.modules if name == "anydoc" or name.startswith("anydoc.")
    } == before_anydoc_modules
    forbidden_keys = {
        "source_bytes",
        "result_bytes",
        "original_filename",
        "markdown",
        "asset_names",
        "asset_bytes",
        "content_digest",
        "download_capability",
    }

    def keys(value: object) -> set[str]:
        if isinstance(value, dict):
            return set(value) | {key for item in value.values() for key in keys(item)}
        if isinstance(value, list):
            return {key for item in value for key in keys(item)}
        return set()

    assert keys(payload).isdisjoint(forbidden_keys)


@pytest.mark.unit
def test_reversion_capabilities_reject_anonymous_access(mocker: MockerFixture) -> None:
    client, auth, _, _ = isolated_client(mocker, reversion_upload_max_bytes=4_194_304)
    auth.authenticate.side_effect = AUTHENTICATION_REQUIRED.new()

    with client:
        response = client.get("/api/v1/reversions/capabilities")

    assert response.status_code == 401
    assert response.json() == {
        "error": {
            "code": "AUTHENTICATION_REQUIRED",
            "message": "Authentication is required.",
        }
    }


@pytest.mark.unit
def test_reversion_capabilities_fail_safely_without_upload_configuration(
    mocker: MockerFixture,
) -> None:
    client, _, _, _ = isolated_client(mocker)

    with client:
        response = client.get("/api/v1/reversions/capabilities")

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.json() == {
        "error": {
            "code": "REVERSION_CAPABILITIES_UNAVAILABLE",
            "message": "Reverse-conversion capabilities are unavailable.",
        }
    }


def _lifecycle_components(mocker: MockerFixture, engine: Any) -> AppComponents:
    auth = mocker.Mock(spec=AuthenticationService)
    actor = User(uuid4(), "Admin", "admin", "hash", Role.ADMIN)
    auth.bootstrap_admin.return_value = actor
    auth.authenticate.return_value = actor
    return AppComponents(
        authentication=auth,
        readiness=MemoryReadinessProbe(),
        object_store=mocker.Mock(),
        jobs=mocker.Mock(spec=JobService),
        queue_observer=mocker.Mock(spec=QueueObserver),
        owned_engines=(engine,),
    )


@pytest.mark.unit
@pytest.mark.parametrize("request_fails", [False, True])
def test_application_lifespan_closes_owned_engines_after_success_or_failure(
    mocker: MockerFixture, request_fails: bool
) -> None:
    engine = mocker.Mock()
    components = _lifecycle_components(mocker, engine)
    mocker.patch("markweave.app.build_components", return_value=components)
    app = create_app(_lifecycle_settings())
    if request_fails:

        def fail() -> None:
            raise RuntimeError("request failed")

        app.add_api_route("/failure", fail)

    with TestClient(app, base_url="https://testserver") as client:
        if request_fails:
            with pytest.raises(RuntimeError, match="request failed"):
                client.get("/failure")
        else:
            assert client.get("/health/live").status_code == 200

    engine.dispose.assert_called_once_with()


@pytest.mark.unit
def test_application_lifespan_does_not_close_injected_components(
    mocker: MockerFixture,
) -> None:
    engine = mocker.Mock()
    components = _lifecycle_components(mocker, engine)

    with TestClient(
        create_app(_lifecycle_settings(), components=components),
        base_url="https://testserver",
    ) as client:
        assert client.get("/health/live").status_code == 200

    engine.dispose.assert_not_called()


@pytest.mark.unit
def test_embedded_worker_lifespan_is_owned_and_failure_blocks_readiness(
    mocker: MockerFixture,
) -> None:
    engine = mocker.Mock()
    components = _lifecycle_components(mocker, engine)
    worker = mocker.Mock(spec=EmbeddedWorker)
    worker.failure = None
    app = create_app(
        _lifecycle_settings(),
        components=components,
        embedded_worker=worker,
        embedded_worker_stop_timeout_seconds=7,
        manage_components=True,
    )

    with TestClient(app, base_url="https://testserver") as client:
        worker.start.assert_called_once_with()
        assert client.get("/health/ready").status_code == 200
        worker.failure = RuntimeError("worker stopped")
        assert client.get("/health/ready").status_code == 503

    worker.stop.assert_called_once_with(timeout_seconds=7)
    engine.dispose.assert_called_once_with()


@pytest.mark.unit
def test_embedded_worker_start_failure_closes_owned_components(
    mocker: MockerFixture,
) -> None:
    engine = mocker.Mock()
    components = _lifecycle_components(mocker, engine)
    worker = mocker.Mock(spec=EmbeddedWorker)
    worker.start.side_effect = RuntimeError("worker startup failed")
    app = create_app(
        _lifecycle_settings(),
        components=components,
        embedded_worker=worker,
        manage_components=True,
    )

    with (
        pytest.raises(RuntimeError, match="worker startup failed"),
        TestClient(app, base_url="https://testserver"),
    ):
        pass

    worker.stop.assert_not_called()
    engine.dispose.assert_called_once_with()


@pytest.mark.unit
def test_application_factory_closes_owned_engines_on_startup_failure(
    mocker: MockerFixture,
) -> None:
    engine = mocker.Mock()
    components = _lifecycle_components(mocker, engine)
    mocker.patch.object(
        components.authentication,
        "bootstrap_admin",
        side_effect=RuntimeError("startup failed"),
    )
    mocker.patch("markweave.app.build_components", return_value=components)

    with pytest.raises(RuntimeError, match="startup failed"):
        create_app(_lifecycle_settings())

    engine.dispose.assert_called_once_with()


@pytest.mark.unit
def test_application_factory_does_not_close_injected_engines_on_startup_failure(
    mocker: MockerFixture,
) -> None:
    engine = mocker.Mock()
    components = _lifecycle_components(mocker, engine)
    mocker.patch.object(
        components.authentication,
        "bootstrap_admin",
        side_effect=RuntimeError("startup failed"),
    )

    with pytest.raises(RuntimeError, match="startup failed"):
        create_app(_lifecycle_settings(), components=components)

    engine.dispose.assert_not_called()


@pytest.mark.unit
def test_http_adapter_happy_paths_delegate_without_exposing_hashes(
    mocker: MockerFixture,
) -> None:
    client, auth, admin, alice = isolated_client(mocker)
    with client:
        assert client.get("/health/live").json() == {"status": "ok"}
        assert client.get("/health/ready").json() == {"status": "ready"}

        logged_in = client.post(
            "/api/v1/login",
            json={"username": "admin", "password": "admin-password"},
        )
        assert logged_in.status_code == 200
        assert any(
            "__Host-md_converter_csrf=csrf-token" in cookie
            for cookie in logged_in.headers.get_list("set-cookie")
        )
        assert "hash" not in logged_in.text
        headers = {"X-CSRF-Token": "csrf-token"}
        assert client.get("/api/v1/session").json()["id"] == str(admin.id)
        assert len(client.get("/api/v1/admin/users").json()) == 2
        assert client.post(
            "/api/v1/admin/users",
            headers=headers,
            json={"username": "Alice", "password": "alice-password"},
        ).json()["id"] == str(alice.id)
        assert (
            client.patch(
                f"/api/v1/admin/users/{alice.id}/active",
                headers=headers,
                json={"active": False},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/admin/users/{alice.id}/password",
                headers=headers,
                json={"password": "replacement-password"},
            ).status_code
            == 204
        )
        assert (
            client.patch(
                f"/api/v1/admin/users/{alice.id}/password-change-required",
                headers=headers,
                json={"required": True},
            ).status_code
            == 200
        )
        logout = client.post("/api/v1/logout", headers=headers)
        assert logout.status_code == 204
        assert any(
            "__Host-md_converter_csrf=" in cookie and "Max-Age=0" in cookie
            for cookie in logout.headers.get_list("set-cookie")
        )

    auth.validate_csrf.assert_called()
    auth.reset_password.assert_called_once_with(
        admin,
        alice.id,
        "replacement-password",
        password_change_required=False,
    )
    auth.set_password_change_required.assert_called_once_with(
        admin, alice.id, required=True
    )
    auth.logout.assert_called()


@pytest.mark.unit
def test_password_change_required_api_clears_session(
    mocker: MockerFixture,
) -> None:
    client, auth, admin, _alice = isolated_client(mocker)
    required = User(
        admin.id,
        admin.username,
        admin.normalized_username,
        admin.password_hash,
        admin.role,
        password_change_required=True,
    )
    auth.authenticate.return_value = required

    with client:
        changed = client.post(
            "/api/v1/password",
            headers={"X-CSRF-Token": "csrf-token"},
            json={"password": "new-password", "confirmation": "new-password"},
        )

    assert changed.status_code == 204
    assert any(
        "md_converter_session=" in cookie and "Max-Age=0" in cookie
        for cookie in changed.headers.get_list("set-cookie")
    )
    auth.change_password.assert_called_once_with(
        required, "new-password", "new-password"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("method", "path"),
    (
        ("get", "/"),
        ("get", "/login"),
        ("post", "/login"),
        ("get", "/change-password"),
        ("post", "/change-password"),
        ("get", "/convert"),
        ("get", "/templates"),
        ("post", "/logout"),
        ("get", "/static/conversion.js"),
        ("get", "/static/administration.css"),
    ),
)
def test_removed_legacy_browser_routes_are_absent(
    mocker: MockerFixture, method: str, path: str
) -> None:
    client, _auth, _admin, _alice = isolated_client(mocker)

    with client:
        response = getattr(client, method)(path)

    assert response.status_code == 404


@pytest.mark.unit
def test_login_origin_policy_rejects_hostile_and_allows_same_or_absent_origin(
    mocker: MockerFixture,
) -> None:
    client, auth, _, _ = isolated_client(mocker)
    payload = {"username": "attacker-account", "password": "attacker-password"}
    with client:
        hostile = client.post(
            "/api/v1/login",
            headers={"Origin": "https://attacker.example"},
            json=payload,
        )
        assert hostile.status_code == 403
        assert hostile.json()["error"]["code"] == "LOGIN_ORIGIN_INVALID"
        auth.login.assert_not_called()

        assert (
            client.post(
                "/api/v1/login",
                headers={"Origin": "https://TESTSERVER/"},
                json=payload,
            ).status_code
            == 200
        )
        assert client.post("/api/v1/login", json=payload).status_code == 200


@pytest.mark.unit
def test_configured_public_origin_ignores_internal_and_forwarded_origins(
    mocker: MockerFixture,
) -> None:
    client, auth, _, _ = isolated_client(
        mocker, public_origin="https://converter.example"
    )
    payload = {"username": "admin", "password": "admin-password"}
    forwarded_headers = {
        "Forwarded": "host=attacker.example;proto=https",
        "X-Forwarded-Host": "attacker.example",
        "X-Forwarded-Proto": "https",
    }

    with client:
        accepted = client.post(
            "/api/v1/login",
            headers={"Origin": "https://converter.example", **forwarded_headers},
            json=payload,
        )
        spoofed = client.post(
            "/api/v1/login",
            headers={"Origin": "https://attacker.example", **forwarded_headers},
            json=payload,
        )

    assert accepted.status_code == 200
    assert spoofed.status_code == 403
    assert spoofed.json()["error"]["code"] == "LOGIN_ORIGIN_INVALID"
    auth.login.assert_called_once()


@pytest.mark.unit
def test_explicitly_disabled_login_origin_policy_accepts_any_serialized_origin(
    mocker: MockerFixture,
) -> None:
    client, auth, _, _ = isolated_client(
        mocker,
        public_origin="https://configured.example",
        insecure_evaluation_mode=True,
    )
    auth.login.side_effect = INVALID_CREDENTIALS.new()
    payload = {"username": "origin-probe", "password": "invalid-origin-probe"}

    with client:
        responses = [
            client.post("/api/v1/login", headers={"Origin": origin}, json=payload)
            for origin in ("null", "https://attacker.example")
        ]

    assert [response.status_code for response in responses] == [401, 401]
    assert auth.login.call_count == 2


@pytest.mark.unit
@pytest.mark.parametrize(
    ("method", "path", "request_kwargs"),
    [
        ("post", "/api/v1/login", {"json": {"username": "admin"}}),
        (
            "post",
            "/api/v1/login",
            {
                "content": '{"username":"admin","password":"plaintext-secret"',
                "headers": {"Content-Type": "application/json"},
            },
        ),
        (
            "post",
            "/api/v1/admin/users",
            {"json": {"username": "Alice"}},
        ),
        (
            "patch",
            "/api/v1/admin/users/not-a-uuid/active",
            {"json": {"active": False}},
        ),
    ],
)
def test_validation_errors_are_stable_and_never_echo_input(
    mocker: MockerFixture,
    method: str,
    path: str,
    request_kwargs: dict[str, Any],
) -> None:
    client, _, _, _ = isolated_client(mocker)
    with client:
        response = client.request(method, path, **request_kwargs)
    assert response.status_code == 422
    assert response.json() == {
        "error": {"code": "REQUEST_INVALID", "message": "The request is invalid."}
    }
    assert "plaintext-secret" not in response.text
    assert "input" not in response.text.casefold()


@pytest.mark.unit
def test_persistence_errors_are_stable_and_never_echo_sql_or_parameters(
    mocker: MockerFixture,
) -> None:
    client, auth, _, _ = isolated_client(mocker)
    auth.login.side_effect = PersistenceError()
    with client:
        response = client.post(
            "/api/v1/login",
            json={"username": "private-user", "password": "private-password"},
        )
    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "PERSISTENCE_UNAVAILABLE",
            "message": "Persistent storage is unavailable.",
        }
    }
    assert "private" not in response.text
    assert "sql" not in response.text.casefold()


@pytest.mark.unit
def test_openapi_declares_stable_error_contracts_and_actual_readiness_503(
    mocker: MockerFixture,
) -> None:
    client, _, _, _ = isolated_client(mocker, ready=False)
    with client:
        readiness = client.get("/health/ready")
        assert readiness.status_code == 503
        schema = client.get("/openapi.json").json()

    assert readiness.json()["error"]["code"] == "NOT_READY"
    paths = schema["paths"]
    schemas = schema["components"]["schemas"]
    for body_schema in (
        "Body_create_template_api_v1_templates_post",
        "Body_replace_template_api_v1_templates__template_id__content_put",
    ):
        expected_fonts = schemas[body_schema]["properties"]["expected_fonts"]
        assert expected_fonts == {
            "items": {"type": "string"},
            "title": "Expected Fonts",
            "type": "array",
        }
        assert "expected_fonts" in schemas[body_schema]["required"]
    for path in paths.values():
        for operation_name, operation in path.items():
            if operation_name not in {
                "get",
                "put",
                "post",
                "delete",
                "options",
                "head",
                "patch",
                "trace",
            }:
                continue
            for response in operation["responses"].values():
                assert response["headers"]["X-Correlation-ID"] == {
                    "description": "Server-generated request correlation identifier.",
                    "schema": {"type": "string", "format": "uuid"},
                }
    expected = {
        ("/health/ready", "get"): {"200", "503"},
        ("/api/v1/login", "post"): {"200", "401", "403", "422"},
        ("/api/v1/logout", "post"): {"204", "401", "403", "422"},
        ("/api/v1/session", "get"): {"200", "401"},
        ("/api/v1/admin/users", "get"): {"200", "401", "403", "429"},
        ("/api/v1/admin/users", "post"): {"201", "401", "403", "409", "422", "429"},
        ("/api/v1/admin/users/{user_id}/active", "patch"): {
            "200",
            "401",
            "403",
            "404",
            "422",
            "429",
        },
        ("/api/v1/admin/users/{user_id}/password", "post"): {
            "204",
            "401",
            "403",
            "404",
            "422",
        },
        ("/api/v1/conversions", "post"): {
            "202",
            "401",
            "403",
            "408",
            "409",
            "413",
            "422",
            "429",
            "503",
        },
        ("/api/v1/conversions", "get"): {"200", "401", "403", "422", "429", "503"},
        ("/api/v1/conversions/{job_id}", "get"): {
            "200",
            "401",
            "403",
            "404",
            "422",
            "429",
            "503",
        },
        ("/api/v1/conversions/{job_id}", "delete"): {
            "200",
            "401",
            "403",
            "404",
            "422",
            "429",
            "503",
        },
        ("/api/v1/conversions/{job_id}/result", "get"): {
            "200",
            "401",
            "403",
            "404",
            "409",
            "422",
            "429",
            "503",
        },
        ("/api/v1/reversions/capabilities", "get"): {"200", "401", "503"},
    }
    for (path, method), statuses in expected.items():
        responses = paths[path][method]["responses"]
        assert set(responses) == statuses
        for status_code in statuses - {"200", "201", "202", "204"}:
            reference = responses[status_code]["content"]["application/json"]["schema"][
                "$ref"
            ]
            assert reference.endswith("/ErrorResponse")
    assert error_responses(422)[422]["model"] is ErrorResponse
    capability_responses = paths["/api/v1/reversions/capabilities"]["get"]["responses"]
    for status_code in ("200", "503"):
        capability_headers = capability_responses[status_code]["headers"]
        assert capability_headers["Cache-Control"]["schema"] == {
            "type": "string",
            "const": "private, no-store",
        }
        assert capability_headers["X-Content-Type-Options"]["schema"] == {
            "type": "string",
            "const": "nosniff",
        }
    result_schema = paths["/api/v1/conversions/{job_id}/result"]["get"]["responses"][
        "200"
    ]["content"]["application/octet-stream"]["schema"]
    assert result_schema == {"type": "string", "format": "binary"}
    docx_type = (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    for path in (
        "/api/v1/templates/{template_id}/content",
        "/api/v1/templates/{template_id}/versions/{version_id}/content",
    ):
        responses = paths[path]["get"]["responses"]
        assert responses["200"]["content"][docx_type]["schema"] == {
            "type": "string",
            "format": "binary",
        }
        headers = responses["200"]["headers"]
        assert headers["Cache-Control"] == {
            "description": "Prevents shared and private caching of template content.",
            "schema": {"type": "string", "const": "private, no-store"},
        }
        assert headers["Content-Disposition"] == {
            "description": "Safe attachment filename derived from immutable identifiers.",
            "schema": {"type": "string"},
        }
        assert headers["ETag"]["schema"] == {"type": "string"}
        assert headers["X-Content-Type-Options"] == {
            "description": "Prevents content-type sniffing.",
            "schema": {"type": "string", "const": "nosniff"},
        }
        assert {"401", "404", "422", "503"} <= responses.keys()


@pytest.mark.unit
def test_route_manifest_records_effective_default_response_class(
    mocker: MockerFixture,
) -> None:
    app = create_app(
        _lifecycle_settings(),
        components=_lifecycle_components(mocker, mocker.Mock()),
    )

    routes_by_name = {route["name"]: route for route in _route_manifest(app)}
    assert routes_by_name["live"]["response_class"] == "JSONResponse"
    assert not any(name.startswith("browser_") for name in routes_by_name)
    assert all(
        route["response_class"] != "DefaultPlaceholder"
        for route in routes_by_name.values()
    )


@pytest.mark.unit
def test_http_contract_difference_reports_changed_element() -> None:
    with pytest.raises(
        AssertionError,
        match="contract/routes/0/name changed: expected 'live', got 'ready'",
    ):
        _assert_json_contract(
            [{"name": "ready"}],
            [{"name": "live"}],
            location="contract/routes",
        )


@pytest.mark.unit
def test_http_contract_is_unchanged_for_both_storage_profiles(
    mocker: MockerFixture,
) -> None:
    standalone = create_app(
        _lifecycle_settings(),
        components=_lifecycle_components(mocker, mocker.Mock()),
    )
    distributed = create_app(
        _distributed_http_settings(),
        components=_lifecycle_components(mocker, mocker.Mock()),
    )

    expected_openapi = _load_http_contract_fixture("openapi.json")
    expected_routes = _load_http_contract_fixture("routes.json")

    for profile, app in (("standalone", standalone), ("distributed", distributed)):
        _assert_json_contract(
            app.openapi(), expected_openapi, location=f"{profile}/openapi"
        )
        _assert_json_contract(
            _route_manifest(app),
            expected_routes,
            location=f"{profile}/routes",
        )


@pytest.mark.unit
def test_reversion_capability_bytes_match_across_storage_profiles(
    mocker: MockerFixture,
) -> None:
    standalone = create_app(
        _lifecycle_settings(),
        components=_lifecycle_components(mocker, mocker.Mock()),
    )
    distributed = create_app(
        _distributed_http_settings(),
        components=_lifecycle_components(mocker, mocker.Mock()),
    )

    responses = []
    for app in (standalone, distributed):
        with TestClient(app, base_url="https://testserver") as client:
            responses.append(client.get("/api/v1/reversions/capabilities"))

    assert all(response.status_code == 200 for response in responses)
    assert responses[0].content == responses[1].content


@pytest.mark.unit
def test_conversion_body_is_bounded_before_authentication_and_multipart_parsing(
    mocker: MockerFixture,
) -> None:
    client, auth, _, _ = isolated_client(mocker)
    with client:
        response = client.post(
            "/api/v1/conversions",
            content=b"x" * 4_100_001,
            headers={"Content-Type": "multipart/form-data; boundary=private"},
        )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "CONVERSION_REQUEST_TOO_LARGE"
    auth.authenticate.assert_not_called()


def _conversion_scope(extra_headers=()) -> dict:
    return {
        "type": "http",
        "method": "POST",
        "scheme": "https",
        "http_version": "1.1",
        "path": "/api/v1/conversions",
        "query_string": b"",
        "headers": [
            (b"content-type", b"multipart/form-data; boundary=private"),
            *extra_headers,
        ],
    }


def _conversion_asgi_request(
    client: TestClient, receive, send, extra_headers=()
) -> None:
    asyncio.run(fastapi_app(client)(_conversion_scope(extra_headers), receive, send))


@pytest.mark.unit
@pytest.mark.parametrize("length", [b"invalid", b"-1"])
def test_conversion_rejects_invalid_length_before_receiving_upload(
    mocker: MockerFixture, length
) -> None:
    client, auth, _, _ = isolated_client(mocker)
    receive = mocker.AsyncMock()
    send = mocker.AsyncMock()

    _conversion_asgi_request(client, receive, send, ((b"content-length", length),))

    receive.assert_not_awaited()
    auth.authenticate.assert_not_called()
    assert send.await_args_list[0].args[0]["status"] == 422


@pytest.mark.unit
@pytest.mark.parametrize("error", [AUTHENTICATION_REQUIRED, CSRF_REQUIRED])
def test_conversion_requires_auth_and_csrf_before_receiving_upload(
    mocker: MockerFixture, error
) -> None:
    client, auth, _, _ = isolated_client(mocker)
    if error is AUTHENTICATION_REQUIRED:
        auth.authenticate.side_effect = error.new()
    else:
        auth.validate_csrf.side_effect = error.new()
    receive = mocker.AsyncMock(side_effect=AssertionError("Upload body was read"))
    send = mocker.AsyncMock()

    _conversion_asgi_request(client, receive, send)

    receive.assert_not_awaited()
    assert send.await_args_list[0].args[0]["status"] == error.status_code
    assert (
        json.loads(send.await_args_list[1].args[0]["body"])["error"]["code"]
        == error.code
    )


@pytest.mark.unit
@pytest.mark.parametrize("length", [(), ((b"content-length", b"100"),)])
def test_conversion_counts_stream_bytes_and_closes_partial_file(
    mocker: MockerFixture, length
) -> None:
    scanner = mocker.Mock(spec=UploadScanner)
    client, auth, _, _ = isolated_client(mocker, scanner=scanner)
    spool = mocker.spy(sys.modules["starlette.formparsers"], "SpooledTemporaryFile")
    send = mocker.AsyncMock()
    part = b'--private\r\nContent-Disposition: form-data; name="source"; filename="a.md"\r\n\r\n'

    def messages():
        auth.validate_csrf.assert_called_once()
        yield {
            "type": "http.request",
            "body": part + b"x" * 2_000_000,
            "more_body": True,
        }
        # The parser has already spooled part of the file before pulling again.
        assert spool.spy_return is not None
        yield {"type": "http.request", "body": b"x" * 2_100_000, "more_body": True}
        pytest.fail("Upload parser read beyond the hard body ceiling")

    receive = mocker.AsyncMock(side_effect=messages())
    _conversion_asgi_request(client, receive, send, length)

    assert receive.await_count == 2
    assert spool.spy_return.closed
    scanner.scan.assert_not_called()
    assert send.await_args_list[0].args[0]["status"] == 413
    assert json.loads(send.await_args_list[1].args[0]["body"])["error"]["code"] == (
        "CONVERSION_REQUEST_TOO_LARGE"
    )


@pytest.mark.unit
@pytest.mark.parametrize("phase", ["scan", "spool", "close"])
def test_conversion_capacity_survives_cancellation_of_running_thread_io(
    mocker: MockerFixture, phase: str
) -> None:
    thread_started = Event()
    finish_thread = Event()
    scanner = mocker.Mock(spec=UploadScanner)
    formparsers = sys.modules["starlette.formparsers"]
    real_spool = formparsers.SpooledTemporaryFile
    files = []

    def pause() -> None:
        thread_started.set()
        assert finish_thread.wait(timeout=10)

    def paused(method):
        def run(*args):
            pause()
            return method(*args)

        return run

    def make_spool(**kwargs):
        file = real_spool(**kwargs)
        if phase == "spool":
            file.write = paused(file.write)
        elif phase == "close":
            file.close = paused(file.close)
        files.append(file)
        return file

    spool = mocker.patch.object(
        formparsers, "SpooledTemporaryFile", side_effect=make_spool
    )
    if phase in {"spool", "close"}:
        mocker.patch.object(formparsers.MultiPartParser, "spool_max_size", 1)
    else:
        scanner.scan.side_effect = lambda _content: pause()
    client, _, _, _ = isolated_client(
        mocker, scanner=scanner, conversion_upload_max_in_flight=1
    )
    fastapi_app(client).state.components.jobs.submit.return_value = job(), False
    body = (
        b'--private\r\nContent-Disposition: form-data; name="output"\r\n\r\ndocx\r\n'
        b'--private\r\nContent-Disposition: form-data; name="source"; filename="a.md"'
        b"\r\n\r\n# Text\r\n--private--\r\n"
    )

    async def submit():
        receive = mocker.AsyncMock(return_value={"type": "http.request", "body": body})
        send = mocker.AsyncMock()
        await fastapi_app(client)(_conversion_scope(), receive, send)
        return send.await_args_list[0].args[0]["status"]

    async def exercise() -> None:
        upload = asyncio.create_task(submit())
        try:
            assert await asyncio.to_thread(thread_started.wait, 5)
            upload.cancel()
            assert await submit() == 503
            assert not upload.done()
        finally:
            finish_thread.set()
            (outcome,) = await asyncio.gather(upload, return_exceptions=True)
        assert isinstance(outcome, asyncio.CancelledError)
        assert spool.call_count == 1
        assert files[0].closed
        fastapi_app(client).state.components.jobs.submit.assert_not_called()
        assert await submit() == 202

    asyncio.run(exercise())


@pytest.mark.unit
def test_conversion_keeps_slot_until_multipart_validation_response_finishes(
    mocker: MockerFixture,
) -> None:
    client, _, _, _ = isolated_client(mocker, conversion_upload_max_in_flight=1)
    body = (
        b'--private\r\nContent-Disposition: form-data; name="unexpected"\r\n\r\n'
        + b"x" * 512_000
        + b"\r\n--private--\r\n"
    )

    async def exercise() -> None:
        sending_error = asyncio.Event()
        finish_response = asyncio.Event()

        async def blocked_send(message):
            if message["type"] == "http.response.body":
                sending_error.set()
                await finish_response.wait()

        def receive_body():
            return mocker.AsyncMock(return_value={"type": "http.request", "body": body})

        first = asyncio.create_task(
            fastapi_app(client)(_conversion_scope(), receive_body(), blocked_send)
        )
        try:
            await asyncio.wait_for(sending_error.wait(), timeout=5)
            receive = receive_body()
            send = mocker.AsyncMock()
            await fastapi_app(client)(_conversion_scope(), receive, send)
            receive.assert_not_awaited()
            assert send.await_args_list[0].args[0]["status"] == 503
        finally:
            finish_response.set()
            await first

        send = mocker.AsyncMock()
        await fastapi_app(client)(_conversion_scope(), receive_body(), send)
        assert send.await_args_list[0].args[0]["status"] == 422

    asyncio.run(exercise())


@pytest.mark.unit
@pytest.mark.parametrize("phase", ["waiting", "before_read", "after_read"])
def test_conversion_body_deadline_closes_partial_spool(
    mocker: MockerFixture, phase: str
) -> None:
    scanner = mocker.Mock(spec=UploadScanner)
    client, _, _, _ = isolated_client(
        mocker,
        scanner=scanner,
        conversion_upload_max_in_flight=1,
        conversion_upload_body_timeout_seconds=0.25,
    )
    if phase != "waiting":
        # A buffered chunk can arrive even if the event loop has not dispatched
        # the timer callback yet. Check the clock before and after each receive.
        mocker.patch(
            "markweave.http.routers.conversions.current_time",
            side_effect=([0, 0, 0, 1] if phase == "before_read" else [0, 0, 0, 0, 1])
            * 2,
        )
    spool = mocker.spy(sys.modules["starlette.formparsers"], "SpooledTemporaryFile")
    part = b'--private\r\nContent-Disposition: form-data; name="source"; filename="a.md"\r\n\r\n'

    async def receive():
        if spool.call_count == 0 or spool.spy_return.closed:
            return {
                "type": "http.request",
                "body": part + b"x" * 2_000_000,
                "more_body": True,
            }
        if phase == "after_read":
            return {"type": "http.request", "body": b"\r\n--private--\r\n"}
        return await asyncio.Future()

    for _ in range(2):
        send = mocker.AsyncMock()
        _conversion_asgi_request(client, receive, send)
        assert send.await_args_list[0].args[0]["status"] == 408
        assert (b"connection", b"close") in send.await_args_list[0].args[0]["headers"]
        assert json.loads(send.await_args_list[1].args[0]["body"])["error"]["code"] == (
            "CONVERSION_UPLOAD_TIMED_OUT"
        )
        assert spool.spy_return.closed
    scanner.scan.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("cancel", [False, True])
def test_conversion_releases_spooled_upload_on_disconnect_or_cancellation(
    mocker: MockerFixture, cancel: bool
) -> None:
    scanner = mocker.Mock(spec=UploadScanner)
    client, _, _, _ = isolated_client(mocker, scanner=scanner)
    spool = mocker.spy(sys.modules["starlette.formparsers"], "SpooledTemporaryFile")
    part = b'--private\r\nContent-Disposition: form-data; name="source"; filename="a.md"\r\n\r\n'

    async def exercise() -> None:
        receiving = asyncio.Event()
        stop = asyncio.Event()
        send = mocker.AsyncMock()

        async def receive():
            if not receiving.is_set():
                receiving.set()
                return {
                    "type": "http.request",
                    "body": part + b"x" * 2_000_000,
                    "more_body": True,
                }
            stop.set()
            if cancel:
                await asyncio.Future()
            return {"type": "http.disconnect"}

        for _ in range(5):
            receiving.clear()
            stop.clear()
            upload = asyncio.create_task(
                fastapi_app(client)(_conversion_scope(), receive, send)
            )
            await asyncio.wait_for(stop.wait(), timeout=5)
            assert spool.spy_return is not None
            if cancel:
                upload.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await upload
            else:
                await upload
            assert spool.spy_return.closed
        assert spool.call_count == 5
        scanner.scan.assert_not_called()

    asyncio.run(exercise())


@pytest.mark.unit
def test_template_body_is_bounded_before_authentication_and_multipart_parsing(
    mocker: MockerFixture,
) -> None:
    client, auth, _, _ = isolated_client(mocker)
    with client:
        response = client.post(
            "/api/v1/templates",
            content=b"x" * 5_001,
            headers={"Content-Type": "multipart/form-data; boundary=private"},
        )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "TEMPLATE_REQUEST_TOO_LARGE"
    auth.authenticate.assert_not_called()

    with client:
        patch_response = client.patch(
            f"/api/v1/templates/{uuid4()}",
            content=b"x" * 4_097,
            headers={"Content-Type": "application/json"},
        )
    assert patch_response.status_code == 413
    assert patch_response.json()["error"]["code"] == "TEMPLATE_REQUEST_TOO_LARGE"


@pytest.mark.unit
def test_conversion_http_adapter_delegates_all_safe_routes(
    mocker: MockerFixture,
) -> None:
    client, _, admin, _ = isolated_client(mocker)
    jobs = fastapi_app(client).state.components.jobs
    queued = job(owner_id=admin.id)
    succeeded = job(
        owner_id=admin.id,
        output=JobOutput.PDF,
        state=JobState.SUCCEEDED,
        step=JobStep.COMPLETE,
        progress=100,
        result_object_id=uuid4(),
        result_manifest_object_id=uuid4(),
        source_filename="source.md",
        source_kind=SourceKind.MARKDOWN,
        source_sha256="1" * 64,
        source_size=1,
    )
    jobs.submit.return_value = (queued, False)
    jobs.list_owner.return_value = JobPage((queued,), 1, 0, 50)
    jobs.get_visible.return_value = queued
    jobs.cancel.return_value = queued
    jobs.download.return_value = (succeeded, b"result")
    jobs.download_manifest.return_value = (succeeded, b'{"trace":true}')
    headers = {"X-CSRF-Token": "csrf-token", "Idempotency-Key": "request"}
    data = {
        "template_id": str(queued.template_id),
        "template_version_id": str(queued.template_version_id),
        "output": queued.output.value,
    }
    with client:
        created = client.post(
            "/api/v1/conversions",
            headers=headers,
            files={"source": ("source.md", b"# source")},
            data=data,
        )
        assert created.status_code == 202
        assert created.headers["Retry-After"] == "1"
        assert client.get("/api/v1/conversions").json()["total"] == 1
        assert (
            client.get(
                "/api/v1/conversions?output_family=presentation&expired=false"
            ).status_code
            == 200
        )
        jobs.list_owner.assert_called_with(
            admin.id,
            offset=0,
            limit=50,
            output_family=JobOutputFamily.PRESENTATION,
            expired=False,
        )
        assert client.get(f"/api/v1/conversions/{queued.id}").status_code == 200
        assert (
            client.delete(
                f"/api/v1/conversions/{queued.id}", headers=headers
            ).status_code
            == 200
        )
        result = client.get(f"/api/v1/conversions/{queued.id}/result")
        assert result.content == b"result"
        assert result.headers["Content-Disposition"] == (
            'attachment; filename="source.pdf"'
        )
        assert result.headers["Cache-Control"] == "private, no-store"
        assert result.headers["X-Content-Type-Options"] == "nosniff"
        manifest = client.get(f"/api/v1/conversions/{queued.id}/result/manifest")
        assert manifest.json() == {"trace": True}
        assert manifest.headers["Cache-Control"] == "private, no-store"
        assert "traceability.json" in manifest.headers["Content-Disposition"]
        template_free = job(
            owner_id=admin.id,
            template_id=None,
            template_version_id=None,
        )
        jobs.submit.return_value = (template_free, False)
        created_without_template = client.post(
            "/api/v1/conversions",
            headers=headers,
            files={"source": ("source.md", b"# default")},
            data={"output": "docx"},
        )
        assert created_without_template.status_code == 202
        assert created_without_template.json()["template_mode"] == "pandoc-default"
        submitted_request = jobs.submit.call_args.args[0]
        assert submitted_request.template_id is None
        assert submitted_request.template_version_id is None
        jobs.submit.return_value = (queued, False)
        assert (
            client.post(
                "/api/v1/conversions",
                headers=headers,
                files={"source": ("source.md", b"# partial")},
                data={"output": "docx", "template_id": str(queued.template_id)},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/conversions",
                headers=headers,
                files={"source": ("source.md", b"")},
                data=data,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/conversions",
                headers=headers,
                files={"source": ("source.md", b"x" * 1_000_001)},
                data=data,
            ).status_code
            == 413
        )
        assert (
            client.post(
                "/api/v1/conversions",
                headers=headers,
                files={"source": ("source.txt", b"valid")},
                data=data,
            ).status_code
            == 422
        )
        jobs.submit.side_effect = ValueError
        assert (
            client.post(
                "/api/v1/conversions",
                headers=headers,
                files={"source": ("source.md", b"valid")},
                data=data,
            ).status_code
            == 422
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source_filename", "output", "fallback_stem", "expected"),
    [
        (
            "fichier1.md",
            JobOutput.DOCX,
            "unused",
            'attachment; filename="fichier1.docx"',
        ),
        (
            "rapport.final.ZIP",
            JobOutput.PDF,
            "unused",
            'attachment; filename="rapport.final.pdf"',
        ),
        (
            'résumé "final".md',
            JobOutput.BOTH,
            "unused",
            "attachment; filename*=UTF-8''r%C3%A9sum%C3%A9%20%22final%22.zip",
        ),
        (
            None,
            JobOutput.DOCX,
            "conversion-legacy-id",
            'attachment; filename="conversion-legacy-id.docx"',
        ),
    ],
)
def test_result_content_disposition_preserves_safe_source_stem(
    source_filename: str | None,
    output: JobOutput,
    fallback_stem: str,
    expected: str,
) -> None:
    assert (
        _result_content_disposition(
            source_filename, output, fallback_stem=fallback_stem
        )
        == expected
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("error", "expected_status", "expected_code"),
    (
        (
            JobUserQuotaExceededError(),
            429,
            "CONVERSION_USER_QUOTA_EXCEEDED",
        ),
        (
            JobQueueCapacityExceededError(),
            503,
            "CONVERSION_QUEUE_CAPACITY_EXCEEDED",
        ),
    ),
)
def test_conversion_capacity_errors_are_stable_and_retryable(
    mocker: MockerFixture,
    error: Exception,
    expected_status: int,
    expected_code: str,
) -> None:
    client, _, admin, _ = isolated_client(mocker)
    queued = job(owner_id=admin.id)
    fastapi_app(client).state.components.jobs.submit.side_effect = error

    with client:
        response = client.post(
            "/api/v1/conversions",
            headers={"X-CSRF-Token": "csrf-token"},
            files={"source": ("source.md", b"# source")},
            data={
                "template_id": str(queued.template_id),
                "template_version_id": str(queued.template_version_id),
                "output": "docx",
            },
        )

    assert response.status_code == expected_status
    assert response.headers["Retry-After"] == "1"
    assert response.json() == {
        "error": {
            "code": expected_code,
            "message": (
                "The active conversion quota is exhausted."
                if expected_status == 429
                else "The conversion queue is at capacity."
            ),
        }
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    ("error", "status_code", "code"),
    (
        (MalwareDetectedError(), 422, "UPLOAD_MALWARE_DETECTED"),
        (MalwareScannerUnavailableError(), 503, "UPLOAD_SCANNER_UNAVAILABLE"),
    ),
)
def test_upload_scan_fails_before_conversion_persistence_with_stable_errors(
    mocker: MockerFixture,
    error: Exception,
    status_code: int,
    code: str,
) -> None:
    scanner = mocker.Mock(spec=UploadScanner)
    scanner.scan.side_effect = error
    client, _, admin, _ = isolated_client(mocker, scanner=scanner)
    queued = job(owner_id=admin.id)
    with client:
        response = client.post(
            "/api/v1/conversions",
            headers={"X-CSRF-Token": "csrf-token"},
            files={"source": ("private-name.md", b"private content")},
            data={
                "template_id": str(queued.template_id),
                "template_version_id": str(queued.template_version_id),
                "output": "docx",
            },
        )
    assert response.status_code == status_code
    assert response.json()["error"]["code"] == code
    scanner.scan.assert_called_once_with(b"private content")
    fastapi_app(client).state.components.jobs.submit.assert_not_called()


@pytest.mark.unit
def test_template_upload_scan_fails_before_validation_or_persistence(
    mocker: MockerFixture,
) -> None:
    scanner = mocker.Mock(spec=UploadScanner)
    scanner.scan.side_effect = MalwareScannerUnavailableError
    client, _, _, _ = isolated_client(mocker, scanner=scanner)
    templates = mocker.Mock(spec=TemplateService)
    object.__setattr__(fastapi_app(client).state.components, "templates", templates)
    with client:
        response = client.post(
            "/api/v1/templates",
            headers={"X-CSRF-Token": "csrf-token"},
            data={
                "name": "Template",
                "description": "Description",
                "expected_fonts": "Calibri",
            },
            files={"content": ("private-name.docx", b"private content")},
        )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "UPLOAD_SCANNER_UNAVAILABLE"
    scanner.scan.assert_called_once_with(b"private content")
    templates.create_versioned.assert_not_called()


@pytest.mark.unit
def test_template_http_adapter_delegates_contract_and_rejects_bad_etags(
    mocker: MockerFixture,
) -> None:
    client, _auth, admin, _alice = isolated_client(mocker)
    templates = mocker.Mock(spec=TemplateService)
    object.__setattr__(fastapi_app(client).state.components, "templates", templates)
    template = TemplateIdentity(
        uuid4(),
        admin.id,
        "Name",
        "Description",
        TemplateStatus.ACTIVE,
        1,
        uuid4(),
    )
    version = TemplateVersion(
        template.current_version_id or uuid4(),
        template.id,
        1,
        admin.id,
        "a" * 64,
        10,
        datetime.now(UTC),
        admin.id,
    )
    changed = TemplateIdentity(
        template.id,
        admin.id,
        "Changed",
        "Updated",
        TemplateStatus.ACTIVE,
        2,
        version.id,
    )
    templates.search.return_value = TemplatePage((template,), 1, 0, 20)
    templates.create_versioned.return_value = (template, version)
    templates.get_visible.return_value = template
    templates.update_metadata.return_value = changed
    templates.replace.return_value = (changed, version)
    templates.list_versions.return_value = (version,)
    templates.download.return_value = (template, version, b"docx")
    templates.restore.return_value = (changed, version)
    templates.archive.return_value = changed
    csrf = {"X-CSRF-Token": "csrf-token"}
    etag = f'"template-{template.id}-1"'

    with client:
        assert client.get("/api/v1/templates").json()["total"] == 1
        created = client.post(
            "/api/v1/templates",
            headers=csrf,
            data={
                "name": "Name",
                "description": "Description",
                "expected_fonts": "Calibri",
            },
            files={"content": ("template.docx", b"docx")},
        )
        assert created.status_code == 201
        assert client.get(f"/api/v1/templates/{template.id}").headers["etag"] == etag
        for invalid in (
            None,
            "bad",
            f'"template-{template.id}-x"',
            f'"template-{template.id}-0"',
        ):
            headers = dict(csrf)
            if invalid is not None:
                headers["If-Match"] = invalid
            response = client.patch(
                f"/api/v1/templates/{template.id}",
                headers=headers,
                json={"name": "Changed", "description": "Updated"},
            )
            assert response.status_code in {412, 428}
        patched = client.patch(
            f"/api/v1/templates/{template.id}",
            headers={**csrf, "If-Match": etag},
            json={"name": "Changed", "description": "Updated"},
        )
        assert patched.status_code == 200
        replaced = client.put(
            f"/api/v1/templates/{template.id}/content",
            headers={**csrf, "If-Match": etag},
            files={"content": ("template.docx", b"docx")},
            data={"expected_fonts": "Calibri"},
        )
        assert replaced.status_code == 201
        empty = client.put(
            f"/api/v1/templates/{template.id}/content",
            headers={**csrf, "If-Match": etag},
            files={"content": ("empty.docx", b"")},
            data={"expected_fonts": "Calibri"},
        )
        assert empty.status_code == 422
        assert empty.json()["error"]["code"] == "TEMPLATE_INVALID_PACKAGE"
        exact_limit = client.put(
            f"/api/v1/templates/{template.id}/content",
            headers={**csrf, "If-Match": etag},
            files={"content": ("limit.docx", b"x" * 1_000)},
            data={"expected_fonts": "Calibri"},
        )
        assert exact_limit.status_code == 201
        oversized = client.put(
            f"/api/v1/templates/{template.id}/content",
            headers={**csrf, "If-Match": etag},
            files={"content": ("large.docx", b"x" * 1_001)},
            data={"expected_fonts": "Calibri"},
        )
        assert oversized.status_code == 413
        assert (
            client.get(f"/api/v1/templates/{template.id}/versions").status_code == 200
        )
        for path in (
            f"/api/v1/templates/{template.id}/content",
            f"/api/v1/templates/{template.id}/versions/{version.id}/content",
        ):
            _assert_template_download_response(client.get(path), template, version)
        assert (
            client.post(
                f"/api/v1/templates/{template.id}/versions/{version.id}/restore",
                headers={**csrf, "If-Match": etag},
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/templates/{template.id}/archive",
                headers={**csrf, "If-Match": etag},
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"/api/v1/templates/{template.id}/preferred", headers=csrf
            ).status_code
            == 204
        )
        assert (
            client.delete("/api/v1/template-preference", headers=csrf).status_code
            == 204
        )
        assert (
            client.put(
                f"/api/v1/templates/{template.id}/system-fallback", headers=csrf
            ).status_code
            == 204
        )
        assert (
            client.delete(
                f"/api/v1/templates/{template.id}",
                headers={**csrf, "If-Match": etag},
            ).status_code
            == 204
        )

    templates.delete.assert_called_once_with(admin, template.id, expected_revision=1)
