"""Real SQLite durable queue integration coverage."""

import hashlib
import importlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Lock
from uuid import uuid4

import pytest
from sqlalchemy import Engine, inspect, select, update
from sqlalchemy.orm import Session as DatabaseSession

from markweave.auth.models import Role, User
from markweave.conversion import processor as processor_module
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.jobs.models import (
    ConversionJob,
    JobOutput,
    JobProcessResult,
    JobRequest,
    JobState,
    JobStep,
    LeaseHeartbeat,
)
from markweave.jobs.service import JobService, JobServicePolicy
from markweave.jobs.worker import ConversionWorker, WorkerPolicy, WorkerRuntime
from markweave.persistence.jobs import SqlJobRepository
from markweave.persistence.migrations import downgrade_database, upgrade_database
from markweave.persistence.schema import ConversionJobRow, TemplateDocumentOptionsRow
from markweave.persistence.sql import (
    SqlUserRepository,
    create_database_engine,
    standalone_database_url,
)
from markweave.persistence.templates import (
    SqlTemplateCatalogRepository,
    SqlTemplateSelectionRepository,
)
from markweave.storage import (
    FilesystemObjectStore,
    ObjectKey,
    ObjectScope,
    ObjectStore,
    ObjectStoreError,
)
from markweave.templates.models import TemplateVersion
from markweave.templates.processor import build_template_conversion_worker
from markweave.templates.service import TemplateRecoveryPolicy, TemplateService
from markweave.templates.validation import ValidatedTemplate
from tests.job_repository_contracts import (
    TEMPLATE_ID,
    TEMPLATE_VERSION_ID,
    exercise_graceful_release,
    exercise_job_repository_contract,
    exercise_lease_recovery_cap,
    expire_processing_lease,
    submission,
)
from tests.sqlite_compatibility import (
    enforce_sqlite_334_alter_grammar,
    enforce_sqlite_334_update_grammar,
)
from tests.template_records import publish_template_pair

pytestmark = pytest.mark.light_coverage

COMPONENT_VERSIONS = (("md-converter", "0.1.0"),)
INTEGRITY_COLUMNS = {
    "source_filename",
    "source_kind",
    "source_sha256",
    "source_size",
    "result_manifest_object_id",
}


@pytest.mark.integration
def test_error_detail_migration_scrubs_stored_template_failure_content(
    tmp_path: Path,
) -> None:
    migration = importlib.import_module(
        "markweave.persistence.migrations.versions.20261207_37_job_error_detail"
    )
    assert {
        code.value: summary
        for code, summary in processor_module._TEMPLATE_FAILURE_SUMMARIES.items()
    } == migration._TEMPLATE_FAILURE_SUMMARIES
    engine = create_database_engine(standalone_database_url(tmp_path))
    try:
        upgrade_database(engine)
        owner = User(uuid4(), "Owner", "scrub-owner", "hash:owner", Role.USER)
        SqlUserRepository(engine).create(owner)
        repository = SqlJobRepository(engine)
        messages = {
            "template_integrity": (
                "[font_contract] Template font 'Confidential Font' is unavailable "
                "or missing from the font declaration."
            ),
            "validation": "Markdown input contains raw HTML.",
        }
        job_ids = {}
        for code, message in messages.items():
            created, _ = repository.create(
                replace(
                    submission(owner.id), template_id=None, template_version_id=None
                )
            )
            job_ids[code] = created.id
            with DatabaseSession(engine) as database, database.begin():
                database.execute(
                    update(ConversionJobRow)
                    .where(ConversionJobRow.id == str(created.id))
                    .values(
                        state=JobState.FAILED.value,
                        error_code=code,
                        error_message=message,
                        expires_at=datetime.now(UTC) + timedelta(days=1),
                    )
                )

        downgrade_database(engine, "20261207_36")
        upgrade_database(engine)

        scrubbed = repository.get(job_ids["template_integrity"])
        assert scrubbed is not None
        assert scrubbed.error_message == (
            "[font_contract] Template font contract is invalid."
            " Choose another template or ask its owner to update it."
        )
        assert scrubbed.error_detail is None
        untouched = repository.get(job_ids["validation"])
        assert untouched is not None
        assert untouched.error_message == messages["validation"]
    finally:
        engine.dispose()


