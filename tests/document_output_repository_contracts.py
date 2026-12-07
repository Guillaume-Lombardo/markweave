"""HTML and ODT job persistence contracts shared by SQL profiles."""

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import delete, insert, update
from sqlalchemy.exc import IntegrityError

from markweave.auth.models import Role, User
from markweave.jobs.models import JobOutput
from markweave.persistence.jobs import SqlJobRepository
from markweave.persistence.migrations import downgrade_database, upgrade_database
from markweave.persistence.schema import ConversionJobRow
from markweave.persistence.sql import SqlUserRepository
from tests.job_repository_contracts import submission

_PREVIOUS_REVISION = "20261206_35"


def exercise_document_output_repository(engine) -> None:
    owner = User(uuid4(), "Documents", uuid4().hex, "hash:fixture", Role.USER)
    SqlUserRepository(engine).create(owner)
    repository = SqlJobRepository(engine)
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
