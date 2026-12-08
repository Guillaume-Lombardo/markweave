"""Real PostgreSQL durable queue and concurrent claim coverage."""

import hashlib
import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import boto3
import pytest
from sqlalchemy import delete, inspect, update

from markweave.auth.models import Role, User
from markweave.conversion.errors import ConversionErrorCode
from markweave.conversion.processor import build_production_processor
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
from markweave.jobs.worker import WorkerPolicy
from markweave.persistence.jobs import SqlJobRepository
from markweave.persistence.migrations import downgrade_database, upgrade_database
from markweave.persistence.schema import ConversionJobRow, TemplateRow, UserRow
from markweave.persistence.sql import (
    SqlUserRepository,
    create_database_engine,
    managed_database_engine,
)
from markweave.persistence.templates import (
    SqlTemplateCatalogRepository,
    SqlTemplateSelectionRepository,
)
from markweave.storage import (
    FilesystemObjectStore,
    ObjectKey,
    ObjectScope,
    S3ObjectStore,
)
from markweave.templates.models import TemplateVersion
from markweave.templates.processor import build_template_conversion_worker
from markweave.templates.service import TemplateRecoveryPolicy, TemplateService
from markweave.templates.validation import ValidatedTemplate
from tests.functional.test_presentation_api import settings_for
from tests.job_repository_contracts import (
    LEASE_END,
    NOW,
    RETENTION_END,
    TEMPLATE_ID,
    TEMPLATE_VERSION_ID,
    exercise_graceful_release,
    exercise_job_repository_contract,
    exercise_lease_recovery_cap,
    expire_processing_lease,
    submission,
)
from tests.template_records import publish_template_pair

INTEGRITY_COLUMNS = {
    "source_filename",
    "source_kind",
    "source_sha256",
    "source_size",
    "result_manifest_object_id",
}


@pytest.mark.integration
@pytest.mark.requires_postgres
def test_integrity_revision_round_trip_preserves_postgresql_schema() -> None:
    engine = create_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"])
    upgrade_database(engine)
    before = inspect(engine)
    expected_foreign_keys = before.get_foreign_keys("conversion_jobs")
    expected_indexes = before.get_indexes("conversion_jobs")
    citation_index = "ix_conversion_jobs_citation_style_version_id"
    assert [
        index["column_names"]
        for index in expected_indexes
        if index["name"] == citation_index
    ] == [["citation_style_version_id"]]
    try:
        try:
            downgrade_database(engine, "20260824_11")
            downgraded = inspect(engine)
            assert INTEGRITY_COLUMNS.isdisjoint(
                column["name"] for column in downgraded.get_columns("conversion_jobs")
            )
            assert (
                downgraded.get_foreign_keys("conversion_jobs") == expected_foreign_keys
            )
            assert downgraded.get_indexes("conversion_jobs") == [
                index for index in expected_indexes if index["name"] != citation_index
            ]
        finally:
            upgrade_database(engine)
        upgraded = inspect(engine)
        assert {
            column["name"] for column in upgraded.get_columns("conversion_jobs")
        } >= INTEGRITY_COLUMNS
        assert upgraded.get_foreign_keys("conversion_jobs") == expected_foreign_keys
        assert upgraded.get_indexes("conversion_jobs") == expected_indexes
    finally:
        engine.dispose()


