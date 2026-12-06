"""The distributed application shares token state across PostgreSQL clients."""

import os

import pytest
from fastapi.testclient import TestClient

from markweave.app import create_app
from markweave.config import Settings
from tests.integration.auth.test_api_tokens import issue, session
from tests.settings import template_settings


@pytest.mark.integration
@pytest.mark.requires_postgres
@pytest.mark.requires_s3
def test_distributed_api_token_state_is_shared() -> None:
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
        assert primary.get("/api/v1/whoami", headers=authorization).status_code == 429
        assert (
            primary.delete(f"/api/v1/tokens/{created['id']}", headers=admin).status_code
            == 204
        )
        assert peer.get("/api/v1/whoami", headers=authorization).status_code == 401
        audits = peer.get("/api/v1/audit", headers=admin).json()
        assert "api_token_revoke" in {row["operation"] for row in audits}
