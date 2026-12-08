"""Signed webhooks in the standalone profile over real sockets and SQLite."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from markweave.app import create_app
from markweave.config import Settings
from tests import webhook_contracts as contracts
from tests.settings import template_settings

pytestmark = [pytest.mark.integration, pytest.mark.light_coverage]


@pytest.fixture
def address() -> str:
    return contracts.private_host_address()


@pytest.fixture
def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, address: str
) -> Iterator[TestClient]:
    monkeypatch.setenv("MARKWEAVE_MALWARE_SCANNING_MODE", "trusted-upstream")
    data = tmp_path / "data"
    data.mkdir()
    settings = Settings(
        **template_settings(),
        initial_admin_username="admin",
        initial_admin_password="admin-" + "password",
        argon2_memory_cost=8,
        argon2_time_cost=1,
        argon2_parallelism=1,
        storage_profile="standalone",
        standalone_data_directory=data,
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


def test_dispatch_is_fair_and_survives_any_reply(
    client: TestClient, tmp_path: Path, address: str
) -> None:
    contracts.fairness_and_resilience_contract(client, tmp_path, address)


def test_claims_read_bounded_heads_through_partial_indexes(client: TestClient) -> None:
    contracts.claim_plan_contract(client)


def test_discarded_candidates_take_no_slot(client: TestClient) -> None:
    contracts.discarded_candidates_contract(client)


def test_expired_due_deliveries_free_backlog_room(client: TestClient) -> None:
    contracts.backlog_room_contract(client)


def test_recreated_endpoints_keep_their_turn(client: TestClient) -> None:
    contracts.recreated_endpoint_fairness_contract(client)


def test_expired_deliveries_are_discarded_in_batches(client: TestClient) -> None:
    contracts.expiry_batch_contract(client)


def test_dispatcher_honours_leases_and_survives_maintenance(
    client: TestClient, tmp_path: Path, address: str
) -> None:
    contracts.dispatcher_lease_contract(client, tmp_path, address)


def test_stop_during_an_exchange_returns_the_attempt(
    client: TestClient, tmp_path: Path, address: str
) -> None:
    contracts.stop_during_exchange_contract(client, tmp_path, address)


def test_sealed_records_bind_key_and_policy(client: TestClient, tmp_path: Path) -> None:
    contracts.key_and_disabled_contract(client, tmp_path)