class DistributedTemplateProcessor:
    """Return evidence of the exact frozen bytes supplied by composition."""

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
        assert template.id == job.template_version_id
        assert deadline_monotonic is None
        assert not cancelled()
        progress(JobStep.PUBLISHING, 90)
        content = b"used:" + template_content
        manifest = json.dumps(
            {
                "application_version": "0.1.0",
                "chromium_version": "151.0.7922.173",
                "conversion_contract_version": "1",
                "export_filter": "pdf:writer_pdf_Export",
                "font_manifest_sha256": "5" * 64,
                "libreoffice_version": "26.2.5.2",
                "mermaid_version": "11.17.0",
                "output_format": "pdf",
                "output_pdf_bytes": len(content),
                "output_pdf_sha256": hashlib.sha256(content).hexdigest(),
                "pages": [{"height_points": 792, "width_points": 612}],
                "pandoc_reader": "commonmark_x",
                "pandoc_version": "3.10.2",
                "schema_version": 1,
                "source_docx_sha256": hashlib.sha256(content).hexdigest(),
                "template_id": str(template.template_id),
                "template_sha256": template.sha256,
                "template_version": str(template.number),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        return JobProcessResult(content, manifest)


def race_cancel(
    barrier: Barrier,
    repository: SqlJobRepository,
    job_id: UUID,
    owner_id: UUID,
) -> None:
    barrier.wait()
    repository.request_cancel(
        job_id, owner_id, NOW + timedelta(seconds=2), RETENTION_END
    )


def race_recovery(barrier: Barrier, repository: SqlJobRepository) -> None:
    barrier.wait()
    repository.recover_expired_leases(
        NOW + timedelta(seconds=2), RETENTION_END, NOW - timedelta(days=1)
    )


@pytest.mark.integration
@pytest.mark.requires_postgres
def test_postgresql_job_contract_and_skip_locked_claims() -> None:
    engine = create_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"])
    upgrade_database(engine)
    unique = uuid4().hex
    owner = User(uuid4(), "Owner", f"owner-{unique}", "hash:owner", Role.USER)
    other = User(uuid4(), "Other", f"other-{unique}", "hash:other", Role.USER)
    users = SqlUserRepository(engine)
    users.create(owner)
    users.create(other)
    publish_template_pair(engine, owner.id, TEMPLATE_ID, TEMPLATE_VERSION_ID)
    repository = SqlJobRepository(engine)
    try:
        exercise_job_repository_contract(repository, owner.id, other.id)
        while repository.claim(f"drain-{uuid4()}", NOW, LEASE_END) is not None:
            pass
        expected_ids = set()
        for index in range(3):
            queued, _ = repository.create(
                submission(owner.id, created_at=NOW + timedelta(minutes=index))
            )
            repository.activate_source(queued.id, NOW)
            expected_ids.add(queued.id)
        with ThreadPoolExecutor(max_workers=3) as executor:
            claimed = tuple(
                executor.map(
                    lambda worker: repository.claim(worker, NOW, LEASE_END),
                    ("concurrent-1", "concurrent-2", "concurrent-3"),
                )
            )
        claimed_ids = {job.id for job in claimed if job is not None}
        assert claimed_ids == expected_ids

        idempotent_digest = "a" * 64
        with ThreadPoolExecutor(max_workers=8) as executor:
            created = tuple(
                executor.map(
                    repository.create,
                    (
                        submission(owner.id, idempotency_digest=idempotent_digest)
                        for _index in range(8)
                    ),
                )
            )
        assert len({job.id for job, _replayed in created}) == 1
        assert sum(not replayed for _job, replayed in created) == 1

        for index in range(8):
            cancellation_job, _ = repository.create(
                submission(owner.id, created_at=NOW + timedelta(hours=index + 1))
            )
            repository.activate_source(cancellation_job.id, NOW)
            claimed_job = repository.claim(
                f"cancel-recovery-{index}", NOW, NOW + timedelta(seconds=1)
            )
            assert claimed_job is not None and claimed_job.id == cancellation_job.id
            expire_processing_lease(engine, cancellation_job.id)
            barrier = Barrier(2)

            with ThreadPoolExecutor(max_workers=2) as executor:
                cancel_future = executor.submit(
                    race_cancel,
                    barrier,
                    repository,
                    cancellation_job.id,
                    owner.id,
                )
                recovery_future = executor.submit(race_recovery, barrier, repository)
                cancel_future.result()
                recovery_future.result()
            cancelled = repository.get(cancellation_job.id)
            assert cancelled is not None and cancelled.state is JobState.CANCELLED
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(ConversionJobRow).where(
                    ConversionJobRow.owner_id.in_((str(owner.id), str(other.id)))
                )
            )
            connection.execute(
                delete(TemplateRow).where(TemplateRow.id == str(TEMPLATE_ID))
            )
            connection.execute(
                delete(UserRow).where(UserRow.id.in_((str(owner.id), str(other.id))))
            )
        engine.dispose()


@pytest.mark.integration
@pytest.mark.requires_postgres
def test_postgresql_repository_persists_pandoc_default_job() -> None:
    engine = create_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"])
    upgrade_database(engine)
    unique = uuid4().hex
    owner = User(uuid4(), "Owner", f"default-{unique}", "hash:owner", Role.USER)
    SqlUserRepository(engine).create(owner)
    repository = SqlJobRepository(engine)
    try:
        created, replayed = repository.create(
            replace(
                submission(owner.id),
                template_id=None,
                template_version_id=None,
            )
        )

        persisted = repository.get(created.id)
        assert not replayed
        assert persisted is not None
        assert persisted.template_id is None
        assert persisted.template_version_id is None
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(ConversionJobRow).where(
                    ConversionJobRow.owner_id == str(owner.id)
                )
            )
            connection.execute(delete(UserRow).where(UserRow.id == str(owner.id)))


