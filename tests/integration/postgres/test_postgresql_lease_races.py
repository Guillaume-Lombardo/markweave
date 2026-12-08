"""Verify that PostgreSQL rechecks a contended lease before failing the job."""

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from psycopg import Cursor
from pytest_mock import MockerFixture
from sqlalchemy import Engine, delete, event, text
from sqlalchemy.orm import Session

from markweave.auth.models import Role, User
from markweave.jobs.models import JobOutput, JobState, JobStep, LeaseHeartbeat
from markweave.persistence.jobs import SqlJobRepository
from markweave.persistence.migrations import upgrade_database
from markweave.persistence.schema import ConversionJobRow, UserRow
from markweave.persistence.sql import SqlUserRepository, managed_database_engine
from tests.job_repository_contracts import LEASE_END, NOW, RETENTION_END, submission

pytestmark = [pytest.mark.integration, pytest.mark.requires_postgres]


@pytest.fixture
def lease_database() -> Iterator[tuple[Engine, User]]:
    with managed_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"]) as engine:
        upgrade_database(engine)
        owner = User(uuid4(), "Owner", f"lease-race-{uuid4().hex}", "hash", Role.USER)
        SqlUserRepository(engine).create(owner)
        try:
            yield engine, owner
        finally:
            with engine.begin() as connection:
                connection.execute(
                    delete(ConversionJobRow).where(
                        ConversionJobRow.owner_id == str(owner.id)
                    )
                )
                connection.execute(delete(UserRow).where(UserRow.id == str(owner.id)))


def _wait_for_row_lock(engine: Engine, waiter: int, blocker: int) -> None:
    deadline = monotonic() + 10
    with engine.connect() as connection:
        while monotonic() < deadline:
            if connection.scalar(
                text("SELECT :blocker = ANY(pg_blocking_pids(:waiter))"),
                {"blocker": blocker, "waiter": waiter},
            ):
                return
            sleep(0.01)
    pytest.fail("Recovery never waited for the competing PostgreSQL write")


@pytest.mark.parametrize("heartbeat_wins", [True, False], ids=["heartbeat", "cancel"])
def test_failing_recovery_rechecks_the_concurrent_write(  # noqa: PLR0915
    lease_database: tuple[Engine, User], heartbeat_wins: bool, mocker: MockerFixture
) -> None:
    engine, owner = lease_database
    repository = SqlJobRepository(engine)
    recovery = SqlJobRepository(engine)
    request = replace(
        submission(owner.id, output=JobOutput.DOCX),
        template_id=None,
        template_version_id=None,
    )
    job, _ = repository.create(request)
    repository.activate_source(job.id, NOW)
    claimed = repository.claim("running-worker", NOW, LEASE_END)
    assert claimed is not None and claimed.id == job.id and claimed.lease_token
    heartbeat = LeaseHeartbeat(
        job.id,
        "running-worker",
        claimed.lease_token,
        NOW,
        NOW + timedelta(hours=1),
        JobStep.DOCX,
        50,
    )
    # Advance only the recovery transaction's sampled database time past the
    # original deadline. The true SQL lease update and row lock are unchanged.
    assert claimed.lease_expires_at is not None
    recovery_at = claimed.lease_expires_at + timedelta(seconds=1)
    mocker.patch.object(recovery, "_lease_now", return_value=recovery_at)
    with Session(engine) as database:
        assert repository._lease_now(database) < recovery_at

    updated = Event()
    recovering = Event()
    commit = Event()
    pids: dict[str, int] = {}

    def hold_write(_connection, cursor: Cursor, statement: str, *_args) -> None:
        if statement.startswith("UPDATE conversion_jobs SET ") and not updated.is_set():
            pids["blocker"] = cursor.connection.info.backend_pid
            updated.set()
            assert commit.wait(15)

    def capture_recovery(_connection, cursor: Cursor, statement: str, *_args) -> None:
        if statement.startswith("UPDATE conversion_jobs SET ") and updated.is_set():
            pids["waiter"] = cursor.connection.info.backend_pid
            recovering.set()

    event.listen(engine, "after_cursor_execute", hold_write)
    event.listen(engine, "before_cursor_execute", capture_recovery)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = (
                executor.submit(repository.heartbeat, heartbeat)
                if heartbeat_wins
                else executor.submit(
                    repository.request_cancel, job.id, owner.id, NOW, RETENTION_END
                )
            )
            try:
                assert updated.wait(10)
                second = executor.submit(
                    recovery.recover_expired_leases,
                    NOW,
                    RETENTION_END,
                    NOW,
                    max_lease_recoveries=0,
                )
                assert recovering.wait(10)
                _wait_for_row_lock(engine, pids["waiter"], pids["blocker"])
            finally:
                commit.set()
            assert first.result(timeout=10)
            outcome = second.result(timeout=10)
    finally:
        event.remove(engine, "after_cursor_execute", hold_write)
        event.remove(engine, "before_cursor_execute", capture_recovery)

    assert not outcome.exhausted_job_ids
    persisted = repository.get(job.id)
    assert persisted is not None and persisted.error_code is None
    if heartbeat_wins:
        assert outcome.progressed == 0
        assert persisted.state is JobState.RUNNING and persisted.progress == 50
        assert persisted.lease_token == claimed.lease_token
        assert persisted.lease_expires_at is not None
        assert persisted.lease_expires_at > recovery_at
    else:
        assert outcome.progressed == 1
        assert persisted.state is JobState.CANCELLED
        assert persisted.lease_token is None
