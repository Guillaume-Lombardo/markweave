"""Reusable durable queue contract for both supported SQL profiles."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event, insert, select, update
from sqlalchemy.exc import OperationalError

from markweave.jobs.errors import (
    JobLeaseLostError,
    JobNotFoundError,
    JobProcessingCancelled,
    JobRepositoryError,
)
from markweave.jobs.models import (
    ConversionJob,
    JobFailure,
    JobOutput,
    JobOutputFamily,
    JobProcessResult,
    JobRequest,
    JobState,
    JobStep,
    JobSubmission,
    LeaseHeartbeat,
    LeaseRecoveryResult,
    SourceKind,
    result_object_id,
)
from markweave.jobs.ports import CancellationProbe
from markweave.jobs.service import JobService, JobServicePolicy
from markweave.jobs.worker import ConversionWorker, WorkerPolicy, WorkerRuntime
from markweave.observability import (
    JsonLogFormatter,
    OperationalMetrics,
    QueueSnapshot,
    configure_application_logging,
)
from markweave.persistence.jobs import SqlJobRepository
from markweave.persistence.schema import (
    ConversionJobRow,
    WebhookDeliveryRow,
    WebhookEndpointRow,
)
from markweave.storage import ObjectKey, ObjectScope, ObjectStore

NOW = datetime(2026, 8, 24, 12, tzinfo=UTC)
LEASE_END = NOW + timedelta(seconds=30)
RETENTION_END = NOW + timedelta(hours=1)
TEMPLATE_ID = UUID("00000000-0000-4000-8000-000000000015")
TEMPLATE_VERSION_ID = UUID("00000000-0000-4000-8000-000000000115")


def expire_processing_lease(engine: Engine, job_id: UUID) -> None:
    """Make a running lease overdue without waiting or shifting a worker clock."""

    with engine.begin() as connection:
        connection.execute(
            update(ConversionJobRow)
            .where(ConversionJobRow.id == str(job_id))
            .values(lease_expires_at=NOW)
        )


def submission(
    owner_id: UUID,
    *,
    created_at: datetime = NOW,
    idempotency_digest: str | None = None,
    output: JobOutput = JobOutput.BOTH,
) -> JobSubmission:
    return JobSubmission(
        id=uuid4(),
        owner_id=owner_id,
        source_object_id=uuid4(),
        template_id=None if output.is_presentation else TEMPLATE_ID,
        template_version_id=None if output.is_presentation else TEMPLATE_VERSION_ID,
        output=output,
        component_versions=(("md-converter", "0.1.0"),),
        request_digest="1" * 64,
        idempotency_digest=idempotency_digest,
        created_at=created_at,
    )


def exercise_job_repository_contract(  # noqa: PLR0915
    repository: SqlJobRepository, owner_id: UUID, other_owner_id: UUID
) -> None:
    first_submission = submission(owner_id, idempotency_digest="2" * 64)
    first, replayed = repository.create(first_submission)
    assert not replayed
    assert first.state is JobState.QUEUED
    assert first.step is JobStep.QUEUED
    assert not first.source_ready
    assert first.source_filename == "source.md"
    assert first.source_kind is SourceKind.MARKDOWN
    assert first.source_sha256 == "0" * 64
    assert first.source_size == 1
    first = repository.activate_source(first.id, NOW)
    assert first.source_ready

    replay, replayed = repository.create(
        submission(owner_id, idempotency_digest="2" * 64)
    )
    assert replayed
    assert replay.id == first.id
    other_job, other_replayed = repository.create(
        submission(other_owner_id, idempotency_digest="2" * 64)
    )
    assert not other_replayed
    repository.activate_source(other_job.id, NOW)

    second, _ = repository.create(
        submission(owner_id, created_at=NOW + timedelta(seconds=1))
    )
    second = repository.activate_source(second.id, NOW + timedelta(seconds=1))
    page = repository.list_owner(owner_id, offset=0, limit=1)
    assert page.total == 2
    assert [item.id for item in page.items] == [second.id]
    assert repository.get(uuid4()) is None

    assert (
        repository.request_cancel(first.id, other_owner_id, NOW, RETENTION_END) is None
    )
    cancelled = repository.request_cancel(first.id, owner_id, NOW, RETENTION_END)
    assert cancelled is not None
    assert cancelled.state is JobState.CANCELLED
    assert cancelled.expires_at == RETENTION_END

    claimed = repository.claim("worker-a", NOW, LEASE_END)
    assert claimed is not None
    assert claimed.id != first.id
    assert claimed.state is JobState.RUNNING
    assert claimed.attempt == 1
    assert claimed.lease_token is not None
    other_claim = repository.claim("worker-b", NOW, LEASE_END)
    assert other_claim is not None

    heartbeat_at = NOW + timedelta(seconds=5)
    assert repository.heartbeat(
        LeaseHeartbeat(
            claimed.id,
            "worker-a",
            claimed.lease_token,
            heartbeat_at,
            heartbeat_at + timedelta(seconds=30),
            JobStep.RENDERING,
            40,
        )
    )
    newest_heartbeat = NOW + timedelta(seconds=10)
    assert repository.heartbeat(
        LeaseHeartbeat(
            claimed.id,
            "worker-a",
            claimed.lease_token,
            newest_heartbeat,
            newest_heartbeat + timedelta(seconds=30),
            JobStep.PDF,
            60,
        )
    )
    skewed = newest_heartbeat + timedelta(days=365 * 100)
    assert repository.heartbeat(
        LeaseHeartbeat(
            claimed.id,
            "worker-a",
            claimed.lease_token,
            skewed,
            skewed + timedelta(seconds=30),
            JobStep.PDF,
            50,
        )
    )
    heartbeat_snapshot = repository.get(claimed.id)
    assert heartbeat_snapshot is not None
    assert heartbeat_snapshot.heartbeat_at is not None
    assert heartbeat_snapshot.lease_expires_at is not None
    assert heartbeat_snapshot.lease_expires_at == (
        heartbeat_snapshot.heartbeat_at + timedelta(seconds=30)
    )
    assert heartbeat_snapshot.lease_expires_at < skewed
    assert heartbeat_snapshot.progress == 60
    assert not repository.heartbeat(
        LeaseHeartbeat(
            claimed.id,
            "wrong-worker",
            claimed.lease_token,
            heartbeat_at,
            heartbeat_at + timedelta(seconds=30),
            JobStep.PDF,
            60,
        )
    )
    assert not repository.cancellation_requested(
        claimed.id, "worker-a", claimed.lease_token
    )
    heartbeat_at = newest_heartbeat
    cancelling = repository.request_cancel(
        claimed.id, claimed.owner_id, heartbeat_at, RETENTION_END
    )
    assert cancelling is not None and cancelling.cancel_requested
    assert repository.cancellation_requested(
        claimed.id, "worker-a", claimed.lease_token
    )
    finished = repository.finish_cancelled(
        claimed.id, "worker-a", claimed.lease_token, heartbeat_at, RETENTION_END
    )
    assert finished.state is JobState.CANCELLED

    successful_submission = submission(owner_id, created_at=NOW + timedelta(seconds=2))
    successful, _ = repository.create(successful_submission)
    repository.activate_source(successful.id, NOW)
    successful_claim = repository.claim("worker-success", NOW, LEASE_END)
    assert successful_claim is not None and successful_claim.id == successful.id
    assert successful_claim.lease_token is not None
    result_id = uuid4()
    manifest_id = uuid4()
    succeeded = repository.succeed(
        successful.id,
        "worker-success",
        successful_claim.lease_token,
        result_id,
        NOW,
        RETENTION_END,
        result_manifest_object_id=manifest_id,
    )
    assert succeeded.state is JobState.SUCCEEDED
    assert succeeded.result_object_id == result_id
    assert succeeded.result_manifest_object_id == manifest_id
    with pytest.raises(JobLeaseLostError):
        repository.succeed(
            successful.id,
            "worker-success",
            successful_claim.lease_token,
            uuid4(),
            NOW,
            RETENTION_END,
        )

    failed_submission = submission(owner_id, created_at=NOW + timedelta(seconds=3))
    failed, _ = repository.create(failed_submission)
    repository.activate_source(failed.id, NOW)
    failed_claim = repository.claim("worker-failure", NOW, LEASE_END)
    assert failed_claim is not None and failed_claim.id == failed.id
    assert failed_claim.lease_token is not None
    failure = repository.fail(
        JobFailure(
            failed.id,
            "worker-failure",
            failed_claim.lease_token,
            "safe_failure",
            "Conversion failed safely. " + "Long diagnostic. " * 120,
            NOW,
            RETENTION_END,
            detail="raw_html",
        )
    )
    assert failure.state is JobState.FAILED
    assert failure.error_code == "safe_failure"
    assert failure.error_detail == "raw_html"
    persisted_failure = repository.get(failed.id)
    assert persisted_failure is not None
    assert persisted_failure.error_detail == "raw_html"
    assert failure.error_message is not None
    assert failure.error_message.startswith("Conversion failed safely.")
    assert len(failure.error_message) == 1024

    recover_submission = submission(owner_id, created_at=NOW + timedelta(seconds=4))
    recoverable, _ = repository.create(recover_submission)
    repository.activate_source(recoverable.id, NOW)
    recover_claim = repository.claim("worker-recover", NOW, NOW + timedelta(seconds=1))
    assert recover_claim is not None and recover_claim.id == recoverable.id
    expire_processing_lease(repository._engine, recoverable.id)
    recovery_time = NOW + timedelta(seconds=2)
    assert repository.recover_expired_leases(
        recovery_time, RETENTION_END, NOW - timedelta(days=1)
    ) == LeaseRecoveryResult(1, requeued=1)
    recovered = repository.get(recoverable.id)
    assert recovered is not None and recovered.state is JobState.QUEUED
    assert recovered.attempt == 1

    fenced_claim = repository.claim(
        "worker-recover", recovery_time, recovery_time + timedelta(seconds=30)
    )
    assert fenced_claim is not None and fenced_claim.id == recoverable.id
    assert recover_claim.lease_token is not None
    assert fenced_claim.lease_token is not None
    assert fenced_claim.lease_token != recover_claim.lease_token
    assert not repository.heartbeat(
        LeaseHeartbeat(
            recover_claim.id,
            "worker-recover",
            recover_claim.lease_token,
            recovery_time,
            recovery_time + timedelta(seconds=30),
            JobStep.DOCX,
            50,
        )
    )
    with pytest.raises(JobLeaseLostError):
        repository.succeed(
            recover_claim.id,
            "worker-recover",
            recover_claim.lease_token,
            uuid4(),
            recovery_time,
            RETENTION_END,
        )
    repository.fail(
        JobFailure(
            fenced_claim.id,
            "worker-recover",
            fenced_claim.lease_token,
            "safe_failure",
            "Conversion failed safely.",
            recovery_time,
            RETENTION_END,
        )
    )

    cancel_race, _ = repository.create(
        submission(owner_id, created_at=NOW + timedelta(seconds=5))
    )
    repository.activate_source(cancel_race.id, NOW)
    cancel_claim = repository.claim("cancel-race", NOW, LEASE_END)
    assert cancel_claim is not None and cancel_claim.lease_token is not None
    repository.request_cancel(cancel_claim.id, owner_id, NOW, RETENTION_END)
    cancelled_winner = repository.succeed(
        cancel_claim.id,
        "cancel-race",
        cancel_claim.lease_token,
        uuid4(),
        NOW,
        RETENTION_END,
    )
    assert cancelled_winner.state is JobState.CANCELLED

    abandoned, _ = repository.create(
        submission(owner_id, created_at=NOW - timedelta(days=1))
    )
    assert repository.recover_expired_leases(
        NOW, RETENTION_END, NOW - timedelta(hours=1)
    ) == LeaseRecoveryResult(1, requeued=0)
    abandoned = repository.get(abandoned.id)
    assert abandoned is not None and abandoned.state is JobState.FAILED
    assert abandoned.error_code == "source_upload_incomplete"
    assert abandoned.error_detail is None

    expired_objects = repository.expire_terminal(
        "cleanup-a",
        RETENTION_END + timedelta(seconds=1),
        RETENTION_END + timedelta(seconds=31),
        2,
    )
    assert len(expired_objects) == 2
    for expired in expired_objects:
        assert repository.complete_cleanup(expired.job_id, expired.cleanup_token)
        assert not repository.complete_cleanup(expired.job_id, expired.cleanup_token)
    assert repository.expire_terminal(
        "cleanup-a",
        RETENTION_END + timedelta(seconds=1),
        RETENTION_END + timedelta(seconds=31),
        20,
    )
    expired_failure = repository.get(failed.id)
    assert expired_failure is not None
    assert expired_failure.state is JobState.EXPIRED
    assert expired_failure.error_detail is None

    prior_document_total = repository.list_owner(
        owner_id,
        offset=0,
        limit=1,
        output_family=JobOutputFamily.DOCUMENT,
        expired=False,
    ).total
    prior_presentation_total = repository.list_owner(
        owner_id,
        offset=0,
        limit=1,
        output_family=JobOutputFamily.PRESENTATION,
        expired=False,
    ).total
    prior_expired_presentation_total = repository.list_owner(
        owner_id,
        offset=0,
        limit=1,
        output_family=JobOutputFamily.PRESENTATION,
        expired=True,
    ).total

    document_old, _ = repository.create(
        submission(
            owner_id,
            created_at=NOW + timedelta(minutes=10),
            output=JobOutput.DOCX,
        )
    )
    repository.activate_source(document_old.id, NOW)
    presentation_expired, _ = repository.create(
        submission(
            owner_id,
            created_at=NOW + timedelta(minutes=11),
            output=JobOutput.PPTX,
        )
    )
    repository.activate_source(presentation_expired.id, NOW)
    document_new, _ = repository.create(
        submission(
            owner_id,
            created_at=NOW + timedelta(minutes=12),
            output=JobOutput.PDF,
        )
    )
    repository.activate_source(document_new.id, NOW)
    presentation_new, _ = repository.create(
        submission(
            owner_id,
            created_at=NOW + timedelta(minutes=13),
            output=JobOutput.PPTX_BUNDLE,
        )
    )
    repository.activate_source(presentation_new.id, NOW)
    foreign_presentation, _ = repository.create(
        submission(
            other_owner_id,
            created_at=NOW + timedelta(minutes=14),
            output=JobOutput.PPTX,
        )
    )
    repository.activate_source(foreign_presentation.id, NOW)
    cancelled_presentation = repository.request_cancel(
        presentation_expired.id, owner_id, NOW, NOW
    )
    assert cancelled_presentation is not None
    expired_batch = repository.expire_terminal(
        "history-cleanup",
        NOW + timedelta(seconds=1),
        NOW + timedelta(seconds=31),
        100,
    )
    assert presentation_expired.id in {candidate.job_id for candidate in expired_batch}

    document_page = repository.list_owner(
        owner_id,
        offset=1,
        limit=1,
        output_family=JobOutputFamily.DOCUMENT,
        expired=False,
    )
    assert document_page.total == prior_document_total + 2
    assert [item.id for item in document_page.items] == [document_old.id]
    presentation_page = repository.list_owner(
        owner_id,
        offset=0,
        limit=1,
        output_family=JobOutputFamily.PRESENTATION,
        expired=False,
    )
    assert presentation_page.total == prior_presentation_total + 1
    assert [item.id for item in presentation_page.items] == [presentation_new.id]
    expired_page = repository.list_owner(
        owner_id,
        offset=0,
        limit=10,
        output_family=JobOutputFamily.PRESENTATION,
        expired=True,
    )
    assert expired_page.total == prior_expired_presentation_total + 1
    assert expired_page.items[0].id == presentation_expired.id


class _RecoveryProcessor:
    def process(
        self,
        job: ConversionJob,
        *,
        cancelled: CancellationProbe,
        progress: Callable[[JobStep, int], None],
    ) -> JobProcessResult:
        return JobProcessResult(b"converted")


def exercise_graceful_release(
    engine: Engine, objects: ObjectStore, owner_id: UUID
) -> None:
    repository = SqlJobRepository(engine)
    service = JobService(repository, objects, JobServicePolicy(60))
    request = JobRequest(
        owner_id,
        b"# Graceful shutdown",
        None,
        None,
        JobOutput.DOCX,
        (("md-converter", "0.1.0"),),
        NOW,
    )
    job, _ = service.submit(request, None)
    shutdown = False

    class InterruptedProcessor(_RecoveryProcessor):
        def process(self, job, *, cancelled, progress):
            nonlocal shutdown
            progress(JobStep.DOCX, 50)
            shutdown = True
            assert cancelled()
            raise JobProcessingCancelled

    # Real SQL leases must ignore this far-future worker clock at every stage.
    ahead = NOW + timedelta(days=365 * 100)
    worker = ConversionWorker(
        worker_id="graceful",
        runtime=WorkerRuntime(
            repository, objects, InterruptedProcessor(), lambda: ahead
        ),
        policy=WorkerPolicy(30, 5, 60, 30, max_lease_recoveries=1),
    )
    assert worker.run_once(shutdown_requested=lambda: shutdown)
    released = repository.get(job.id)
    assert released is not None
    assert (released.state, released.step, released.progress, released.attempt) == (
        JobState.QUEUED,
        JobStep.QUEUED,
        0,
        1,
    )
    assert released.lease_token is None and released.lease_owner is None
    assert released.lease_expires_at is None and released.heartbeat_at is None
    assert released.expires_at is None
    assert worker.recover() == 0

    claimed = repository.claim("crashed", ahead, ahead + timedelta(seconds=30))
    assert claimed is not None and claimed.id == job.id and claimed.lease_token
    assert claimed.attempt == 2
    assert claimed.heartbeat_at is not None and claimed.lease_expires_at is not None
    assert claimed.lease_expires_at == claimed.heartbeat_at + timedelta(seconds=30)
    assert claimed.lease_expires_at < ahead
    assert worker.recover() == 0
    expire_processing_lease(engine, job.id)
    assert not repository.heartbeat(
        LeaseHeartbeat(
            job.id, "crashed", claimed.lease_token, NOW, LEASE_END, JobStep.DOCX, 50
        )
    )
    with pytest.raises(JobLeaseLostError):
        repository.release(job.id, "crashed", claimed.lease_token, NOW, RETENTION_END)
    assert repository.recover_expired_leases(
        NOW, RETENTION_END, NOW, max_lease_recoveries=1
    ) == LeaseRecoveryResult(1, requeued=1)

    resumed = ConversionWorker(
        worker_id="resumed",
        runtime=WorkerRuntime(repository, objects, _RecoveryProcessor(), lambda: ahead),
        policy=WorkerPolicy(30, 5, 60, 30, max_lease_recoveries=1),
    )
    assert resumed.run_once()
    finished, content = service.download(
        job.id, actor_id=owner_id, actor_is_admin=False
    )
    assert finished.state is JobState.SUCCEEDED and finished.attempt == 3
    assert content == b"converted"

    pending, _ = service.submit(request, None)
    claimed = repository.claim("graceful", NOW, LEASE_END)
    assert claimed is not None and claimed.id == pending.id and claimed.lease_token
    requested = repository.request_cancel(pending.id, owner_id, NOW, RETENTION_END)
    assert requested is not None and requested.cancel_requested
    release_count = select(ConversionJobRow.lease_releases).where(
        ConversionJobRow.id == str(pending.id)
    )
    with engine.connect() as database:
        before_release = database.execute(release_count).scalar_one()

    cancelled = repository.release(
        pending.id, "graceful", claimed.lease_token, NOW, RETENTION_END
    )
    assert cancelled.state is JobState.CANCELLED
    assert cancelled.lease_token is None and cancelled.lease_owner is None
    assert cancelled.lease_expires_at is None and cancelled.heartbeat_at is None
    assert repository.get(pending.id) == cancelled
    with engine.connect() as database:
        assert database.execute(release_count).scalar_one() == before_release


def _reject_terminal_publication(
    _connection: object, _cursor: object, statement: str, *_args: object
) -> None:
    if (
        statement.startswith("UPDATE conversion_jobs SET ")
        and "result_object_id=" in statement
    ):
        raise OperationalError(
            statement, None, RuntimeError("private database diagnostic")
        )


def exercise_lease_recovery_cap(  # noqa: PLR0915 - shared lifecycle assertions
    engine: Engine,
    objects: ObjectStore,
    owner_id: UUID,
) -> None:
    repository = SqlJobRepository(engine, webhook_events=True)
    service = JobService(repository, objects, JobServicePolicy(60))
    now = datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(
            insert(WebhookEndpointRow).values(
                id=str(uuid4()),
                owner_id=str(owner_id),
                url_ciphertext=b"unused",
                secret_ciphertext=b"unused",
                secret_generation=1,
                enabled=True,
                created_at=now,
                updated_at=now,
            )
        )
    metrics = OperationalMetrics()
    worker = ConversionWorker(
        worker_id="recovery-cap",
        runtime=WorkerRuntime(
            repository, objects, _RecoveryProcessor(), lambda: now, metrics=metrics
        ),
        policy=WorkerPolicy(10, 1, 60, 30, max_lease_recoveries=1),
    )
    request = JobRequest(
        owner_id,
        b"# Private source",
        None,
        None,
        JobOutput.DOCX,
        (("md-converter", "0.1.0"),),
        now,
    )
    persistent, _ = service.submit(request, "persistent")
    event.listen(engine, "before_cursor_execute", _reject_terminal_publication)
    try:
        with pytest.raises(JobRepositoryError) as first_error:
            worker.run_once()
        assert "private database diagnostic" not in str(first_error.value)
        expire_processing_lease(engine, persistent.id)
        now += timedelta(seconds=11)
        assert worker.recover() == 1
        with pytest.raises(JobRepositoryError):
            worker.run_once()
        last_attempt = repository.get(persistent.id)
        assert last_attempt is not None and last_attempt.lease_token is not None
        assert last_attempt.state is JobState.RUNNING and last_attempt.attempt == 2
        expire_processing_lease(engine, persistent.id)
        now += timedelta(seconds=11)
        barrier = Barrier(2)

        def recover_concurrently() -> int:
            barrier.wait(timeout=10)
            return worker.recover()

        logger = configure_application_logging()
        with io.StringIO() as stream:
            handler = logging.StreamHandler(stream)
            handler.setFormatter(JsonLogFormatter())
            logger.addHandler(handler)
            try:
                with ThreadPoolExecutor(max_workers=2) as executor:
                    attempts = [executor.submit(recover_concurrently) for _ in range(2)]
                    assert sorted(
                        attempt.result(timeout=15) for attempt in attempts
                    ) == [0, 1]
            finally:
                logger.removeHandler(handler)
                handler.close()
            recovery_log = stream.getvalue()
    finally:
        event.remove(engine, "before_cursor_execute", _reject_terminal_publication)

    failed = service.get_visible(persistent.id, actor_id=owner_id, actor_is_admin=False)
    assert failed.state is JobState.FAILED and failed.attempt == 2
    assert failed.error_code == "lease_recovery_exhausted"
    assert (
        failed.error_message
        == "Conversion could not resume after repeated interruptions."
    )
    assert failed.expires_at == now + timedelta(seconds=60)
    assert failed.lease_owner is None and failed.lease_token is None
    assert failed.lease_expires_at is None and failed.heartbeat_at is None
    assert failed.result_object_id is None
    assert not objects.exists(
        ObjectKey(ObjectScope.RESULT, owner_id, result_object_id(failed.id, 2))
    )
    assert worker.recover() == 0
    assert not worker.run_once()
    assert service.submit(request, "persistent") == (failed, True)
    with pytest.raises(JobNotFoundError):
        service.get_visible(failed.id, actor_id=uuid4(), actor_is_admin=False)
    assert not repository.heartbeat(
        LeaseHeartbeat(
            failed.id,
            "recovery-cap",
            last_attempt.lease_token,
            now,
            now + timedelta(seconds=10),
            JobStep.DOCX,
            50,
        )
    )
    with pytest.raises(JobLeaseLostError):
        repository.succeed(
            failed.id,
            "recovery-cap",
            last_attempt.lease_token,
            uuid4(),
            now,
            RETENTION_END,
        )
    rendered = metrics.render(QueueSnapshot(0, 0, 0))
    assert "md_converter_job_recoveries_total 1\n" in rendered
    assert (
        'md_converter_job_failures_total{code="lease_recovery_exhausted"} 1' in rendered
    )
    assert "private database diagnostic" not in recovery_log
    assert "Private source" not in recovery_log
    (failure_log,) = map(json.loads, recovery_log.splitlines())
    assert failure_log["event"] == "job_processing_failed"
    assert failure_log["error_code"] == "lease_recovery_exhausted"
    assert failure_log["job_id"] == str(failed.id)
    with engine.connect() as connection:
        payload = connection.execute(
            select(WebhookDeliveryRow.payload).where(
                WebhookDeliveryRow.job_id == str(failed.id)
            )
        ).scalar_one()
    assert json.loads(payload) == {
        "type": "conversion.failed",
        "job_id": str(failed.id),
        "kind": "conversion",
        "state": "failed",
        "error_code": "lease_recovery_exhausted",
        "occurred_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
    }

    transient, _ = service.submit(replace(request, now=now), "transient")
    event.listen(engine, "before_cursor_execute", _reject_terminal_publication)
    try:
        with pytest.raises(JobRepositoryError):
            worker.run_once()
    finally:
        event.remove(engine, "before_cursor_execute", _reject_terminal_publication)
    expire_processing_lease(engine, transient.id)
    now += timedelta(seconds=11)
    assert worker.recover() == 1
    assert worker.run_once()
    succeeded, content = service.download(
        transient.id, actor_id=owner_id, actor_is_admin=False
    )
    assert succeeded.state is JobState.SUCCEEDED and succeeded.attempt == 2
    assert content == b"converted"

    cancelled, _ = service.submit(replace(request, now=now), "cancelled")
    claimed = repository.claim("cancel-at-cap", now, now + timedelta(seconds=1))
    assert claimed is not None and claimed.id == cancelled.id
    repository.request_cancel(cancelled.id, owner_id, now, RETENTION_END)
    expire_processing_lease(engine, cancelled.id)
    now += timedelta(seconds=2)
    outcome = repository.recover_expired_leases(
        now, now + timedelta(seconds=60), now, max_lease_recoveries=0
    )
    assert outcome.progressed == 1
    assert outcome.requeued == 0
    assert not outcome.exhausted_job_ids
    cancelled = service.get_visible(
        cancelled.id, actor_id=owner_id, actor_is_admin=False
    )
    assert cancelled.state is JobState.CANCELLED and cancelled.error_code is None

    now += timedelta(seconds=61)
    assert worker.cleanup(limit=3) == 3
