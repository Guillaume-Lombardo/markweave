"""HTML and ODT job persistence contracts shared by SQL profiles."""

from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, insert, inspect, select, update
from sqlalchemy.engine import Engine, RowMapping
from sqlalchemy.exc import IntegrityError

from markweave.auth.models import Role, User
from markweave.jobs.models import ConversionJob, JobFailure, JobOutput
from markweave.persistence.jobs import SqlJobRepository
from markweave.persistence.migrations import downgrade_database, upgrade_database
from markweave.persistence.schema import (
    ConversionJobRow,
    WebhookDeliveryRow,
    WebhookEndpointRow,
)
from markweave.persistence.sql import SqlUserRepository
from tests.job_repository_contracts import submission

_PREVIOUS_REVISION = "20261207_37"


def exercise_document_output_repository(engine) -> None:
    owner = User(uuid4(), "Documents", uuid4().hex, "hash:fixture", Role.USER)
    SqlUserRepository(engine).create(owner)
    repository = SqlJobRepository(engine)
    # Seed with the current model, then use the downgraded database as the fixture.
    failed = _create_failed_docx_with_delivery(engine, owner.id)
    downgrade_database(engine, _PREVIOUS_REVISION)
    delivery = _delivery(engine, failed.id)
    assert delivery["event_type"] == "conversion.failed"
    assert delivery["state"] == "pending"
    indexes = {
        index["name"] for index in inspect(engine).get_indexes("webhook_deliveries")
    }
    assert {
        "ix_webhook_deliveries_active",
        "ix_webhook_deliveries_leased",
        "ix_webhook_deliveries_pending_age",
    } <= indexes
    upgrade_database(engine)
    assert failed.error_detail == "raw_html"
    assert repository.get(failed.id) == failed
    assert _delivery(engine, failed.id) == delivery
    assert {
        index["name"] for index in inspect(engine).get_indexes("webhook_deliveries")
    } == indexes

    jobs = []
    for output in (JobOutput.HTML, JobOutput.ODT):
        job, replayed = repository.create(
            replace(
                submission(owner.id, output=output),
                template_id=None,
                template_version_id=None,
            )
        )
        assert not replayed
        loaded = repository.get(job.id)
        assert loaded is not None and loaded.output is output
        jobs.append(loaded)

    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            update(ConversionJobRow)
            .where(ConversionJobRow.id == str(jobs[0].id))
            .values(output="epub")
        )
    with pytest.raises(RuntimeError, match="HTML or ODT jobs exist"):
        downgrade_database(engine, _PREVIOUS_REVISION)
    assert [repository.get(job.id) for job in jobs] == jobs

    triggers = _triggers(engine)
    with engine.begin() as connection:
        connection.execute(
            delete(ConversionJobRow).where(
                ConversionJobRow.id.in_([str(job.id) for job in jobs])
            )
        )
    downgrade_database(engine, _PREVIOUS_REVISION)
    assert _triggers(engine) == triggers
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            insert(ConversionJobRow).values(**_row(owner.id, JobOutput.HTML.value))
        )
    upgrade_database(engine)
    assert _triggers(engine) == triggers
    job, _ = repository.create(
        replace(
            submission(owner.id, output=JobOutput.ODT),
            template_id=None,
            template_version_id=None,
        )
    )
    assert repository.get(job.id) == job


def _create_failed_docx_with_delivery(engine: Engine, owner_id: UUID) -> ConversionJob:
    request = replace(
        submission(owner_id, output=JobOutput.DOCX),
        template_id=None,
        template_version_id=None,
    )
    now = request.created_at
    with engine.begin() as connection:
        connection.execute(
            insert(WebhookEndpointRow).values(
                id=str(uuid4()),
                owner_id=str(owner_id),
                url_ciphertext=b"fixture",
                secret_ciphertext=b"fixture",
                secret_generation=1,
                enabled=True,
                created_at=now,
                updated_at=now,
            )
        )
    repository = SqlJobRepository(engine, webhook_events=True)
    job, _ = repository.create(request)
    repository.activate_source(job.id, now)
    lease = repository.claim("worker", now, now + timedelta(minutes=1))
    assert lease is not None and lease.id == job.id and lease.lease_token is not None
    return repository.fail(
        JobFailure(
            job.id,
            "worker",
            lease.lease_token,
            "validation",
            "Markdown input contains raw HTML.",
            now,
            now + timedelta(hours=1),
            detail="raw_html",
        )
    )


def _delivery(engine: Engine, job_id: UUID) -> RowMapping:
    with engine.connect() as connection:
        return (
            connection.execute(
                select(WebhookDeliveryRow.__table__).where(
                    WebhookDeliveryRow.job_id == str(job_id)
                )
            )
            .mappings()
            .one()
        )


def _triggers(engine) -> list[str]:
    if engine.dialect.name != "sqlite":
        return []
    with engine.connect() as connection:
        return [
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY name"
            )
        ]


def _row(owner_id, output: str) -> dict[str, object]:
    template = submission(owner_id)
    return {
        "id": str(uuid4()),
        "owner_id": str(owner_id),
        "source_object_id": str(uuid4()),
        "output": output,
        "component_versions": "[]",
        "state": "queued",
        "step": "queued",
        "progress": 0,
        "request_digest": template.request_digest,
        "created_at": template.created_at,
        "updated_at": template.created_at,
        "attempt": 0,
        "source_ready": False,
        "large_archive_confirmed": False,
        "strict": False,
        "cancel_requested": False,
        "cleanup_completed": False,
    }
