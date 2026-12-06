"""The distributed application shares token state across PostgreSQL clients."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from markweave.app import create_app
from markweave.config import Settings
from markweave.persistence import api_tokens as token_persistence
from tests.integration.auth.test_api_tokens import issue, session
from tests.settings import template_settings


@pytest.mark.integration
@pytest.mark.requires_postgres
@pytest.mark.requires_s3
def test_distributed_api_token_state_is_shared(mocker) -> None:
    settings = Settings(
        **template_settings(),
        initial_admin_username="admin",
        initial_admin_password="admin-" + "password",
        argon2_memory_cost=8,
        argon2_time_cost=1,
        storage_profile="distributed",
        distributed_database_url=os.environ["MARKWEAVE_TEST_POSTGRES_URL"],
        s3_bucket=os.environ["MARKWEAVE_TEST_S3_BUCKET"],
        s3_endpoint_url=os.environ["MARKWEAVE_TEST_S3_ENDPOINT_URL"],
        s3_region=os.environ["MARKWEAVE_TEST_S3_REGION"],
        s3_access_key_id=os.environ["MARKWEAVE_TEST_S3_ACCESS_KEY_ID"],
        s3_secret_access_key=os.environ["MARKWEAVE_TEST_S3_SECRET_ACCESS_KEY"],
        conversion_upload_max_bytes=1_000_000,
        conversion_request_max_bytes=1_100_000,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3_600,
        api_token_requests_per_minute=1,
    )
    with (
        TestClient(create_app(settings), base_url="https://testserver") as primary,
        TestClient(create_app(settings), base_url="https://testserver") as peer,
    ):
        admin = session(primary)
        created, authorization = issue(primary, admin)
        assert peer.get("/api/v1/whoami", headers=authorization).status_code == 200
        simultaneous = Barrier(2, timeout=10)
        original_audit = token_persistence.add_token_audit

        def write_together(*args, **kwargs):
            simultaneous.wait()
            return original_audit(*args, **kwargs)

        audit = mocker.patch.object(
            token_persistence,
            "add_token_audit",
            side_effect=write_together,
        )
        with ThreadPoolExecutor(max_workers=2) as requests:
            responses = list(
                requests.map(
                    lambda client: client.get("/api/v1/whoami", headers=authorization),
                    (primary, peer),
                )
            )
            assert [response.status_code for response in responses] == [429, 429]
            assert audit.call_count == 2
        mocker.stop(audit)

        assert primary.get("/api/v1/whoami", headers=authorization).status_code == 429
        assert (
            primary.delete(f"/api/v1/tokens/{created['id']}", headers=admin).status_code
            == 204
        )
        assert peer.get("/api/v1/whoami", headers=authorization).status_code == 401
        audits = peer.get("/api/v1/audit", headers=admin).json()
        assert "api_token_revoke" in {row["operation"] for row in audits}
        assert sum(row.get("status") == 429 for row in audits) == 1