@pytest.mark.integration
def test_optional_template_migration_round_trip(tmp_path: Path) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database(engine)
    columns = {
        column["name"]: column
        for column in inspect(engine).get_columns("conversion_jobs")
    }
    assert columns["template_id"]["nullable"]
    assert columns["template_version_id"]["nullable"]
    assert any(
        constraint["name"] == "ck_conversion_jobs_template_pair"
        for constraint in inspect(engine).get_check_constraints("conversion_jobs")
    )

    downgrade_database(engine, "20260825_12")
    downgraded = {
        column["name"]: column
        for column in inspect(engine).get_columns("conversion_jobs")
    }
    assert not downgraded["template_id"]["nullable"]
    assert not downgraded["template_version_id"]["nullable"]

    upgrade_database(engine)
    engine.dispose()


@pytest.mark.integration
def test_document_options_rollback_preserves_existing_templates_and_jobs(
    tmp_path: Path,
) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    enforce_sqlite_334_alter_grammar(engine)
    try:
        upgrade_database(engine)
        owner = User(
            uuid4(), "Owner", "document-options-owner", "hash:owner", Role.USER
        )
        SqlUserRepository(engine).create(owner)
        publish_template_pair(engine, owner.id, TEMPLATE_ID, TEMPLATE_VERSION_ID)
        with DatabaseSession(engine) as database, database.begin():
            database.add(
                TemplateDocumentOptionsRow(
                    template_id=str(TEMPLATE_ID),
                    options=DocumentOptions(True, 2, True).canonical_json(),
                )
            )
        repository = SqlJobRepository(engine)
        request = replace(
            submission(owner.id),
            document_options=DocumentOptions(number_sections=False),
        )
        job, _ = repository.create(request)
        assert job.document_options == DocumentOptions(True, 2, False)

        downgrade_database(engine, "20261126_28")
        assert not inspect(engine).has_table("template_document_options")
        assert "document_options" not in {
            column["name"] for column in inspect(engine).get_columns("conversion_jobs")
        }
        upgrade_database(engine)

        restored = repository.get(job.id)
        assert restored is not None and restored.document_options is None
        catalog = SqlTemplateCatalogRepository(engine)
        template = catalog.get(TEMPLATE_ID)
        assert (
            template is not None and template.current_version_id == TEMPLATE_VERSION_ID
        )
        assert template.document_options is None
    finally:
        engine.dispose()


@pytest.mark.integration
def test_repository_persists_pandoc_default_job(tmp_path: Path) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database(engine)
    owner = User(uuid4(), "Owner", "default-owner", "hash:owner", Role.USER)
    SqlUserRepository(engine).create(owner)

    created, replayed = SqlJobRepository(engine).create(
        replace(
            submission(owner.id),
            template_id=None,
            template_version_id=None,
        )
    )

    assert not replayed
    assert created.template_id is None
    assert created.template_version_id is None
    engine.dispose()


@pytest.mark.integration
def test_recovery_never_requeues_terminal_rows_with_stale_lease_data(
    tmp_path: Path,
) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database(engine)
    owner = User(uuid4(), "Owner", "recovery-owner", "hash:owner", Role.USER)
    SqlUserRepository(engine).create(owner)
    repository = SqlJobRepository(engine)
    now = datetime.now(UTC)
    created, _ = repository.create(
        replace(submission(owner.id), template_id=None, template_version_id=None)
    )
    with DatabaseSession(engine) as database, database.begin():
        database.execute(
            update(ConversionJobRow)
            .where(ConversionJobRow.id == str(created.id))
            .values(
                state=JobState.FAILED.value,
                lease_expires_at=now - timedelta(seconds=1),
            )
        )

    assert repository.recover_expired_leases(now, now, now).progressed == 0
    with DatabaseSession(engine) as database:
        state = database.scalar(
            select(ConversionJobRow.state).where(ConversionJobRow.id == str(created.id))
        )
    assert state == JobState.FAILED.value
    engine.dispose()


