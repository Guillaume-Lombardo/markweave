"""Shared SQL job mapping and dialect primitives."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, Engine, func, select, type_coerce
from sqlalchemy.orm import Session as DatabaseSession
from sqlalchemy.sql.dml import Update
from sqlalchemy.sql.elements import ColumnElement

from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import ConversionErrorDetail
from markweave.jobs.errors import (
    JobRepositoryError,
)
from markweave.jobs.models import (
    ConversionJob,
    JobOutput,
    JobState,
    JobStep,
    SourceKind,
)
from markweave.jobs.policy import JobAdmissionPolicy
from markweave.persistence.schema import (
    ConversionJobRow,
)
from markweave.persistence.webhook_outbox import enqueue_conversion_events
from markweave.presentations.models import PresentationOptions


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _job(row: ConversionJobRow) -> ConversionJob:
    return ConversionJob(
        id=UUID(row.id),
        owner_id=UUID(row.owner_id),
        source_object_id=UUID(row.source_object_id),
        source_filename=row.source_filename,
        source_kind=SourceKind(row.source_kind)
        if row.source_kind is not None
        else None,
        source_sha256=row.source_sha256,
        source_size=row.source_size,
        template_id=UUID(row.template_id) if row.template_id is not None else None,
        template_version_id=(
            UUID(row.template_version_id)
            if row.template_version_id is not None
            else None
        ),
        output=JobOutput(row.output),
        presentation_options=(
            PresentationOptions.from_json(row.presentation_options)
            if row.presentation_options
            else None
        ),
        document_options=(
            DocumentOptions.from_json(row.document_options)
            if row.document_options is not None
            else None
        ),
        component_versions=_component_versions(row.component_versions),
        large_archive_confirmed=row.large_archive_confirmed,
        strict=row.strict,
        citation_style_version_id=(
            UUID(row.citation_style_version_id)
            if row.citation_style_version_id
            else None
        ),
        warnings=tuple(json.loads(row.warnings)),
        correlation_id=row.correlation_id or row.id,
        state=JobState(row.state),
        step=JobStep(row.step),
        progress=row.progress,
        request_digest=row.request_digest,
        idempotency_digest=row.idempotency_digest,
        created_at=_required_utc(row.created_at),
        updated_at=_required_utc(row.updated_at),
        attempt=row.attempt,
        source_ready=row.source_ready,
        lease_owner=row.lease_owner,
        lease_token=UUID(row.lease_token) if row.lease_token is not None else None,
        lease_expires_at=_utc(row.lease_expires_at),
        heartbeat_at=_utc(row.heartbeat_at),
        cancel_requested=row.cancel_requested,
        result_object_id=(
            UUID(row.result_object_id)
            if row.state == JobState.SUCCEEDED.value
            and row.result_object_id is not None
            else None
        ),
        result_manifest_object_id=(
            UUID(row.result_manifest_object_id)
            if row.state == JobState.SUCCEEDED.value
            and row.result_manifest_object_id is not None
            else None
        ),
        error_code=row.error_code,
        error_message=row.error_message,
        error_detail=_known_error_detail(row.error_detail),
        expires_at=_utc(row.expires_at),
    )


def _known_error_detail(value: str | None) -> str | None:
    """Drop a detail this release does not know, so newer rows stay readable."""

    if value is None or value not in ConversionErrorDetail:
        return None
    return value


def _component_versions(value: str) -> tuple[tuple[str, str], ...]:
    try:
        decoded: Any = json.loads(value)
        return tuple((str(name), str(version)) for name, version in decoded)
    except TypeError, ValueError:
        raise JobRepositoryError from None


def _required_utc(value: datetime) -> datetime:
    resolved = _utc(value)
    if resolved is None:  # pragma: no cover - the SQL schema forbids this state
        raise JobRepositoryError
    return resolved


class _SqlJobStore:
    """Validated SQL engine and shared atomic-update helpers."""

    def __init__(
        self,
        engine: Engine,
        admission_policy: JobAdmissionPolicy | None = None,
        *,
        webhook_events: bool = False,
    ) -> None:
        if engine.dialect.name not in {"sqlite", "postgresql"}:
            raise ValueError("Job repository requires SQLite or PostgreSQL")
        self._engine = engine
        self._admission_policy = admission_policy
        self._webhook_events = webhook_events

    def _lease_now(self, database: DatabaseSession) -> datetime:
        """Sample the job database's current UTC time."""

        if self._engine.dialect.name == "sqlite":
            expression = type_coerce(
                func.strftime("%Y-%m-%d %H:%M:%f", "now"), DateTime(timezone=True)
            )
        else:
            expression = func.clock_timestamp(type_=DateTime(timezone=True))
        return _required_utc(database.execute(select(expression)).scalar_one())

    def _lock_owned_lease(
        self,
        database: DatabaseSession,
        conditions: tuple[ColumnElement[bool], ...],
    ) -> None:
        if self._engine.dialect.name == "postgresql":
            database.scalar(
                select(ConversionJobRow.id)
                .where(*conditions)
                .with_for_update(key_share=True)
            )

    def _enqueue_webhook_events(
        self,
        database: DatabaseSession,
        transitions: Iterable[tuple[str, str, str, str | None]],
        now: datetime,
    ) -> None:
        """Write outbox rows only while the operator keeps webhooks enabled."""

        if self._webhook_events:
            enqueue_conversion_events(database, transitions, now)

    @staticmethod
    def _owned_lease(
        job_id: UUID, worker_id: str, lease_token: UUID
    ) -> tuple[ColumnElement[bool], ...]:
        return (
            ConversionJobRow.id == str(job_id),
            ConversionJobRow.state == JobState.RUNNING.value,
            ConversionJobRow.lease_owner == worker_id,
            ConversionJobRow.lease_token == str(lease_token),
        )

    def _update_job_row(
        self,
        database: DatabaseSession,
        statement: Update,
        job_id: str,
    ) -> ConversionJobRow | None:
        if self._engine.dialect.name != "sqlite":
            return database.scalar(statement.returning(ConversionJobRow))
        result = database.execute(statement)
        if getattr(result, "rowcount", 0) != 1:
            return None
        return database.get(ConversionJobRow, job_id)

    @staticmethod
    def _cleared_lease() -> dict[str, object]:
        return {
            "lease_owner": None,
            "lease_token": None,
            "lease_expires_at": None,
            "heartbeat_at": None,
            "cancel_requested": False,
        }
