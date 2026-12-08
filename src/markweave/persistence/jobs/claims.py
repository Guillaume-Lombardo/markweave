"""Fenced conversion job claim, lease, heartbeat, and recovery persistence."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import and_, case, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session as DatabaseSession

from markweave.jobs.errors import (
    LEASE_RECOVERY_EXHAUSTED,
    LEASE_RECOVERY_EXHAUSTED_MESSAGE,
    JobRepositoryError,
)
from markweave.jobs.models import (
    COMPOSER_GENERATION_JOB_KEY_PREFIX,
    DEFAULT_MAX_LEASE_RECOVERIES,
    ConversionJob,
    JobState,
    JobStep,
    LeaseHeartbeat,
    LeaseRecoveryResult,
    SourceKind,
)
from markweave.persistence.jobs.common import _job, _SqlJobStore
from markweave.persistence.schema import (
    ComposerGenerationRow,
    ConversionJobRow,
)
from markweave.persistence.sql import serialize_sqlite_write

_INCOMPLETE_CODE = "source_upload_incomplete"


def _is_composer_archive(database: DatabaseSession, row: ConversionJobRow) -> bool:
    if (
        row.source_kind != SourceKind.ARCHIVE.value
        or row.source_filename != "source.zip"
        or row.idempotency_digest is None
        or row.document_options is not None
    ):
        return False
    # The generation reservation exists before the job becomes claimable.
    # Check its generated key even before the association has been attached.
    reservations = database.scalars(
        select(ComposerGenerationRow.id)
        .where(
            ComposerGenerationRow.owner_id == row.owner_id,
            ComposerGenerationRow.input_sha256 == row.source_sha256,
            ComposerGenerationRow.output == row.output,
            (ComposerGenerationRow.job_id == row.id)
            | ComposerGenerationRow.job_id.is_(None),
        )
        .execution_options(yield_per=100)
    )
    try:
        return any(
            hashlib.sha256(
                f"{COMPOSER_GENERATION_JOB_KEY_PREFIX}{generation_id}".encode()
            ).hexdigest()
            == row.idempotency_digest
            for generation_id in reservations
        )
    finally:
        reservations.close()


class _JobClaimRepository(_SqlJobStore):
    """Worker claims, renewable leases, cancellation probes, and recovery."""

    def claim(
        self, worker_id: str, now: datetime, lease_expires_at: datetime
    ) -> ConversionJob | None:
        lease_duration = lease_expires_at - now
        try:
            with DatabaseSession(self._engine) as database, database.begin():
                serialize_sqlite_write(database, self._engine)
                statement = (
                    select(ConversionJobRow)
                    .where(
                        ConversionJobRow.state == JobState.QUEUED.value,
                        ConversionJobRow.source_ready.is_(True),
                    )
                    .order_by(ConversionJobRow.created_at, ConversionJobRow.id)
                    .limit(1)
                )
                if self._engine.dialect.name == "postgresql":
                    statement = statement.with_for_update(skip_locked=True)
                row = database.scalar(statement)
                if row is None:
                    return None
                lease_now = self._lease_now(database)
                lease_token = uuid4()
                claim_update = (
                    update(ConversionJobRow)
                    .where(
                        ConversionJobRow.id == row.id,
                        ConversionJobRow.state == JobState.QUEUED.value,
                        ConversionJobRow.source_ready.is_(True),
                    )
                    .values(
                        state=JobState.RUNNING.value,
                        step=JobStep.VALIDATING.value,
                        updated_at=lease_now,
                        attempt=ConversionJobRow.attempt + 1,
                        lease_owner=worker_id,
                        lease_token=str(lease_token),
                        lease_expires_at=lease_now + lease_duration,
                        heartbeat_at=lease_now,
                        cancel_requested=False,
                    )
                )
                if self._engine.dialect.name == "sqlite":
                    claimed = (
                        getattr(database.execute(claim_update), "rowcount", 0) == 1
                    )
                else:
                    claimed = (
                        database.scalar(claim_update.returning(ConversionJobRow.id))
                        is not None
                    )
                if not claimed:
                    return None
                database.flush()
                database.refresh(row)
                return replace(
                    _job(row), composer_archive=_is_composer_archive(database, row)
                )
        except SQLAlchemyError:
            raise JobRepositoryError from None

    def heartbeat(self, heartbeat: LeaseHeartbeat) -> bool:
        try:
            with DatabaseSession(self._engine) as database, database.begin():
                serialize_sqlite_write(database, self._engine)
                owned = self._owned_lease(
                    heartbeat.job_id, heartbeat.worker_id, heartbeat.lease_token
                )
                self._lock_owned_lease(database, owned)
                lease_now = self._lease_now(database)
                statement = (
                    update(ConversionJobRow)
                    .where(
                        *owned,
                        ConversionJobRow.lease_expires_at >= lease_now,
                        or_(
                            ConversionJobRow.heartbeat_at.is_(None),
                            ConversionJobRow.heartbeat_at <= lease_now,
                        ),
                    )
                    .values(
                        heartbeat_at=lease_now,
                        lease_expires_at=lease_now
                        + (heartbeat.lease_expires_at - heartbeat.now),
                        updated_at=lease_now,
                        step=heartbeat.step.value,
                        progress=case(
                            (
                                ConversionJobRow.progress > heartbeat.progress,
                                ConversionJobRow.progress,
                            ),
                            else_=heartbeat.progress,
                        ),
                    )
                )
                if self._engine.dialect.name == "sqlite":
                    return getattr(database.execute(statement), "rowcount", 0) == 1
                return (
                    database.scalar(statement.returning(ConversionJobRow.id))
                    is not None
                )
        except SQLAlchemyError:
            raise JobRepositoryError from None

    def cancellation_requested(
        self, job_id: UUID, worker_id: str, lease_token: UUID
    ) -> bool:
        try:
            with DatabaseSession(self._engine) as database:
                value = database.scalar(
                    select(ConversionJobRow.cancel_requested).where(
                        *self._owned_lease(job_id, worker_id, lease_token)
                    )
                )
                return bool(value)
        except SQLAlchemyError:
            raise JobRepositoryError from None

    def recover_expired_leases(
        self,
        now: datetime,
        expires_at: datetime,
        incomplete_before: datetime,
        *,
        max_lease_recoveries: int = DEFAULT_MAX_LEASE_RECOVERIES,
    ) -> LeaseRecoveryResult:
        cancelled = ConversionJobRow.cancel_requested.is_(True)
        # Attempt numbers remain unique even after an orderly hand-back.
        exhausted = and_(
            ConversionJobRow.cancel_requested.is_(False),
            ConversionJobRow.attempt - ConversionJobRow.lease_releases
            > max_lease_recoveries,
        )
        terminal = or_(cancelled, exhausted)
        recovered_state = case(
            (cancelled, JobState.CANCELLED.value),
            (exhausted, JobState.FAILED.value),
            else_=JobState.QUEUED.value,
        )
        exhausted_code = case((exhausted, LEASE_RECOVERY_EXHAUSTED))
        try:
            with DatabaseSession(self._engine) as database, database.begin():
                serialize_sqlite_write(database, self._engine)
                expired_lease = (
                    ConversionJobRow.state == JobState.RUNNING.value,
                    ConversionJobRow.lease_expires_at < self._lease_now(database),
                )
                recover_statement = (
                    update(ConversionJobRow)
                    .where(*expired_lease)
                    .values(
                        state=recovered_state,
                        step=case(
                            (terminal, ConversionJobRow.step),
                            else_=JobStep.QUEUED.value,
                        ),
                        progress=case(
                            (terminal, ConversionJobRow.progress),
                            else_=0,
                        ),
                        updated_at=now,
                        expires_at=case(
                            (terminal, expires_at),
                            else_=ConversionJobRow.expires_at,
                        ),
                        error_code=case(
                            (exhausted, LEASE_RECOVERY_EXHAUSTED),
                            else_=ConversionJobRow.error_code,
                        ),
                        error_message=case(
                            (exhausted, LEASE_RECOVERY_EXHAUSTED_MESSAGE),
                            else_=ConversionJobRow.error_message,
                        ),
                        **self._cleared_lease(),
                    )
                )
                incomplete_statement = (
                    update(ConversionJobRow)
                    .where(
                        ConversionJobRow.state == JobState.QUEUED.value,
                        ConversionJobRow.source_ready.is_(False),
                        ConversionJobRow.created_at <= incomplete_before,
                    )
                    .values(
                        state=JobState.FAILED.value,
                        error_code=_INCOMPLETE_CODE,
                        error_message="Source upload did not complete.",
                        updated_at=now,
                        expires_at=expires_at,
                    )
                )
                transitions: list[tuple[str, str, str, str | None]]
                if self._engine.dialect.name == "sqlite":
                    # SQLite serializes writers, so the selected rows are exactly
                    # the rows the following updates change.
                    transitions = [
                        (job_id, owner_id, state, code)
                        for job_id, owner_id, state, code in database.execute(
                            select(
                                ConversionJobRow.id,
                                ConversionJobRow.owner_id,
                                recovered_state,
                                exhausted_code,
                            ).where(*expired_lease, terminal)
                        )
                    ]
                    incomplete_rows = database.execute(
                        select(ConversionJobRow.id, ConversionJobRow.owner_id).where(
                            ConversionJobRow.state == JobState.QUEUED.value,
                            ConversionJobRow.source_ready.is_(False),
                            ConversionJobRow.created_at <= incomplete_before,
                        )
                    ).all()
                    recovered_count = int(
                        getattr(database.execute(recover_statement), "rowcount", 0)
                    )
                    incomplete_count = int(
                        getattr(database.execute(incomplete_statement), "rowcount", 0)
                    )
                else:
                    recovered = database.execute(
                        recover_statement.returning(
                            ConversionJobRow.id,
                            ConversionJobRow.owner_id,
                            ConversionJobRow.state,
                            ConversionJobRow.error_code,
                        )
                    ).all()
                    incomplete_rows = database.execute(
                        incomplete_statement.returning(
                            ConversionJobRow.id, ConversionJobRow.owner_id
                        )
                    ).all()
                    transitions = [
                        (job_id, owner_id, state, code)
                        for job_id, owner_id, state, code in recovered
                        if state != JobState.QUEUED.value
                    ]
                    recovered_count = len(recovered)
                    incomplete_count = len(incomplete_rows)
                requeued_count = recovered_count - len(transitions)
                exhausted_job_ids = tuple(
                    UUID(job_id)
                    for job_id, _, state, code in transitions
                    if state == JobState.FAILED.value
                    and code == LEASE_RECOVERY_EXHAUSTED
                )
                transitions.extend(
                    (job_id, owner_id, JobState.FAILED.value, _INCOMPLETE_CODE)
                    for job_id, owner_id in incomplete_rows
                )
                self._enqueue_webhook_events(database, transitions, now)
                return LeaseRecoveryResult(
                    progressed=recovered_count + incomplete_count,
                    requeued=requeued_count,
                    exhausted_job_ids=exhausted_job_ids,
                )
        except SQLAlchemyError:
            raise JobRepositoryError from None