@pytest.mark.integration
@pytest.mark.requires_postgres
@pytest.mark.requires_s3
def test_postgresql_and_s3_lease_recovery_cap() -> None:
    with managed_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"]) as engine:
        upgrade_database(engine)
        owner = User(
            uuid4(), "Owner", f"lease-recovery-{uuid4().hex}", "hash:owner", Role.USER
        )
        SqlUserRepository(engine).create(owner)
        client = boto3.client(
            "s3",
            endpoint_url=os.environ["MARKWEAVE_TEST_S3_ENDPOINT_URL"],
            region_name=os.environ.get("MARKWEAVE_TEST_S3_REGION", "us-east-1"),
            aws_access_key_id=os.environ["MARKWEAVE_TEST_S3_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["MARKWEAVE_TEST_S3_SECRET_ACCESS_KEY"],
        )
        objects = S3ObjectStore(client, os.environ["MARKWEAVE_TEST_S3_BUCKET"])
        try:
            exercise_lease_recovery_cap(engine, objects, owner.id)
        finally:
            objects.close()
            with engine.begin() as connection:
                connection.execute(
                    delete(ConversionJobRow).where(
                        ConversionJobRow.owner_id == str(owner.id)
                    )
                )
                connection.execute(delete(UserRow).where(UserRow.id == str(owner.id)))
        engine.dispose()


@pytest.mark.integration
@pytest.mark.requires_postgres
def test_postgresql_graceful_release_uses_database_leases(tmp_path: Path) -> None:
    with managed_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"]) as engine:
        upgrade_database(engine)
        owner = User(
            uuid4(), "Owner", f"graceful-{uuid4().hex}", "hash:owner", Role.USER
        )
        SqlUserRepository(engine).create(owner)
        try:
            exercise_graceful_release(engine, FilesystemObjectStore(tmp_path), owner.id)
        finally:
            with engine.begin() as connection:
                connection.execute(
                    delete(ConversionJobRow).where(
                        ConversionJobRow.owner_id == str(owner.id)
                    )
                )
                connection.execute(delete(UserRow).where(UserRow.id == str(owner.id)))


@pytest.mark.integration
@pytest.mark.requires_postgres
def test_postgresql_worker_finishes_job_with_long_missing_image_reference(
    tmp_path, mocker
) -> None:
    with managed_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"]) as engine:
        upgrade_database(engine)
        owner = User(
            uuid4(), "Owner", f"missing-image-{uuid4().hex}", "hash:owner", Role.USER
        )
        SqlUserRepository(engine).create(owner)
        repository = SqlJobRepository(engine)
        objects = FilesystemObjectStore(tmp_path)
        source = f"![Chart](reports/{'annual-summary/' * 150}chart.png)".encode()
        queued, _ = JobService(repository, objects, JobServicePolicy(60)).submit(
            JobRequest(
                owner.id,
                source,
                None,
                None,
                JobOutput.DOCX,
                (("md-converter", "0.1.0"),),
                NOW,
            ),
            None,
        )
        worker = build_template_conversion_worker(
            worker_id="missing-image",
            repository=repository,
            objects=objects,
            resolver=mocker.Mock(spec=TemplateService),
            processor=build_production_processor(settings_for(tmp_path), objects),
            clock=lambda: NOW,
            policy=WorkerPolicy(30, 5, 60, 60),
        )

        assert worker.run_once()
        failed = repository.get(queued.id)
        assert failed is not None
        assert failed.state is JobState.FAILED
        assert failed.error_code == ConversionErrorCode.VALIDATION.value
        assert failed.error_message is not None
        assert "Reference: 'reports/annual-summary/" in failed.error_message
        assert "…'. Attach the folder or a ZIP" in failed.error_message
        assert len(failed.error_message) < 1024
        assert not worker.run_once()


@pytest.mark.integration
@pytest.mark.requires_postgres
def test_postgresql_job_progress_survives_template_archival() -> None:
    engine = create_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"])
    upgrade_database(engine)
    unique = uuid4().hex
    owner = User(uuid4(), "Owner", f"archived-{unique}", "hash:owner", Role.USER)
    template_id = uuid4()
    version_id = uuid4()
    SqlUserRepository(engine).create(owner)
    publish_template_pair(engine, owner.id, template_id, version_id)
    repository = SqlJobRepository(engine)
    queued = None
    try:
        queued, replayed = repository.create(
            replace(
                submission(owner.id),
                template_id=template_id,
                template_version_id=version_id,
            )
        )
        assert not replayed
        repository.activate_source(queued.id, NOW)
        claimed = repository.claim(f"archived-{unique}", NOW, LEASE_END)
        assert claimed is not None and claimed.lease_token is not None
        with engine.begin() as connection:
            connection.execute(
                update(TemplateRow)
                .where(TemplateRow.id == str(template_id))
                .values(status="archived")
            )

        assert repository.heartbeat(
            LeaseHeartbeat(
                claimed.id,
                f"archived-{unique}",
                claimed.lease_token,
                NOW + timedelta(seconds=1),
                LEASE_END + timedelta(seconds=1),
                JobStep.RENDERING,
                40,
            )
        )
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(ConversionJobRow).where(
                    ConversionJobRow.owner_id == str(owner.id)
                )
            )
            connection.execute(
                delete(TemplateRow).where(TemplateRow.id == str(template_id))
            )
            connection.execute(delete(UserRow).where(UserRow.id == str(owner.id)))
        engine.dispose()


