"""Unit tests for fail-closed application configuration."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from markweave.config import ConfigurationError, MalwareScanningMode, Settings
from markweave.conversion.processor import pandoc_heap_caps
from tests.settings import template_settings

TEMPLATE_REQUIRED_FIELDS = tuple(template_settings())


def _environment_configuration(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        **template_settings(),
        "initial_admin_username": "admin",
        "initial_admin_password": "secret",
        "storage_profile": "standalone",
        "standalone_data_directory": "/data",
        "conversion_upload_max_bytes": 1_000_000,
        "conversion_request_max_bytes": 1_100_000,
        "conversion_retry_after_seconds": 1,
        "job_result_retention_seconds": 3_600,
    }
    values.update(overrides)
    return values


def _set_environment_configuration(
    monkeypatch: pytest.MonkeyPatch, **overrides: object
) -> None:
    for field_name in Settings.model_fields:
        monkeypatch.delenv(f"MARKWEAVE_{field_name.upper()}", raising=False)
        monkeypatch.delenv(f"MD_CONVERTER_{field_name.upper()}", raising=False)
    for field_name, value in _environment_configuration(**overrides).items():
        if value is not None:
            monkeypatch.setenv(f"MARKWEAVE_{field_name.upper()}", str(value))


@pytest.mark.unit
def test_security_defaults_and_secret_redaction() -> None:
    secret = "do-not-" + "print"
    settings = Settings(
        **template_settings(),
        initial_admin_username="admin",
        initial_admin_password=secret,
        storage_profile="standalone",
        standalone_data_directory=Path("/data"),
        conversion_upload_max_bytes=1_000_000,
        conversion_request_max_bytes=1_100_000,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3_600,
    )
    assert settings.argon2_memory_cost == 19_456
    assert settings.argon2_time_cost == 2
    assert settings.argon2_parallelism == 1
    assert settings.session_token_bytes == 32
    assert settings.session_idle_seconds == 1_800
    assert settings.session_absolute_seconds == 28_800
    assert settings.template_version_retention_seconds == 31_536_000
    assert settings.template_min_retained_versions == 10
    assert settings.audit_retention_seconds == 31_536_000
    assert (settings.clamav_host, settings.clamav_port) == ("127.0.0.1", 3310)
    assert settings.clamav_timeout_seconds == 5
    assert settings.database_connect_timeout_seconds == 5
    assert settings.malware_scanning_mode is MalwareScanningMode.CLAMAV
    assert settings.public_origin is None
    assert settings.insecure_evaluation_mode is False
    assert settings.conversion_upload_max_in_flight == 4
    assert settings.presentation_preview_max_processes == 1
    assert settings.presentation_preview_max_per_user == 1
    assert settings.presentation_preview_timeout_seconds == 120
    assert settings.presentation_preview_memory_limit_bytes == 1_073_741_824
    assert settings.conversion_upload_body_timeout_seconds == 120
    assert settings.conversion_blockquote_max_line_visits == 256
    assert settings.conversion_blockquote_timeout_seconds == 3
    assert settings.reversion_upload_max_bytes is None
    assert settings.reversion_request_max_bytes is None
    assert settings.reversion_retry_after_seconds is None
    assert settings.reversion_result_retention_seconds is None
    assert settings.reversion_active_limit_per_user is None
    assert settings.composer_enabled is False
    assert secret not in repr(settings)


@pytest.mark.unit
def test_composer_egress_requires_complete_explicit_operator_policy() -> None:
    with pytest.raises(
        ValidationError, match="Composer connection policy must be complete"
    ):
        Settings.model_validate(_environment_configuration(composer_enabled=True))

    configured = Settings.model_validate(
        _environment_configuration(
            composer_enabled=True,
            composer_allowed_destinations=["litellm.example.test:443"],
            composer_allowed_networks=["192.0.2.0/24"],
            composer_secret_key_path="/run/secrets/composer-envelope-key",  # noqa: S106 - path
            composer_upload_max_bytes=8192,
            composer_http_request_max_bytes=9216,
            composer_maximum_request_bytes=4096,
            composer_maximum_response_bytes=4096,
            composer_maximum_models=8,
            composer_maximum_allowed_users=100,
            composer_maximum_model_name_length=128,
            composer_maximum_credential_bytes=8192,
            composer_maximum_output_tokens=1024,
            composer_maximum_concurrent_calls=2,
            composer_retry_after_seconds=3,
            composer_timeout_seconds=5.0,
            composer_pending_publication_stale_seconds=30.0,
            composer_draft_retention_seconds=3600,
        )
    )
    assert configured.composer_enabled
    assert configured.composer_allowed_destinations == ("litellm.example.test:443",)
    assert configured.composer_retry_after_seconds == 3

    with pytest.raises(
        ValidationError, match="Composer connection policy must be complete"
    ):
        Settings.model_validate(
            {**configured.model_dump(), "composer_retry_after_seconds": None}
        )

    larger_explicit_ceiling = Settings.model_validate(
        {**configured.model_dump(), "composer_maximum_allowed_users": 1001}
    )
    assert larger_explicit_ceiling.composer_maximum_allowed_users == 1001

    with pytest.raises(ValidationError, match="Composer connection policy is invalid"):
        Settings.model_validate(
            {
                **configured.model_dump(),
                "composer_secret_key_path": "relative-key",
            }
        )

    delegated = Settings.model_validate(
        {
            **configured.model_dump(),
            "composer_admin_policy_delegated": True,
            "composer_allowed_destinations": [],
            "composer_allowed_networks": [],
        }
    )
    assert delegated.composer_admin_policy_delegated
    for override in (
        {"composer_allowed_destinations": ["litellm.example.test:443"]},
        {"storage_profile": "distributed"},
    ):
        with pytest.raises(ValidationError, match="Delegated Composer setup"):
            Settings.model_validate({**delegated.model_dump(), **override})


@pytest.mark.unit
def test_webhooks_are_off_by_default_and_require_a_coherent_policy() -> None:
    defaults = Settings.model_validate(_environment_configuration())
    assert not defaults.webhooks_enabled
    assert defaults.webhook_allowed_ports == (443,)
    with pytest.raises(ValidationError, match="absolute secret key path"):
        Settings.model_validate(_environment_configuration(webhooks_enabled=True))
    with pytest.raises(ValidationError, match="absolute secret key path"):
        Settings.model_validate(
            _environment_configuration(
                webhooks_enabled=True,
                webhook_secret_key_path="/run/secrets/webhook-key",  # noqa: S106 - path
                webhook_ca_bundle_path="relative-ca.pem",
            )
        )
    with pytest.raises(ValidationError, match="Webhook"):
        Settings.model_validate(
            _environment_configuration(
                webhooks_enabled=True,
                webhook_secret_key_path="/run/secrets/webhook-key",  # noqa: S106 - path
                webhook_private_networks='["127.0.0.0/8"]',
            )
        )
    configured = Settings.model_validate(
        _environment_configuration(
            webhooks_enabled=True,
            webhook_secret_key_path="/run/secrets/webhook-key",  # noqa: S106 - path
            webhook_ca_bundle_path="/run/webhook-ca.pem",
            webhook_allowed_ports="[443, 8443]",
            webhook_allowed_hosts='["*.example.com"]',
            webhook_private_networks='["10.20.0.0/16"]',
            webhook_http_networks='["10.20.30.0/24"]',
        )
    )
    assert configured.webhook_allowed_ports == (443, 8443)
    assert configured.webhook_allowed_hosts == ("*.example.com",)
    assert configured.webhook_http_networks == ("10.20.30.0/24",)


@pytest.mark.unit
def test_reverse_lifecycle_limits_are_optional_but_strictly_positive() -> None:
    configured = Settings.model_validate(
        _environment_configuration(
            reversion_upload_max_bytes=4_194_304,
            reversion_request_max_bytes=4_300_000,
            reversion_retry_after_seconds=3,
            reversion_result_retention_seconds=86_400,
            reversion_active_limit_per_user=2,
        )
    )
    assert configured.reversion_upload_max_bytes == 4_194_304
    assert configured.reversion_request_max_bytes == 4_300_000
    assert configured.reversion_retry_after_seconds == 3
    assert configured.reversion_result_retention_seconds == 86_400
    assert configured.reversion_active_limit_per_user == 2

    for field_name in (
        "reversion_upload_max_bytes",
        "reversion_request_max_bytes",
        "reversion_retry_after_seconds",
        "reversion_result_retention_seconds",
        "reversion_active_limit_per_user",
    ):
        for invalid in (0, -1):
            with pytest.raises(ValidationError):
                Settings.model_validate(
                    _environment_configuration(**{field_name: invalid})
                )

    with pytest.raises(
        ValidationError, match="reversion request limit must exceed the source limit"
    ):
        Settings.model_validate(
            _environment_configuration(
                reversion_upload_max_bytes=4_194_304,
                reversion_request_max_bytes=4_194_304,
            )
        )


@pytest.mark.unit
def test_public_origin_loads_from_environment_and_is_canonicalized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = {
        "MARKWEAVE_INITIAL_ADMIN_USERNAME": "admin",
        "MARKWEAVE_INITIAL_ADMIN_PASSWORD": "secret",
        "MARKWEAVE_STORAGE_PROFILE": "standalone",
        "MARKWEAVE_STANDALONE_DATA_DIRECTORY": "/data",
        "MARKWEAVE_CONVERSION_UPLOAD_MAX_BYTES": "1000000",
        "MARKWEAVE_CONVERSION_REQUEST_MAX_BYTES": "1100000",
        "MARKWEAVE_CONVERSION_RETRY_AFTER_SECONDS": "1",
        "MARKWEAVE_JOB_RESULT_RETENTION_SECONDS": "3600",
        "MARKWEAVE_PUBLIC_ORIGIN": "https://Converter.Example:8443",
    }
    values.update(
        {
            f"MARKWEAVE_{name.upper()}": value
            for name, value in template_settings().items()
        }
    )
    for name, value in values.items():
        monkeypatch.setenv(name, str(value))

    settings = Settings.load()

    assert str(settings.public_origin) == "https://converter.example:8443/"


@pytest.mark.unit
def test_insecure_evaluation_mode_can_be_explicitly_enabled_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = {
        "MARKWEAVE_INITIAL_ADMIN_USERNAME": "admin",
        "MARKWEAVE_INITIAL_ADMIN_PASSWORD": "secret",
        "MARKWEAVE_STORAGE_PROFILE": "standalone",
        "MARKWEAVE_STANDALONE_DATA_DIRECTORY": "/data",
        "MARKWEAVE_CONVERSION_UPLOAD_MAX_BYTES": "1000000",
        "MARKWEAVE_CONVERSION_REQUEST_MAX_BYTES": "1100000",
        "MARKWEAVE_CONVERSION_RETRY_AFTER_SECONDS": "1",
        "MARKWEAVE_JOB_RESULT_RETENTION_SECONDS": "3600",
        "MARKWEAVE_INSECURE_EVALUATION_MODE": "true",
    }
    values.update(
        {
            f"MARKWEAVE_{name.upper()}": value
            for name, value in template_settings().items()
        }
    )
    for name, value in values.items():
        monkeypatch.setenv(name, str(value))

    assert Settings.load().insecure_evaluation_mode is True


@pytest.mark.unit
def test_canonical_environment_loads_without_legacy_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_environment_configuration(monkeypatch, host="127.0.0.1", port=8000)

    settings = Settings.load()

    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.session_cookie_name == "md_converter_session"
    assert settings.worker_max_lease_recoveries == 3


@pytest.mark.unit
@pytest.mark.parametrize("value", ["0", "2", "1000"])
def test_forward_recovery_cap_loads_from_environment(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _set_environment_configuration(monkeypatch, worker_max_lease_recoveries=value)
    assert Settings.load().worker_max_lease_recoveries == int(value)


@pytest.mark.unit
@pytest.mark.parametrize(("value", "visits"), [("512.0", 512), ("65536", 65_536)])
def test_blockquote_visit_limit_can_be_raised_from_environment(
    monkeypatch: pytest.MonkeyPatch, value: str, visits: int
) -> None:
    _set_environment_configuration(
        monkeypatch, conversion_blockquote_max_line_visits=value
    )
    assert Settings.load().conversion_blockquote_max_line_visits == visits


@pytest.mark.unit
def test_blockquote_cpu_budget_can_be_raised_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_environment_configuration(
        monkeypatch, conversion_blockquote_timeout_seconds="5e0"
    )
    assert Settings.load().conversion_blockquote_timeout_seconds == 5


@pytest.mark.unit
def test_blockquote_visit_limit_rejects_non_ascii_digits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_environment_configuration(
        monkeypatch, conversion_blockquote_max_line_visits="\uff15\uff11\uff12"
    )
    with pytest.raises(ConfigurationError):
        Settings.load()


MIB = 1024 * 1024


@pytest.mark.unit
@pytest.mark.parametrize(
    ("budget", "configured", "writer", "reader"),
    [
        # Half the budget, clamped between 256 and 640 MiB.
        (768 * MIB, "", 384 * MIB, 384 * MIB),
        (1024 * MIB, None, 512 * MIB, 384 * MIB),
        (512 * MIB, None, 256 * MIB, 256 * MIB),
        (200 * MIB, None, 256 * MIB, 256 * MIB),
        (4096 * MIB, None, 640 * MIB, 384 * MIB),
        # A configured value keeps 256 MiB of the budget free.
        (768 * MIB, 2048 * MIB, 512 * MIB, 384 * MIB),
        (4096 * MIB, 2048 * MIB, 2048 * MIB, 384 * MIB),
        (768 * MIB, 256 * MIB, 256 * MIB, 256 * MIB),
        (300 * MIB, 1024 * MIB, 128 * MIB, 128 * MIB),
    ],
)
def test_pandoc_heap_caps_derive_from_the_worker_budget(
    monkeypatch: pytest.MonkeyPatch,
    budget: int,
    configured: int | str | None,
    writer: int,
    reader: int,
) -> None:
    _set_environment_configuration(
        monkeypatch,
        worker_memory_budget_bytes=budget,
        conversion_pandoc_heap_max_bytes=configured,
    )
    settings = Settings.load()
    assert settings.conversion_pandoc_heap_max_bytes == (configured or None)
    assert pandoc_heap_caps(settings) == {
        "writer_heap_bytes": writer,
        "reader_heap_bytes": reader,
    }


@pytest.mark.unit
def test_footnote_expansion_budget_is_the_largest_admitted_source() -> None:
    settings = Settings.model_validate(
        _environment_configuration(conversion_max_decompressed_bytes=3_000_000)
    )
    assert settings.footnote_expansion_max_bytes == 12_000_000
    narrow = Settings.model_validate(
        _environment_configuration(
            conversion_max_decompressed_bytes=500_000,
            conversion_large_archive_override=False,
        )
    )
    assert narrow.footnote_expansion_max_bytes == 1_000_000


@pytest.mark.unit
@pytest.mark.parametrize("value", ["-1", "1.5", "1001", "2147483647"])
def test_invalid_forward_recovery_cap_fails_configuration(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _set_environment_configuration(monkeypatch, worker_max_lease_recoveries=value)
    with pytest.raises(ConfigurationError):
        Settings.load()


@pytest.mark.unit
def test_deprecated_idle_environment_input_is_never_silently_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_environment_configuration(monkeypatch, session_idle_seconds=1200)

    with pytest.warns(FutureWarning, match="does not control"):
        assert Settings.load().session_idle_seconds == 1200


@pytest.mark.unit
@pytest.mark.parametrize(
    ("legacy", "value", "canonical"),
    [
        ("MD_CONVERTER_PORT", "8080", "MARKWEAVE_PORT"),
        ("MD_CONVERTER_HOST", "", "MARKWEAVE_HOST"),
        (
            "md_converter_initial_admin_password",
            "private-value",
            "MARKWEAVE_INITIAL_ADMIN_PASSWORD",
        ),
    ],
)
def test_removed_aliases_fail_even_with_valid_canonical_configuration(
    monkeypatch: pytest.MonkeyPatch, legacy: str, value: str, canonical: str
) -> None:
    _set_environment_configuration(monkeypatch, port=8080)
    monkeypatch.setenv(legacy, value)

    with pytest.raises(ConfigurationError) as caught:
        Settings.load()

    message = str(caught.value)
    assert f"{legacy.upper()} -> {canonical}" in message
    if value:
        assert value not in message


@pytest.mark.unit
def test_startup_reports_all_removed_aliases_before_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_environment_configuration(monkeypatch, initial_admin_password=None)
    monkeypatch.setenv("MD_CONVERTER_INITIAL_ADMIN_PASSWORD", "private-value")
    monkeypatch.setenv("MD_CONVERTER_PORT", "invalid-port")

    with pytest.raises(ConfigurationError) as caught:
        Settings.load()

    assert str(caught.value) == (
        "Legacy configuration variables were removed. Rename "
        "MD_CONVERTER_INITIAL_ADMIN_PASSWORD -> MARKWEAVE_INITIAL_ADMIN_PASSWORD, "
        "MD_CONVERTER_PORT -> MARKWEAVE_PORT."
    )


@pytest.mark.unit
def test_unrecognized_legacy_name_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_environment_configuration(monkeypatch, port=8000)
    monkeypatch.setenv("MD_CONVERTER_UNKNOWN", "ignored")

    assert Settings.load().port == 8000


@pytest.mark.unit
def test_conflicting_canonical_case_variants_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_environment_configuration(monkeypatch, port=8080)
    monkeypatch.setenv("markweave_port", "8081")

    with pytest.raises(
        ConfigurationError, match=r"^Invalid application configuration$"
    ):
        Settings.load()


@pytest.mark.unit
@pytest.mark.parametrize(
    "public_origin",
    [
        "ftp://converter.example",
        "https://user:password@converter.example",
        "https://converter.example/app",
        "https://converter.example?tenant=one",
        "https://converter.example#login",
    ],
)
def test_public_origin_rejects_non_origin_urls(public_origin: str) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate(
            {
                **template_settings(),
                "initial_admin_username": "admin",
                "initial_admin_password": "secret",
                "storage_profile": "standalone",
                "standalone_data_directory": "/data",
                "conversion_upload_max_bytes": 1_000_000,
                "conversion_request_max_bytes": 1_100_000,
                "conversion_retry_after_seconds": 1,
                "job_result_retention_seconds": 3_600,
                "public_origin": public_origin,
            }
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    "overrides",
    [
        {"initial_admin_username": " "},
        {"initial_admin_password": ""},
        {"session_token_bytes": 15},
        {"conversion_upload_max_bytes": 0},
        {"conversion_upload_max_in_flight": 0},
        {"presentation_preview_max_processes": 0},
        {"presentation_preview_max_processes": 65},
        {"presentation_preview_max_per_user": 0},
        {"presentation_preview_timeout_seconds": 0},
        {"presentation_preview_timeout_seconds": float("inf")},
        {"presentation_preview_memory_limit_bytes": 268_435_455},
        {"conversion_upload_body_timeout_seconds": 0},
        {"conversion_upload_body_timeout_seconds": float("inf")},
        {"conversion_blockquote_max_line_visits": 0},
        {"conversion_blockquote_max_line_visits": -1},
        {"conversion_blockquote_max_line_visits": 65_537},
        {"conversion_blockquote_timeout_seconds": 0},
        {"conversion_blockquote_timeout_seconds": float("inf")},
        {"conversion_pandoc_heap_max_bytes": 128 * 1024 * 1024 - 1},
        {"conversion_pandoc_heap_max_bytes": 0},
        {"conversion_request_max_bytes": 1_000_000},
        {"conversion_retry_after_seconds": 0},
        {"conversion_mermaid_max_total_source_bytes": 99_999},
        {"conversion_mermaid_max_total_output_bytes": 999_999},
        {"job_result_retention_seconds": 0},
        {"template_version_retention_seconds": 0},
        {"template_min_retained_versions": 9},
        {"template_max_compression_ratio": float("inf")},
        {"template_max_compression_ratio": float("nan")},
        {"audit_retention_seconds": 0},
        {"readiness_timeout_seconds": float("inf")},
        {"worker_metrics_bind_host": "bad host/private"},
        {"worker_metrics_port": 0},
        {"worker_metrics_max_connections": 0},
        {
            "worker_metrics_max_connections": 1,
            "worker_metrics_observation_limit": 2,
        },
        {"worker_metrics_accept_queue_size": 0},
        {"worker_metrics_request_timeout_seconds": float("inf")},
        {"clamav_port": 65_536},
        {"clamav_timeout_seconds": float("inf")},
        {"database_connect_timeout_seconds": 1},
        {"database_connect_timeout_seconds": 2.5},
        {"malware_scanning_mode": "disabled"},
    ],
)
def test_invalid_security_configuration_is_rejected(
    overrides: dict[str, object],
) -> None:
    values: dict[str, object] = {
        **template_settings(),
        "initial_admin_username": "admin",
        "initial_admin_password": "secret",
        "storage_profile": "standalone",
        "standalone_data_directory": "/data",
        "conversion_upload_max_bytes": 1_000_000,
        "conversion_request_max_bytes": 1_100_000,
        "conversion_retry_after_seconds": 1,
        "job_result_retention_seconds": 3_600,
    }
    values.update(overrides)
    with pytest.raises(ValidationError):
        Settings.model_validate(values)


@pytest.mark.unit
@pytest.mark.parametrize("duration", [float("inf"), float("nan")])
def test_template_recovery_duration_must_be_finite(duration: float) -> None:
    values: dict[str, object] = {
        **template_settings(),
        "initial_admin_username": "admin",
        "initial_admin_password": "secret",
        "storage_profile": "standalone",
        "standalone_data_directory": "/data",
        "conversion_upload_max_bytes": 1_000_000,
        "conversion_request_max_bytes": 1_100_000,
        "conversion_retry_after_seconds": 1,
        "job_result_retention_seconds": 3_600,
        "template_pending_publication_stale_seconds": duration,
    }

    with pytest.raises(ValidationError):
        Settings.model_validate(values)


@pytest.mark.unit
@pytest.mark.parametrize("missing", TEMPLATE_REQUIRED_FIELDS)
def test_template_runtime_configuration_has_no_implicit_defaults(
    missing: str,
) -> None:
    values: dict[str, object] = {
        **template_settings(),
        "initial_admin_username": "admin",
        "initial_admin_password": "secret",
        "storage_profile": "standalone",
        "standalone_data_directory": "/data",
        "conversion_upload_max_bytes": 1_000_000,
        "conversion_request_max_bytes": 1_100_000,
        "conversion_retry_after_seconds": 1,
        "job_result_retention_seconds": 3_600,
    }
    del values[missing]
    with pytest.raises(ValidationError):
        Settings.model_validate(values)


@pytest.mark.unit
def test_environment_load_failure_has_no_secret_or_field_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MARKWEAVE_INITIAL_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("MARKWEAVE_INITIAL_ADMIN_PASSWORD", "leak-me-not")
    monkeypatch.setenv("MARKWEAVE_SESSION_TOKEN_BYTES", "invalid")
    monkeypatch.setenv("MARKWEAVE_STORAGE_PROFILE", "standalone")
    monkeypatch.setenv("MARKWEAVE_STANDALONE_DATA_DIRECTORY", "/data")
    with pytest.raises(ConfigurationError) as caught:
        Settings.load()
    assert str(caught.value) == "Invalid application configuration"
    assert "leak-me-not" not in repr(caught.value)


@pytest.mark.unit
def test_environment_load_requires_bootstrap_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MARKWEAVE_INITIAL_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("MARKWEAVE_INITIAL_ADMIN_PASSWORD", raising=False)
    with pytest.raises(ConfigurationError, match="Invalid application configuration"):
        Settings.load()


@pytest.mark.unit
@pytest.mark.parametrize(
    "values",
    [
        {},
        {"storage_profile": "standalone"},
        {
            "storage_profile": "standalone",
            "standalone_data_directory": "/data",
            "s3_bucket": "mixed",
        },
        {"storage_profile": "distributed", "s3_bucket": "objects"},
        {
            "storage_profile": "distributed",
            "distributed_database_url": "sqlite:///mixed.db",
            "s3_bucket": "objects",
        },
        {
            "storage_profile": "distributed",
            "distributed_database_url": "postgresql+psycopg://db/app",
            "s3_bucket": "objects",
            "standalone_data_directory": "/data",
        },
        {
            "storage_profile": "distributed",
            "distributed_database_url": "postgresql+psycopg://db/app",
            "s3_bucket": "objects",
            "s3_access_key_id": "incomplete",
        },
        {
            "storage_profile": "distributed",
            "distributed_database_url": "postgresql+psycopg://db/app",
            "s3_bucket": " ",
        },
        {
            "storage_profile": "distributed",
            "distributed_database_url": "postgresql+psycopg://db/app",
            "s3_bucket": "objects",
            "s3_access_key_id": "",
            "s3_secret_access_key": "",
        },
    ],
)
def test_mixed_or_incomplete_storage_profiles_fail_fast(
    values: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate(
            {
                **template_settings(),
                "initial_admin_username": "admin",
                "initial_admin_password": "secret",
                "conversion_upload_max_bytes": 1_000_000,
                "conversion_request_max_bytes": 1_100_000,
                "conversion_retry_after_seconds": 1,
                "job_result_retention_seconds": 3_600,
                **values,
            }
        )


@pytest.mark.unit
def test_distributed_profile_accepts_aws_or_s3_compatible_credentials() -> None:
    admin_secret = "sec" + "ret"
    s3_secret = "secret" + "-key"
    settings = Settings(
        **template_settings(),
        initial_admin_username="admin",
        initial_admin_password=admin_secret,
        storage_profile="distributed",
        distributed_database_url="postgresql+psycopg://database/app",
        s3_bucket="objects",
        s3_endpoint_url="https://s3.example.test",
        s3_access_key_id="access",
        s3_secret_access_key=s3_secret,
        conversion_upload_max_bytes=1_000_000,
        conversion_request_max_bytes=1_100_000,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3_600,
    )
    assert settings.standalone_data_directory is None
    assert s3_secret not in repr(settings)
