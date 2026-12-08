"""Job error detail and legacy message contracts shared by both SQL profiles."""

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event, update

from markweave.auth.models import Role, User
from markweave.jobs.models import ConversionJob, JobFailure, JobState
from markweave.persistence.jobs import SqlJobRepository
from markweave.persistence.migrations import (
    downgrade_database,
    upgrade_database,
    upgrade_database_to,
)
from markweave.persistence.schema import ConversionJobRow
from markweave.persistence.sql import SqlUserRepository
from tests.job_repository_contracts import LEASE_END, NOW, RETENTION_END, submission


def exercise_job_error_detail_contract(engine: Engine) -> None:
    upgrade_database(engine)
    owner = User(uuid4(), "Owner", uuid4().hex, "hash:owner", Role.USER)
    SqlUserRepository(engine).create(owner)
    repository = SqlJobRepository(engine)

    def create_job():
        request = replace(
            submission(owner.id), template_id=None, template_version_id=None
        )
        return repository.create(request)[0]

    template_error = "template_integrity"
    legacy_font = "[font_contract] Template font 'Confidential Font' is unavailable."
    legacy_style = "[required_styles] Template style 'Confidential Style' is invalid."
    messages = [
        (
            template_error,
            legacy_font,
            "[font_contract] Template font contract is invalid."
            " Choose another template or ask its owner to update it.",
        ),
        (
            template_error,
            legacy_style,
            "[required_styles] Template is missing required styles or layouts."
            " Choose another template or ask its owner to update it.",
        ),
        (
            template_error,
            "Template integrity check failed.",
            "Template integrity check failed.",
        ),
        ("validation", legacy_font, legacy_font),
    ]
    job_ids = [create_job().id for _ in messages]
    downgrade_database(engine, "20261207_36")
    with engine.begin() as connection:
        for job_id, (code, message, _) in zip(job_ids, messages, strict=True):
            connection.execute(
                update(ConversionJobRow)
                .where(ConversionJobRow.id == str(job_id))
                .values(
                    state=JobState.FAILED.value,
                    error_code=code,
                    error_message=message,
                    expires_at=RETENTION_END,
                )
            )

    updates: list[str] = []

    def record_updates(_conn, _cursor, statement, _params, _context, _executemany):
        if statement.startswith("UPDATE conversion_jobs"):
            updates.append(statement)

    event.listen(engine, "before_cursor_execute", record_updates)
    try:
        upgrade_database_to(engine, "20261207_37")
    finally:
        event.remove(engine, "before_cursor_execute", record_updates)
    assert len(updates) == 1
    assert "CASE" in updates[0]

    upgrade_database(engine)
    for job_id, (code, _, expected) in zip(job_ids, messages, strict=True):
        loaded = repository.get(job_id)
        assert loaded is not None
        assert loaded.state is JobState.FAILED
        assert loaded.error_code == code
        assert loaded.error_message == expected
        assert loaded.error_detail is None

    created = create_job()
    repository.activate_source(created.id, NOW)
    claimed = repository.claim("detail-worker", NOW, LEASE_END)
    assert claimed is not None and claimed.id == created.id
    assert claimed.lease_token is not None
    failure = JobFailure(
        claimed.id,
        "detail-worker",
        claimed.lease_token,
        template_error,
        "[required_styles] Word template is missing required paragraph style 'Normal'.",
        NOW,
        RETENTION_END,
        detail="template_required_styles",
    )
    with pytest.raises(ValueError, match="Job error detail is invalid"):
        repository.fail(replace(failure, detail="unregistered_detail"))
    assert repository.get(claimed.id) == claimed
    failed = repository.fail(failure)
    assert failed.error_detail == failure.detail
    assert failed.error_message == failure.message
    assert SqlJobRepository(engine).get(failed.id) == failed

    _assert_unknown_detail_stays_readable(engine, repository, owner.id, failed)


def _assert_unknown_detail_stays_readable(
    engine: Engine, repository: SqlJobRepository, owner_id: UUID, failed: ConversionJob
) -> None:
    """A detail written by a newer release must not make the job unreadable."""

    with engine.begin() as connection:
        connection.execute(
            update(ConversionJobRow)
            .where(ConversionJobRow.id == str(failed.id))
            .values(error_detail="detail_from_a_newer_release")
        )
    newer = repository.get(failed.id)
    assert newer is not None
    assert newer.error_detail is None
    assert newer.error_message == failed.error_message
    page = repository.list_owner(owner_id, offset=0, limit=100)
    listed = {job.id: job for job in page.items}
    assert listed[failed.id].error_detail is None
