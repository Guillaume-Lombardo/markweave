"""Shared durable reverse queue contract for both SQL profiles."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event
from sqlalchemy.exc import OperationalError

from markweave.broker.models import (
    AuthenticatedPrincipal,
    EvidenceDigest,
    TerminationProof,
)
from markweave.broker.reconciliation_protocol import ReconciliationResponse
from markweave.jobs.models import MAX_JOB_ERROR_MESSAGE_CHARACTERS
from markweave.persistence.reversion_jobs import SqlReversionJobRepository
from markweave.reversion_jobs.errors import (
    ReversionJobConflictError,
    ReversionJobLeaseLostError,
    ReversionJobRepositoryError,
    ReversionProofRequiredError,
)
from markweave.reversion_jobs.models import (
    ReversionFailure,
    ReversionJobState,
    ReversionJobStep,
    ReversionLeaseHeartbeat,
    ReversionLeaseRecoveryResult,
    ReversionSubmission,
    ReversionTraceMetadata,
    reversion_result_object_id,
)
from markweave.reversions.formats import FormatAdmission, FormatFamily, admit_format
from markweave.reversions.models import ReverseOutputMode
from markweave.reversions.options import ReverseExtraction, ReversionOptions

NOW = datetime(2026, 9, 6, tzinfo=UTC)
LEASE_END = NOW + timedelta(seconds=30)
RETENTION_END = NOW + timedelta(hours=1)
PRINCIPAL = AuthenticatedPrincipal(UUID("10000000-0000-4000-8000-000000000071"))
POLICY_SPECIFICATION = EvidenceDigest("sha256:" + "a" * 64)


def submission(  # noqa: PLR0913 - explicit durable submission fixture
    owner_id: UUID,
    *,
    created_at: datetime = NOW,
    idempotency_digest: str | None = None,
    request_digest: str = "2" * 64,
    options: ReversionOptions | None = None,
    admission: FormatAdmission | None = None,
) -> ReversionSubmission:
    return ReversionSubmission(
        id=uuid4(),
        owner_id=owner_id,
        source_object_id=uuid4(),
        source_stem="quarterly-report",
        admission=admission or admit_format(".docx", "docx"),
        source_sha256="1" * 64,
        source_size=128,
        component_versions=(
            ("firecrawl-anydoc", "0.2.5"),
            ("markweave", "0.6.1"),
        ),
        request_digest=request_digest,
        idempotency_digest=idempotency_digest,
        correlation_id=str(uuid4()),
        created_at=created_at,
        options=options or ReversionOptions(),
    )


def proof(
    attempt_id: UUID,
    unit_id: UUID,
    principal: AuthenticatedPrincipal = PRINCIPAL,
) -> TerminationProof:
    return TerminationProof(
        uuid4(),
        attempt_id,
        unit_id,
        principal,
        "reverse-policy-v1",
        EvidenceDigest("sha256:" + "b" * 64),
        EvidenceDigest("sha256:" + "c" * 64),
        EvidenceDigest("sha256:" + "d" * 64),
    )


def trace() -> ReversionTraceMetadata:
    return ReversionTraceMetadata(
        1,
        "firecrawl-anydoc",
        "0.2.5",
        FormatFamily.WORD,
        "docx",
        ReverseOutputMode.MARKDOWN,
        0,
        0,
        0,
    )


def complete_empty_reconciliation(
    repository: SqlReversionJobRepository,
    principal: AuthenticatedPrincipal = PRINCIPAL,
) -> None:
    """Establish explicit fail-closed readiness for repository contract tests."""

    token = uuid4()
    cursor = repository.begin_reconciliation(
        principal, "contract-reconciler", token, NOW, LEASE_END
    )
    for _ in range(2):
        repository.record_reconciliation_page(
            principal,
            token,
            ReconciliationResponse(
                uuid4(), principal.principal_id, cursor, cursor, None, True
            ),
            NOW,
        )
    repository.complete_reconciliation(principal, token, NOW)


def exercise_reversion_job_repository_contract(  # noqa: PLR0915
    repository: SqlReversionJobRepository, owner_id: UUID, other_owner_id: UUID
) -> None:
    complete_empty_reconciliation(repository)
    first_submission = submission(owner_id, idempotency_digest="3" * 64)
    first, replayed = repository.create(first_submission)
    assert not replayed
    assert not first.source_ready
    replay, replayed = repository.create(
        submission(owner_id, idempotency_digest="3" * 64)
    )
    assert replayed and replay.id == first.id
    with pytest.raises(ReversionJobConflictError):
        repository.create(
            submission(
                owner_id,
                idempotency_digest="3" * 64,
                request_digest="4" * 64,
            )
        )
    assert repository.get_owner(first.id, other_owner_id) is None
    assert repository.get_owner(first.id, owner_id) == first
    first = repository.activate_source(first.id, NOW)
    assert first.source_ready

    claimed = repository.claim("reverse-worker", PRINCIPAL, NOW, LEASE_END)
    assert claimed is not None and claimed.id == first.id
    assert claimed.current_attempt_id is not None and claimed.lease_token is not None
    attempts = repository.list_attempts(first.id)
    assert len(attempts) == 1
    attempt = attempts[0]
    assert attempt.attempt_id == claimed.current_attempt_id
    first_sequence = attempt.create_sequence
    assert first_sequence > 0
    assert repository.heartbeat(
        ReversionLeaseHeartbeat(
            first.id,
            attempt.attempt_id,
            "reverse-worker",
            claimed.lease_token,
            NOW + timedelta(seconds=1),
            LEASE_END + timedelta(seconds=1),
            ReversionJobStep.CONVERTING,
        )
    )
    with pytest.raises(ReversionProofRequiredError):
        repository.succeed(
            first.id,
            attempt.attempt_id,
            "reverse-worker",
            claimed.lease_token,
            reversion_result_object_id(first.id, 1),
            ReverseOutputMode.MARKDOWN,
            "5" * 64,
            64,
            trace(),
            NOW + timedelta(seconds=2),
            RETENTION_END,
        )

    intent = repository.reserve_create_intent(
        first.id,
        attempt.attempt_id,
        "reverse-worker",
        claimed.lease_token,
        "reverse-policy-v1",
        POLICY_SPECIFICATION,
        NOW + timedelta(seconds=2),
    )
    assert intent.create_sequence == first_sequence
    assert (
        repository.reserve_create_intent(
            first.id,
            attempt.attempt_id,
            "reverse-worker",
            claimed.lease_token,
            "reverse-policy-v1",
            POLICY_SPECIFICATION,
            NOW + timedelta(seconds=2),
        )
        == intent
    )
    with pytest.raises(ReversionJobConflictError):
        repository.reserve_create_intent(
            first.id,
            attempt.attempt_id,
            "reverse-worker",
            claimed.lease_token,
            "another-policy",
            POLICY_SPECIFICATION,
            NOW + timedelta(seconds=2),
        )

    expired = LEASE_END + timedelta(seconds=2)
    assert repository.recover_expired_leases(
        expired, RETENTION_END, NOW
    ) == ReversionLeaseRecoveryResult(0, 0, 0)
    blocked = repository.get_internal(first.id)
    assert blocked is not None and blocked.state is ReversionJobState.RUNNING
    recovery = repository.claim_recovery(
        "recovery-worker", expired, expired + timedelta(seconds=30), 10
    )
    assert len(recovery) == 1 and recovery[0].recovery_token is not None
    unit_id = uuid4()
    termination = proof(attempt.attempt_id, unit_id)
    with pytest.raises(ReversionJobLeaseLostError):
        repository.record_recovery_termination_proof(
            first.id, attempt.attempt_id, uuid4(), termination, expired
        )
    recovered_attempt = repository.record_recovery_termination_proof(
        first.id,
        attempt.attempt_id,
        recovery[0].recovery_token,
        termination,
        expired,
    )
    assert recovered_attempt.termination_proof == termination
    assert repository.recover_expired_leases(
        expired, RETENTION_END, NOW
    ) == ReversionLeaseRecoveryResult(1, 0, 0)
    recovered = repository.get_internal(first.id)
    assert recovered is not None and recovered.state is ReversionJobState.QUEUED

    second_claim = repository.claim(
        "reverse-worker-2", PRINCIPAL, expired, expired + timedelta(seconds=30)
    )
    assert second_claim is not None and second_claim.current_attempt_id is not None
    assert second_claim.lease_token is not None
    second_attempt = repository.get_attempt(second_claim.current_attempt_id)
    assert second_attempt is not None
    assert second_attempt.create_sequence == first_sequence + 1
    repository.reserve_create_intent(
        first.id,
        second_attempt.attempt_id,
        "reverse-worker-2",
        second_claim.lease_token,
        "reverse-policy-v1",
        POLICY_SPECIFICATION,
        expired + timedelta(seconds=1),
    )
    second_proof = proof(second_attempt.attempt_id, uuid4())
    recorded = repository.record_active_termination_proof(
        first.id,
        second_attempt.attempt_id,
        "reverse-worker-2",
        second_claim.lease_token,
        second_proof,
        expired + timedelta(seconds=2),
    )
    assert recorded.termination_proof == second_proof
    with pytest.raises(ReversionJobConflictError):
        repository.succeed(
            first.id,
            second_attempt.attempt_id,
            "reverse-worker-2",
            second_claim.lease_token,
            uuid4(),
            ReverseOutputMode.MARKDOWN,
            "5" * 64,
            64,
            trace(),
            expired + timedelta(seconds=3),
            RETENTION_END,
        )
    succeeded = repository.succeed(
        first.id,
        second_attempt.attempt_id,
        "reverse-worker-2",
        second_claim.lease_token,
        reversion_result_object_id(first.id, 2),
        ReverseOutputMode.MARKDOWN,
        "5" * 64,
        64,
        trace(),
        expired + timedelta(seconds=3),
        RETENTION_END,
    )
    assert succeeded.state is ReversionJobState.SUCCEEDED
    assert succeeded.result_sha256 == "5" * 64
    acknowledged = repository.acknowledge_termination_proof(
        second_attempt.attempt_id, second_proof.proof_id, expired + timedelta(seconds=4)
    )
    assert acknowledged.proof_acknowledged_at is not None
    assert (
        repository.acknowledge_termination_proof(
            second_attempt.attempt_id,
            second_proof.proof_id,
            expired + timedelta(seconds=5),
        ).proof_acknowledged_at
        == acknowledged.proof_acknowledged_at
    )
    retained = repository.list_attempts(first.id)
    assert [item.create_sequence for item in retained] == [
        first_sequence,
        first_sequence + 1,
    ]
    assert [item.termination_proof for item in retained] == [termination, second_proof]

    expired_objects = repository.expire_terminal(
        "cleanup-worker",
        RETENTION_END + timedelta(seconds=1),
        RETENTION_END + timedelta(seconds=31),
        10,
    )
    assert len(expired_objects) == 1
    assert expired_objects[0].result_object_ids == (
        reversion_result_object_id(first.id, 1),
        reversion_result_object_id(first.id, 2),
    )
    assert repository.complete_cleanup(first.id, expired_objects[0].cleanup_token)
    assert not repository.complete_cleanup(first.id, expired_objects[0].cleanup_token)

    page = repository.list_owner(owner_id, offset=0, limit=10)
    assert page.total == 1 and page.items[0].state is ReversionJobState.EXPIRED

    structured_submission = submission(
        owner_id,
        options=ReversionOptions(ReverseExtraction.MARP, False, True),
        admission=admit_format(".pptx", "pptx"),
        request_digest="6" * 64,
    )
    structured, replayed = repository.create(structured_submission)
    assert not replayed
    assert structured.options == structured_submission.options
    persisted = repository.get_internal(structured.id)
    assert persisted is not None and persisted.options == structured_submission.options

    repository.activate_source(structured.id, NOW)
    claimed = repository.claim("reverse-worker", PRINCIPAL, NOW, LEASE_END)
    assert claimed is not None and claimed.id == structured.id
    assert claimed.current_attempt_id is not None and claimed.lease_token is not None
    message_prefix = "✓" * MAX_JOB_ERROR_MESSAGE_CHARACTERS
    failed = repository.fail(
        ReversionFailure(
            claimed.id,
            claimed.current_attempt_id,
            "reverse-worker",
            claimed.lease_token,
            "safe_failure",
            message_prefix + " truncated suffix",
            NOW,
            RETENTION_END,
        )
    )
    assert failed.state is ReversionJobState.FAILED
    assert failed.error_code == "safe_failure"
    assert failed.error_message == message_prefix
    assert repository.get_owner(failed.id, owner_id) == failed
    assert repository.recover_expired_leases(
        expired, RETENTION_END, NOW
    ) == ReversionLeaseRecoveryResult(0, 0, 0)


CAP_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)
CAP_LEASE = timedelta(seconds=10)
CAP_RETENTION = timedelta(hours=1)
CAP_RUNNING_LIMIT = 1_000
CAP_MESSAGE = "Reverse conversion could not resume after repeated interruptions."


def reject_reverse_publication(
    _connection: object, _cursor: object, statement: str, *_args: object
) -> None:
    """Fail every reverse success publication, as a persistent schema fault would."""

    if (
        statement.startswith("UPDATE reversion_jobs SET ")
        and "result_object_id=" in statement
    ):
        raise OperationalError(
            statement, None, RuntimeError("private database diagnostic")
        )


class _CapLifecycle:
    """One private principal and clock, isolated from rows left by other tests."""

    def __init__(self, repository: SqlReversionJobRepository, owner_id: UUID) -> None:
        self.repository = repository
        self.owner_id = owner_id
        self.principal = AuthenticatedPrincipal(uuid4())
        self.now = CAP_EPOCH
        complete_empty_reconciliation(repository, self.principal)

    def queue(self) -> UUID:
        created, _ = self.repository.create(
            submission(self.owner_id, created_at=self.now)
        )
        return self.repository.activate_source(created.id, self.now).id

    def claim(self, job_id: UUID) -> tuple[UUID, UUID]:
        claimed = self.repository.claim(
            "cap-worker",
            self.principal,
            self.now,
            self.now + CAP_LEASE,
            CAP_RUNNING_LIMIT,
        )
        assert claimed is not None and claimed.id == job_id
        assert claimed.current_attempt_id is not None
        assert claimed.lease_token is not None
        return claimed.current_attempt_id, claimed.lease_token

    def expire(self) -> None:
        self.now += CAP_LEASE + timedelta(seconds=1)

    def recover(
        self, max_lease_recoveries: int, limit: int | None = None
    ) -> ReversionLeaseRecoveryResult:
        return self.repository.recover_expired_leases(
            self.now,
            self.now + CAP_RETENTION,
            CAP_EPOCH - timedelta(days=1),
            limit,
            max_lease_recoveries=max_lease_recoveries,
        )

    def proof(self, attempt_id: UUID) -> TerminationProof:
        return proof(attempt_id, uuid4(), self.principal)

    def reserve(self, job_id: UUID, attempt_id: UUID, lease_token: UUID) -> None:
        self.repository.reserve_create_intent(
            job_id,
            attempt_id,
            "cap-worker",
            lease_token,
            "reverse-policy-v1",
            POLICY_SPECIFICATION,
            self.now,
        )


def _assert_exhausted(
    lifecycle: _CapLifecycle, job_id: UUID, attempt: int, lease_token: UUID
) -> None:
    repository = lifecycle.repository
    failed = repository.get_internal(job_id)
    assert failed is not None and failed.state is ReversionJobState.FAILED
    assert failed.attempt == attempt
    assert failed.error_code == "lease_recovery_exhausted"
    assert failed.error_message == CAP_MESSAGE
    assert failed.expires_at == lifecycle.now + CAP_RETENTION
    assert failed.lease_owner is None and failed.lease_token is None
    assert failed.lease_expires_at is None and failed.heartbeat_at is None
    assert failed.current_attempt_id is None and failed.result_object_id is None
    assert repository.get_owner(job_id, lifecycle.owner_id) == failed
    assert repository.get_owner(job_id, uuid4()) is None
    attempts = repository.list_attempts(job_id)
    assert [item.attempt_number for item in attempts] == list(range(1, attempt + 1))
    assert all(item.recovery_token is None for item in attempts)
    assert not repository.heartbeat(
        ReversionLeaseHeartbeat(
            job_id,
            attempts[-1].attempt_id,
            "cap-worker",
            lease_token,
            lifecycle.now,
            lifecycle.now + CAP_LEASE,
            ReversionJobStep.CONVERTING,
        )
    )
    with pytest.raises(ReversionJobLeaseLostError):
        repository.fail(
            ReversionFailure(
                job_id,
                attempts[-1].attempt_id,
                "cap-worker",
                lease_token,
                "late_failure",
                "A late worker cannot overwrite the terminal failure.",
                lifecycle.now,
                lifecycle.now + CAP_RETENTION,
            )
        )


def exercise_reversion_lease_recovery_cap(  # noqa: PLR0915 - shared lifecycle assertions
    engine: Engine, owner_id: UUID
) -> None:
    """Cap expired-lease recovery while keeping every termination-proof gate."""

    lifecycle = _CapLifecycle(SqlReversionJobRepository(engine), owner_id)
    repository = lifecycle.repository

    # An attempt that never reserved a create intent needs no proof.
    unbound = lifecycle.queue()
    lifecycle.claim(unbound)
    lifecycle.expire()
    assert lifecycle.recover(1) == ReversionLeaseRecoveryResult(1, 0, 0)
    requeued = repository.get_internal(unbound)
    assert requeued is not None and requeued.state is ReversionJobState.QUEUED
    _, last_token = lifecycle.claim(unbound)
    lifecycle.expire()
    recovered = lifecycle.recover(1)
    assert recovered == ReversionLeaseRecoveryResult(0, 0, 0, (unbound,))
    assert recovered.progressed == 1 and recovered.exhausted == 1
    _assert_exhausted(lifecycle, unbound, 2, last_token)
    assert lifecycle.recover(1) == ReversionLeaseRecoveryResult(0, 0, 0)

    # A persistent repository error rejects every publication, so each proven
    # attempt loses its lease until the limit fails the job.
    persistent = lifecycle.queue()
    rejected_publications = 0

    def reject_counted(
        connection: object, cursor: object, statement: str, *arguments: object
    ) -> None:
        nonlocal rejected_publications
        try:
            reject_reverse_publication(connection, cursor, statement, *arguments)
        except OperationalError:
            rejected_publications += 1
            raise

    event.listen(engine, "before_cursor_execute", reject_counted)
    try:
        for attempt in (1, 2):
            attempt_id, last_token = lifecycle.claim(persistent)
            lifecycle.reserve(persistent, attempt_id, last_token)
            repository.record_active_termination_proof(
                persistent,
                attempt_id,
                "cap-worker",
                last_token,
                lifecycle.proof(attempt_id),
                lifecycle.now,
            )
            with pytest.raises(ReversionJobRepositoryError) as rejected:
                repository.succeed(
                    persistent,
                    attempt_id,
                    "cap-worker",
                    last_token,
                    reversion_result_object_id(persistent, attempt),
                    ReverseOutputMode.MARKDOWN,
                    "5" * 64,
                    64,
                    trace(),
                    lifecycle.now,
                    lifecycle.now + CAP_RETENTION,
                )
            assert "private database diagnostic" not in str(rejected.value)
            assert rejected_publications == attempt
            lifecycle.expire()
            assert lifecycle.recover(1) == (
                ReversionLeaseRecoveryResult(1, 0, 0)
                if attempt == 1
                else ReversionLeaseRecoveryResult(0, 0, 0, (persistent,))
            )
    finally:
        event.remove(engine, "before_cursor_execute", reject_counted)
    assert rejected_publications == 2
    _assert_exhausted(lifecycle, persistent, 2, last_token)
    assert lifecycle.recover(1) == ReversionLeaseRecoveryResult(0, 0, 0)

    # An attempt with a committed create intent stays blocked at the limit until
    # its termination proof is durable, and only then fails.
    unproven = lifecycle.queue()
    attempt_id, last_token = lifecycle.claim(unproven)
    lifecycle.reserve(unproven, attempt_id, last_token)
    lifecycle.expire()
    assert lifecycle.recover(0) == ReversionLeaseRecoveryResult(0, 0, 0)
    blocked = repository.get_internal(unproven)
    assert blocked is not None and blocked.state is ReversionJobState.RUNNING
    assert blocked.error_code is None and blocked.attempt == 1
    (recovery,) = repository.claim_recovery(
        "cap-recovery", lifecycle.now, lifecycle.now + CAP_LEASE, 10
    )
    assert recovery.attempt_id == attempt_id
    assert recovery.recovery_token is not None
    assert lifecycle.recover(0) == ReversionLeaseRecoveryResult(0, 0, 0)
    termination = lifecycle.proof(attempt_id)
    repository.record_recovery_termination_proof(
        unproven,
        attempt_id,
        recovery.recovery_token,
        termination,
        lifecycle.now,
    )
    assert lifecycle.recover(0) == ReversionLeaseRecoveryResult(0, 0, 0, (unproven,))
    _assert_exhausted(lifecycle, unproven, 1, last_token)
    assert lifecycle.recover(0) == ReversionLeaseRecoveryResult(0, 0, 0)
    retained = repository.get_attempt(attempt_id)
    assert retained is not None and retained.termination_proof == termination

    # A durable cancellation request still wins at the recovery limit.
    cancelled = lifecycle.queue()
    lifecycle.claim(cancelled)
    repository.request_cancel(
        cancelled, owner_id, lifecycle.now, lifecycle.now + CAP_RETENTION
    )
    lifecycle.expire()
    assert lifecycle.recover(0) == ReversionLeaseRecoveryResult(0, 1, 0)
    retained_job = repository.get_internal(cancelled)
    assert retained_job is not None
    assert retained_job.state is ReversionJobState.CANCELLED
    assert retained_job.error_code is None

    # A zero limit fails the first lost attempt, and an exhausted job consumes
    # its share of the recovery batch before abandoned uploads are failed.
    immediate = lifecycle.queue()
    _, immediate_token = lifecycle.claim(immediate)
    abandoned, _ = repository.create(
        submission(owner_id, created_at=CAP_EPOCH - timedelta(days=2))
    )
    lifecycle.expire()
    assert lifecycle.recover(0, limit=1) == ReversionLeaseRecoveryResult(
        0, 0, 0, (immediate,)
    )
    _assert_exhausted(lifecycle, immediate, 1, immediate_token)
    assert lifecycle.recover(0, limit=1) == ReversionLeaseRecoveryResult(0, 0, 1)
    incomplete = repository.get_internal(abandoned.id)
    assert incomplete is not None and incomplete.state is ReversionJobState.FAILED
    assert incomplete.error_code == "source_upload_incomplete"
