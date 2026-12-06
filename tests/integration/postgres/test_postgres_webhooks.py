"""Signed webhooks in the distributed profile over real sockets and PostgreSQL."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from markweave.app import create_app
from markweave.config import Settings
from tests import webhook_contracts as contracts
from tests.settings import template_settings

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_postgres,
    pytest.mark.requires_s3,
]


@pytest.fixture
def address() -> str:
    return contracts.private_host_address()


@pytest.fixture
def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, address: str
) -> Iterator[TestClient]:
    monkeypatch.setenv("MARKWEAVE_MALWARE_SCANNING_MODE", "trusted-upstream")
    settings = Settings(
        **template_settings(),
        initial_admin_username="admin",
        initial_admin_password="admin-" + "password",
        argon2_memory_cost=8,
        argon2_time_cost=1,
        argon2_parallelism=1,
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
        **contracts.webhook_settings(tmp_path, address),
    )
    with TestClient(create_app(settings), base_url="https://testserver") as api:
        contracts.take_over_dispatch(api)
        yield api


def test_endpoint_management(client: TestClient) -> None:
    contracts.endpoint_management_contract(client)


def test_delivery_to_real_receivers(
    client: TestClient, tmp_path: Path, address: str
) -> None:
    contracts.delivery_contract(client, tmp_path, address)


def test_retry_schedule_leases_and_auto_disable(client: TestClient) -> None:
    contracts.retry_and_lease_contract(client)


def test_concurrent_claims_are_exclusive(client: TestClient) -> None:
    contracts.concurrent_claim_contract(client)


def test_sealed_records_bind_key_and_policy(client: TestClient, tmp_path: Path) -> None:
    contracts.key_and_disabled_contract(client, tmp_path)
