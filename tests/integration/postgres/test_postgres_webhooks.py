"""Signed webhooks in the distributed profile over real sockets and PostgreSQL."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from markweave.app import create_app
from markweave.config import Settings
from markweave.persistence.schema import WebhookEndpointRow
from markweave.persistence.webhook_outbox import enqueue_conversion_events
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


def test_endpoint_delete_waits_for_an_open_outbox_write(client: TestClient) -> None:
    admin = contracts.session(client)
    owner_id, alice = contracts.create_user(client, admin, "alice")
    endpoint_id = client.post(
        "/api/v1/webhooks",
        headers=alice,
        json={"url": f"https://{contracts.HOOK_HOST}/race"},
    ).json()["id"]
    engine = contracts.engine_of(client)
    deleted = threading.Event()

    def delete() -> None:
        response = client.delete(f"/api/v1/webhooks/{endpoint_id}", headers=alice)
        assert response.status_code == 204
        deleted.set()

    worker = threading.Thread(target=delete)
    with Session(engine) as database, database.begin():
        transition = (str(uuid4()), owner_id, "cancelled", None)
        assert enqueue_conversion_events(database, (transition,), datetime.now(UTC))
        worker.start()
        # The job transition holds the endpoint until it commits.
        assert not deleted.wait(1)
    worker.join(10)
    assert deleted.is_set()
    assert contracts.deliveries(engine, endpoint_id) == []


def test_locked_endpoints_are_replaced_by_the_next_candidate(
    client: TestClient,
) -> None:
    admin = contracts.session(client)
    _, alice = contracts.create_user(client, admin, "alice")
    endpoint_ids = [
        client.post(
            "/api/v1/webhooks",
            headers=alice,
            json={"url": f"https://{contracts.HOOK_HOST}/locked{index}"},
        ).json()["id"]
        for index in range(6)
    ]
    for endpoint_id in endpoint_ids:
        sent = client.post(f"/api/v1/webhooks/{endpoint_id}/test", headers=alice)
        assert sent.status_code == 202
    store = contracts.store_of(client)
    with Session(contracts.engine_of(client)) as database, database.begin():
        # Outcomes being recorded hold every endpoint but the last-ranked one.
        database.execute(
            select(WebhookEndpointRow.id)
            .where(WebhookEndpointRow.id.in_(endpoint_ids[:-1]))
            .with_for_update(key_share=True)
        )
        (claimed,) = store.claim("next", limit=1, lease_seconds=60)
    assert claimed.endpoint_id == endpoint_ids[-1]