@pytest.mark.integration
@pytest.mark.requires_postgres
@pytest.mark.requires_s3
def test_distributed_worker_crosses_real_postgresql_and_s3_boundaries(
    request: pytest.FixtureRequest,
) -> None:
    engine = create_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"])
    request.addfinalizer(engine.dispose)
    upgrade_database(engine)
    unique = uuid4().hex
    owner = User(uuid4(), "Owner", f"worker-{unique}", "hash:owner", Role.USER)
    SqlUserRepository(engine).create(owner)
    frozen_content = b"distributed-frozen-template"
    publish_template_pair(
        engine,
        owner.id,
        TEMPLATE_ID,
        TEMPLATE_VERSION_ID,
        sha256=hashlib.sha256(frozen_content).hexdigest(),
        size=len(frozen_content),
    )
    repository = SqlJobRepository(engine)
    client = boto3.client(
        "s3",
        endpoint_url=os.environ["MARKWEAVE_TEST_S3_ENDPOINT_URL"],
        region_name=os.environ.get("MARKWEAVE_TEST_S3_REGION", "us-east-1"),
        aws_access_key_id=os.environ["MARKWEAVE_TEST_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["MARKWEAVE_TEST_S3_SECRET_ACCESS_KEY"],
    )
    objects = S3ObjectStore(client, os.environ["MARKWEAVE_TEST_S3_BUCKET"])
    request.addfinalizer(objects.close)
    template_key = ObjectKey(
        ObjectScope.TEMPLATE_VERSION, owner.id, TEMPLATE_VERSION_ID
    )
    objects.put(template_key, frozen_content)
    resolver = TemplateService(
        catalog=SqlTemplateCatalogRepository(engine),
        selections=SqlTemplateSelectionRepository(engine),
        objects=objects,
        validate_content=lambda data, _declaration: ValidatedTemplate(
            hashlib.sha256(data).hexdigest(), (), (), (), ()
        ),
        recovery_policy=TemplateRecoveryPolicy(60),
    )
    service = JobService(repository, objects, JobServicePolicy(60))
    queued, _ = service.submit(
        JobRequest(
            owner.id,
            b"# Distributed worker",
            TEMPLATE_ID,
            TEMPLATE_VERSION_ID,
            JobOutput.PDF,
            (("md-converter", "0.1.0"),),
            datetime.now(UTC),
        ),
        f"distributed-{unique}",
    )
    source_object_ids = [queued.source_object_id]
    worker = build_template_conversion_worker(
        worker_id=f"distributed-{unique}",
        repository=repository,
        objects=objects,
        resolver=resolver,
        processor=DistributedTemplateProcessor(),
        clock=lambda: datetime.now(UTC),
        policy=WorkerPolicy(1, 0.05, 60, 1),
    )
    try:
        assert worker.run_once()
        finished, content = service.download(
            queued.id, actor_id=owner.id, actor_is_admin=False
        )
        assert finished.state is JobState.SUCCEEDED
        assert content == b"used:" + frozen_content
        manifested, manifest = service.download_manifest(
            queued.id, actor_id=owner.id, actor_is_admin=False
        )
        assert manifested.id == finished.id
        assert (
            json.loads(manifest)["output_pdf_sha256"]
            == hashlib.sha256(content).hexdigest()
        )
        failed_job, _ = service.submit(
            JobRequest(
                owner.id,
                b"# Distributed failure",
                TEMPLATE_ID,
                TEMPLATE_VERSION_ID,
                JobOutput.PDF,
                (("md-converter", "0.1.0"),),
                datetime.now(UTC),
            ),
            f"distributed-failure-{unique}",
        )
        source_object_ids.append(failed_job.source_object_id)
        objects.put(template_key, b"tampered")
        failing_worker = build_template_conversion_worker(
            worker_id=f"distributed-failure-{unique}",
            repository=repository,
            objects=objects,
            resolver=resolver,
            processor=DistributedTemplateProcessor(),
            clock=lambda: datetime.now(UTC),
            policy=WorkerPolicy(1, 0.05, 60, 1),
        )
        assert failing_worker.run_once()
        failed = repository.get(failed_job.id)
        assert failed is not None and failed.state is JobState.FAILED
        assert failed.error_code == ConversionErrorCode.TEMPLATE_INTEGRITY.value
    finally:
        objects.delete(template_key)
        current = repository.get(queued.id)
        for source_object_id in source_object_ids:
            objects.delete(ObjectKey(ObjectScope.UPLOAD, owner.id, source_object_id))
        if current is not None and current.result_object_id is not None:
            objects.delete(
                ObjectKey(ObjectScope.RESULT, owner.id, current.result_object_id)
            )
        if current is not None and current.result_manifest_object_id is not None:
            objects.delete(
                ObjectKey(
                    ObjectScope.RESULT_MANIFEST,
                    owner.id,
                    current.result_manifest_object_id,
                )
            )
        with engine.begin() as connection:
            connection.execute(
                delete(ConversionJobRow).where(
                    ConversionJobRow.owner_id == str(owner.id)
                )
            )
            connection.execute(
                delete(TemplateRow).where(TemplateRow.id == str(TEMPLATE_ID))
            )
            connection.execute(delete(UserRow).where(UserRow.id == str(owner.id)))