@pytest.mark.integration
def test_integrity_revision_round_trip_uses_sqlite_334_table_copy(
    tmp_path: Path,
) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database(engine)
    enforce_sqlite_334_alter_grammar(engine)
    before = inspect(engine)
    expected_foreign_keys = before.get_foreign_keys("conversion_jobs")
    expected_indexes = before.get_indexes("conversion_jobs")
    citation_index = "ix_conversion_jobs_citation_style_version_id"
    assert [
        index["column_names"]
        for index in expected_indexes
        if index["name"] == citation_index
    ] == [["citation_style_version_id"]]
    assert {
        column["name"] for column in before.get_columns("conversion_jobs")
    } >= INTEGRITY_COLUMNS

    downgrade_database(engine, "20260824_11")
    downgraded = inspect(engine)
    assert INTEGRITY_COLUMNS.isdisjoint(
        column["name"] for column in downgraded.get_columns("conversion_jobs")
    )
    assert downgraded.get_foreign_keys("conversion_jobs") == expected_foreign_keys
    assert downgraded.get_indexes("conversion_jobs") == [
        index for index in expected_indexes if index["name"] != citation_index
    ]

    upgrade_database(engine)
    upgraded = inspect(engine)
    assert {
        column["name"] for column in upgraded.get_columns("conversion_jobs")
    } >= INTEGRITY_COLUMNS
    assert upgraded.get_foreign_keys("conversion_jobs") == expected_foreign_keys
    assert upgraded.get_indexes("conversion_jobs") == expected_indexes
    engine.dispose()


class ControlledClock:
    """Thread-safe logical clock for deterministic lease integration tests."""

    def __init__(self, now: datetime) -> None:
        self._now = now
        self._lock = Lock()

    def __call__(self) -> datetime:
        with self._lock:
            return self._now

    def advance(self, seconds: float) -> datetime:
        with self._lock:
            self._now += timedelta(seconds=seconds)
            return self._now


class ObservedHeartbeatRepository(SqlJobRepository):
    """Signal only after a real heartbeat uses the requested logical time."""

    def __init__(
        self,
        engine: Engine,
        observed: Event,
        minimum_observed_at: datetime,
        clock: ControlledClock,
    ) -> None:
        super().__init__(engine)
        self._observed = observed
        self._minimum_observed_at = minimum_observed_at
        self._test_clock = clock

    def _lease_now(self, database: DatabaseSession) -> datetime:
        return self._test_clock()

    def heartbeat(self, heartbeat: LeaseHeartbeat) -> bool:
        renewed = super().heartbeat(heartbeat)
        if renewed and heartbeat.now >= self._minimum_observed_at:
            self._observed.set()
        return renewed


class DeterministicProcessor:
    """Small real worker boundary that deterministically publishes bytes."""

    def process(
        self,
        job: ConversionJob,
        *,
        cancelled: Callable[[], bool],
        progress: Callable[[JobStep, int], None],
    ) -> JobProcessResult:
        assert job.state is JobState.RUNNING
        assert not cancelled()
        progress(JobStep.DOCX, 70)
        return JobProcessResult(b"real-worker-result")


class FailingProcessor(DeterministicProcessor):
    """Expected safe processor failure used with real persistence boundaries."""

    def process(
        self,
        job: ConversionJob,
        *,
        cancelled: Callable[[], bool],
        progress: Callable[[JobStep, int], None],
    ) -> JobProcessResult:
        assert job.state is JobState.RUNNING
        raise ConversionError(
            ConversionErrorCode.INVALID_DOCX, "Conversion output is invalid."
        )


class TemplateBytesProcessor:
    """Prove the composed worker receives the persisted frozen bytes."""

    def process_with_template(  # noqa: PLR0913 - explicit worker boundary
        self,
        job: ConversionJob,
        template: TemplateVersion,
        template_content: bytes,
        *,
        cancelled: Callable[[], bool],
        deadline_monotonic: float | None,
        progress: Callable[[JobStep, int], None],
    ) -> JobProcessResult:
        assert not cancelled()
        assert deadline_monotonic is None
        assert template.id == job.template_version_id
        progress(JobStep.DOCX, 70)
        return JobProcessResult(b"used:" + template_content)


class ResultStoreFailure:
    """Delegate real source storage while failing result publication deterministically."""

    def __init__(self, delegate: ObjectStore) -> None:
        self._delegate = delegate

    def put(self, key: ObjectKey, content: bytes) -> None:
        if key.scope is ObjectScope.RESULT:
            raise ObjectStoreError("Object storage operation failed")
        self._delegate.put(key, content)

    def get(self, key: ObjectKey) -> bytes:
        return self._delegate.get(key)

    def delete(self, key: ObjectKey) -> None:
        self._delegate.delete(key)

    def exists(self, key: ObjectKey) -> bool:
        return self._delegate.exists(key)

    def is_ready(self) -> bool:
        return self._delegate.is_ready()


