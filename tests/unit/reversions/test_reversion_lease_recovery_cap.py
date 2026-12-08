"""Unit coverage for the reverse lease recovery limit (T201)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from pytest_mock import MockerFixture

from markweave.broker.models import AuthenticatedPrincipal
from markweave.config import Settings
from markweave.observability import (
    OperationalMetrics,
    QueueSnapshot,
    log_reversion_failure,
)
from markweave.reversion_jobs.models import ReversionLeaseRecoveryResult
from markweave.reversion_jobs.runtime import (
    ReversionWorkerRuntime,
    build_reversion_execution_policies,
)
from markweave.reversion_jobs.worker import ReversionWorker
from markweave.reversion_jobs.worker_maintenance import ReversionRecoveryResult
from tests.reversion_job_repository_contracts import NOW
from tests.unit.reversions.test_reversion_runtime_assembly import _settings
from tests.unit.reversions.test_reversion_worker_runtime import (
    BROKER_POLICY,
    CONTENT_LIMITS,
    POLICY,
)

pytestmark = pytest.mark.unit

EXHAUSTED = "lease_recovery_exhausted"


def test_recovery_result_reports_exhausted_jobs_apart_from_other_outcomes() -> None:
    first, second = uuid4(), uuid4()

    result = ReversionLeaseRecoveryResult(1, 2, 3, (first, second))

    assert result.outcomes == (1, 2, 3)
    assert result.exhausted == 2
    assert result.progressed == 8
    assert ReversionLeaseRecoveryResult(1, 0, 0).exhausted_job_ids == ()
    for invalid in ([first], (str(first),), (first, first)):
        with pytest.raises(ValueError, match="distinct UUIDs"):
            ReversionLeaseRecoveryResult(0, 0, 0, cast(Any, invalid))


@pytest.mark.parametrize("value", [0, 1_000])
def test_worker_policy_accepts_the_documented_recovery_limit_range(value: int) -> None:
    assert POLICY.max_lease_recoveries == 3
    assert replace(POLICY, max_lease_recoveries=value).max_lease_recoveries == value


@pytest.mark.parametrize("value", [-1, 1_001, True, 1.0])
def test_worker_policy_rejects_invalid_recovery_limits(value: object) -> None:
    with pytest.raises(ValueError, match="recovery limit"):
        replace(POLICY, max_lease_recoveries=cast(Any, value))


def test_settings_carry_the_reverse_recovery_limit_into_worker_policy(
    tmp_path: Path,
) -> None:
    default = build_reversion_execution_policies(_settings(tmp_path))
    configured = build_reversion_execution_policies(
        _settings(tmp_path, reversion_worker_max_lease_recoveries=0)
    )

    assert default.worker.max_lease_recoveries == 3
    assert configured.worker.max_lease_recoveries == 0


@pytest.mark.parametrize("value", [-1, 1_001])
def test_settings_reject_out_of_range_reverse_recovery_limits(
    tmp_path: Path, value: int
) -> None:
    with pytest.raises(ValueError, match="reversion_worker_max_lease_recoveries"):
        _settings(tmp_path, reversion_worker_max_lease_recoveries=value)


def test_settings_load_the_reverse_recovery_limit_from_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    values = _settings(tmp_path).model_dump(mode="json")
    for name, value in values.items():
        for prefix in ("MARKWEAVE_", "MD_CONVERTER_"):
            monkeypatch.delenv(prefix + name.upper(), raising=False)
        if value is not None and not isinstance(value, (list, dict)):
            monkeypatch.setenv("MARKWEAVE_" + name.upper(), str(value))
    monkeypatch.setenv("MARKWEAVE_REVERSION_WORKER_MAX_LEASE_RECOVERIES", "7")

    assert Settings.load().reversion_worker_max_lease_recoveries == 7


def _runtime(
    mocker: MockerFixture,
    *,
    metrics: OperationalMetrics | None,
    max_lease_recoveries: int = 2,
) -> ReversionWorkerRuntime:
    repository = mocker.Mock()
    repository.claim_recovery.return_value = ()
    return ReversionWorkerRuntime(
        repository,
        mocker.Mock(),
        mocker.Mock(),
        mocker.Mock(),
        AuthenticatedPrincipal(UUID("10000000-0000-4000-8000-000000000001")),
        BROKER_POLICY,
        CONTENT_LIMITS,
        replace(POLICY, max_lease_recoveries=max_lease_recoveries),
        "reverse-worker",
        mocker.Mock(return_value=NOW),
        mocker.Mock(return_value=1.0),
        mocker.Mock(return_value=False),
        lambda: False,
        uuid4,
        metrics=metrics,
    )


def test_recovery_step_passes_the_limit_and_reports_exhausted_jobs(
    mocker: MockerFixture,
) -> None:
    log_event = mocker.patch("markweave.observability.log_event")
    metrics = OperationalMetrics()
    runtime = _runtime(mocker, metrics=metrics, max_lease_recoveries=2)
    exhausted = uuid4()
    repository = cast(Any, runtime.repository)
    repository.recover_expired_leases.return_value = ReversionLeaseRecoveryResult(
        1, 0, 0, (exhausted,)
    )

    result = ReversionWorker(runtime).recover_step()

    assert result == ReversionRecoveryResult(progressed=2, requeued=1)
    repository.recover_expired_leases.assert_called_once_with(
        NOW,
        NOW + timedelta(seconds=POLICY.result_retention_seconds),
        NOW - timedelta(seconds=POLICY.incomplete_submission_seconds),
        POLICY.recovery_batch_size,
        max_lease_recoveries=2,
    )
    log_event.assert_called_once_with(
        "reversion_job_processing_failed",
        job_id=str(exhausted),
        operation="reversion_recovery",
        error_code=EXHAUSTED,
    )
    rendered = metrics.render(QueueSnapshot(0, 0, 0))
    assert (
        f'md_converter_reversion_job_failures_total{{code="{EXHAUSTED}"}} 1' in rendered
    )


def test_recovery_step_logs_exhausted_jobs_without_metrics(
    mocker: MockerFixture,
) -> None:
    log_event = mocker.patch("markweave.observability.log_event")
    runtime = _runtime(mocker, metrics=None)
    first, second = uuid4(), uuid4()
    cast(
        Any, runtime.repository
    ).recover_expired_leases.return_value = ReversionLeaseRecoveryResult(
        0, 0, 0, (first, second)
    )

    result = ReversionWorker(runtime).recover_step()

    assert result == ReversionRecoveryResult(progressed=2, requeued=0)
    assert [call.kwargs["job_id"] for call in log_event.call_args_list] == [
        str(first),
        str(second),
    ]


def test_reverse_failure_log_names_a_job_only_for_recovery(
    mocker: MockerFixture,
) -> None:
    log_event = mocker.patch("markweave.observability.log_event")
    job_id = uuid4()

    log_reversion_failure("malformed")
    log_reversion_failure(EXHAUSTED, recovered_job_id=job_id)

    assert log_event.call_args_list == [
        mocker.call("reversion_job_processing_failed", error_code="malformed"),
        mocker.call(
            "reversion_job_processing_failed",
            job_id=str(job_id),
            operation="reversion_recovery",
            error_code=EXHAUSTED,
        ),
    ]