class BlockingResultStore(ResultStoreFailure):
    """Block a real result write while the worker must retain its lease."""

    def __init__(self, delegate: ObjectStore, entered: Event, release: Event) -> None:
        super().__init__(delegate)
        self._entered = entered
        self._release = release

    def put(self, key: ObjectKey, content: bytes) -> None:
        if key.scope is ObjectScope.RESULT:
            self._entered.set()
            if not self._release.wait(5):
                raise RuntimeError("Test result publication was not released")
            self._delegate.put(key, content)
            return
        self._delegate.put(key, content)


@pytest.mark.integration
def test_sqlite_job_repository_contract_and_restart(tmp_path: Path) -> None:
    database_url = standalone_database_url(tmp_path)
    engine = create_database_engine(database_url)
    enforce_sqlite_334_update_grammar(engine)
    upgrade_database(engine)
    users = SqlUserRepository(engine)
    owner = User(uuid4(), "Owner", "owner", "hash:owner", Role.USER)
    other = User(uuid4(), "Other", "other", "hash:other", Role.USER)
    users.create(owner)
    users.create(other)
    publish_template_pair(engine, owner.id, TEMPLATE_ID, TEMPLATE_VERSION_ID)
    exercise_job_repository_contract(SqlJobRepository(engine), owner.id, other.id)
    engine.dispose()

    reopened = create_database_engine(database_url)
    assert (
        SqlJobRepository(reopened).list_owner(owner.id, offset=0, limit=100).total > 0
    )
    reopened.dispose()


@pytest.mark.integration
def test_sqlite_worker_crosses_real_database_and_filesystem_boundaries(
    tmp_path: Path,
) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database(engine)
    owner = User(uuid4(), "Owner", "worker-owner", "hash:owner", Role.USER)
    SqlUserRepository(engine).create(owner)
    frozen_content = b"exact-frozen-template"
    publish_template_pair(
        engine,
        owner.id,
        TEMPLATE_ID,
        TEMPLATE_VERSION_ID,
        sha256=hashlib.sha256(frozen_content).hexdigest(),
        size=len(frozen_content),
    )
    repository = SqlJobRepository(engine)
    objects = FilesystemObjectStore(tmp_path)
    objects.put(
        ObjectKey(ObjectScope.TEMPLATE_VERSION, owner.id, TEMPLATE_VERSION_ID),
        frozen_content,
    )
    service = JobService(repository, objects, JobServicePolicy(60))
    queued, replayed = service.submit(
        JobRequest(
            owner.id,
            b"# Real worker",
            TEMPLATE_ID,
            TEMPLATE_VERSION_ID,
            JobOutput.DOCX,
            COMPONENT_VERSIONS,
            datetime.now(UTC),
        ),
        "real-worker",
    )
    assert not replayed
    resolver = TemplateService(
        catalog=SqlTemplateCatalogRepository(engine),
        selections=SqlTemplateSelectionRepository(engine),
        objects=objects,
        validate_content=lambda data, _declaration: ValidatedTemplate(
            hashlib.sha256(data).hexdigest(), (), (), (), ()
        ),
        recovery_policy=TemplateRecoveryPolicy(60),
    )
    worker = build_template_conversion_worker(
        worker_id="sqlite-worker",
        repository=repository,
        objects=objects,
        resolver=resolver,
        processor=TemplateBytesProcessor(),
        clock=lambda: datetime.now(UTC),
        policy=WorkerPolicy(1, 0.05, 60, 1),
    )
    assert worker.run_once()
    finished, content = service.download(
        queued.id, actor_id=owner.id, actor_is_admin=False
    )
    assert finished.state is JobState.SUCCEEDED
    assert content == b"used:" + frozen_content

    failed_job, _ = service.submit(
        JobRequest(
            owner.id,
            b"# Integrity failure",
            TEMPLATE_ID,
            TEMPLATE_VERSION_ID,
            JobOutput.DOCX,
            COMPONENT_VERSIONS,
            datetime.now(UTC),
        ),
        "template-integrity",
    )
    objects.put(
        ObjectKey(ObjectScope.TEMPLATE_VERSION, owner.id, TEMPLATE_VERSION_ID),
        b"tampered",
    )
    assert worker.run_once()
    failed = repository.get(failed_job.id)
    assert failed is not None
    assert failed.state is JobState.FAILED
    assert failed.error_code == ConversionErrorCode.TEMPLATE_INTEGRITY.value
    engine.dispose()


@pytest.mark.integration
def test_periodic_heartbeat_prevents_long_sqlite_stage_recovery(tmp_path: Path) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database(engine)
    owner = User(uuid4(), "Owner", "heartbeat-owner", "hash:owner", Role.USER)
    SqlUserRepository(engine).create(owner)
    publish_template_pair(engine, owner.id, TEMPLATE_ID, TEMPLATE_VERSION_ID)
    initial_time = datetime(2026, 8, 24, tzinfo=UTC)
    clock = ControlledClock(initial_time)
    heartbeat_observed = Event()
    repository = ObservedHeartbeatRepository(
        engine,
        heartbeat_observed,
        initial_time + timedelta(seconds=0.06),
        clock,
    )
    objects = FilesystemObjectStore(tmp_path)
    service = JobService(repository, objects, JobServicePolicy(60))
    queued, _ = service.submit(
        JobRequest(
            owner.id,
            b"# Slow stage",
            TEMPLATE_ID,
            TEMPLATE_VERSION_ID,
            JobOutput.DOCX,
            COMPONENT_VERSIONS,
            datetime.now(UTC),
        ),
        None,
    )

    class SlowProcessor(DeterministicProcessor):
        def process(
            self,
            job: ConversionJob,
            *,
            cancelled: Callable[[], bool],
            progress: Callable[[JobStep, int], None],
        ) -> JobProcessResult:
            assert job.state is JobState.RUNNING
            assert not cancelled()
            processor_entered.set()
            assert processor_release.wait(2)
            return JobProcessResult(b"slow-result")

    processor_entered = Event()
    processor_release = Event()
    worker = ConversionWorker(
        worker_id="heartbeat-worker",
        runtime=WorkerRuntime(repository, objects, SlowProcessor(), clock),
        policy=WorkerPolicy(0.08, 0.02, 60, 1),
    )
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(worker.run_once)
        try:
            assert processor_entered.wait(1)
            clock.advance(0.06)
            assert heartbeat_observed.wait(1)
            now = clock.advance(0.04)
            assert now > initial_time + timedelta(seconds=0.08)
            assert repository.recover_expired_leases(now, now, now).progressed == 0
            assert repository.claim("duplicate-worker", now, now) is None
        finally:
            processor_release.set()
        assert future.result()
    finished = repository.get(queued.id)
    assert finished is not None and finished.state is JobState.SUCCEEDED
    engine.dispose()


@pytest.mark.integration
def test_heartbeat_covers_blocked_real_result_publication(tmp_path: Path) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database(engine)
    owner = User(uuid4(), "Owner", "publish-owner", "hash:owner", Role.USER)
    SqlUserRepository(engine).create(owner)
    publish_template_pair(engine, owner.id, TEMPLATE_ID, TEMPLATE_VERSION_ID)
    initial_time = datetime(2026, 8, 28, tzinfo=UTC)
    clock = ControlledClock(initial_time)
    heartbeat_observed = Event()
    repository = ObservedHeartbeatRepository(
        engine,
        heartbeat_observed,
        initial_time + timedelta(seconds=0.06),
        clock,
    )
    files = FilesystemObjectStore(tmp_path)
    entered = Event()
    release = Event()
    objects = BlockingResultStore(files, entered, release)
    queued, _ = JobService(repository, objects, JobServicePolicy(60)).submit(
        JobRequest(
            owner.id,
            b"# Blocked publication",
            TEMPLATE_ID,
            TEMPLATE_VERSION_ID,
            JobOutput.DOCX,
            COMPONENT_VERSIONS,
            datetime.now(UTC),
        ),
        None,
    )
    worker = ConversionWorker(
        worker_id="publication-worker",
        runtime=WorkerRuntime(repository, objects, DeterministicProcessor(), clock),
        policy=WorkerPolicy(0.08, 0.02, 60, 1),
    )
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(worker.run_once)
            assert entered.wait(2)
            clock.advance(0.06)
            assert heartbeat_observed.wait(2)
            now = clock.advance(0.04)
            assert now > initial_time + timedelta(seconds=0.08)
            assert repository.recover_expired_leases(now, now, now).progressed == 0
            assert repository.claim("duplicate-publication", now, now) is None
            release.set()
            assert future.result()
    finally:
        release.set()
    finished = repository.get(queued.id)
    assert finished is not None and finished.state is JobState.SUCCEEDED
    engine.dispose()


@pytest.mark.integration
def test_real_sqlite_worker_failures_are_durable_and_recoverable(
    tmp_path: Path,
) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database(engine)
    owner = User(uuid4(), "Owner", "failure-owner", "hash:owner", Role.USER)
    SqlUserRepository(engine).create(owner)
    publish_template_pair(engine, owner.id, TEMPLATE_ID, TEMPLATE_VERSION_ID)
    repository = SqlJobRepository(engine)
    files = FilesystemObjectStore(tmp_path)
    service = JobService(repository, files, JobServicePolicy(60))
    now = datetime.now(UTC)
    failed_job, _ = service.submit(
        JobRequest(
            owner.id,
            b"# Conversion failure",
            TEMPLATE_ID,
            TEMPLATE_VERSION_ID,
            JobOutput.DOCX,
            COMPONENT_VERSIONS,
            now,
        ),
        "conversion-failure",
    )
    failing_worker = ConversionWorker(
        worker_id="conversion-failure-worker",
        runtime=WorkerRuntime(repository, files, FailingProcessor(), lambda: now),
        policy=WorkerPolicy(1, 0.05, 60, 1),
    )
    assert failing_worker.run_once()
    failed = repository.get(failed_job.id)
    assert failed is not None and failed.state is JobState.FAILED
    assert failed.error_code == ConversionErrorCode.INVALID_DOCX.value

    publication_job, _ = service.submit(
        JobRequest(
            owner.id,
            b"# Publication failure",
            TEMPLATE_ID,
            TEMPLATE_VERSION_ID,
            JobOutput.DOCX,
            COMPONENT_VERSIONS,
            now,
        ),
        "publication-failure",
    )
    publication_worker = ConversionWorker(
        worker_id="publication-failure-worker",
        runtime=WorkerRuntime(
            repository, ResultStoreFailure(files), DeterministicProcessor(), lambda: now
        ),
        policy=WorkerPolicy(1, 0.05, 60, 1),
    )
    with pytest.raises(ObjectStoreError):
        publication_worker.run_once()
    running = repository.get(publication_job.id)
    assert running is not None and running.state is JobState.RUNNING
    expire_processing_lease(engine, publication_job.id)
    recovered_at = now + timedelta(seconds=2)
    assert (
        repository.recover_expired_leases(recovered_at, recovered_at, now).progressed
        == 1
    )
    recovered = repository.get(publication_job.id)
    assert recovered is not None and recovered.state is JobState.QUEUED
    engine.dispose()


@pytest.mark.integration
def test_sqlite_and_filesystem_lease_recovery_cap(tmp_path: Path) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database(engine)
    owner = User(uuid4(), "Owner", "lease-recovery-owner", "hash:owner", Role.USER)
    SqlUserRepository(engine).create(owner)
    exercise_lease_recovery_cap(engine, FilesystemObjectStore(tmp_path), owner.id)


@pytest.mark.integration
def test_sqlite_graceful_release_uses_database_leases(tmp_path: Path) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    try:
        upgrade_database(engine)
        owner = User(uuid4(), "Owner", "graceful-owner", "hash:owner", Role.USER)
        SqlUserRepository(engine).create(owner)
        exercise_graceful_release(engine, FilesystemObjectStore(tmp_path), owner.id)
    finally:
        engine.dispose()


@pytest.mark.integration
def test_sqlite_job_service_idempotency_is_concurrent(tmp_path: Path) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database(engine)
    owner = User(uuid4(), "Owner", "idempotent-owner", "hash:owner", Role.USER)
    SqlUserRepository(engine).create(owner)
    publish_template_pair(engine, owner.id, TEMPLATE_ID, TEMPLATE_VERSION_ID)
    repository = SqlJobRepository(engine)
    service = JobService(
        repository, FilesystemObjectStore(tmp_path), JobServicePolicy(60)
    )
    request = JobRequest(
        owner.id,
        b"# Concurrent idempotency",
        TEMPLATE_ID,
        TEMPLATE_VERSION_ID,
        JobOutput.DOCX,
        COMPONENT_VERSIONS,
        datetime.now(UTC),
    )
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = tuple(
            executor.map(
                lambda _index: service.submit(request, "same-owner-request"), range(8)
            )
        )
    assert len({job.id for job, _replayed in results}) == 1
    assert sum(not replayed for _job, replayed in results) == 1
    assert all(job.source_ready for job, _replayed in results)
    engine.dispose()
