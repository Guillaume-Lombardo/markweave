"""Shared webhook contracts run against the SQLite and PostgreSQL profiles.

Each contract drives the assembled application over HTTP, then the outbox,
leasing, and dispatcher against real sockets: a TLS receiver whose certificate
chains to a private CA and a plain-HTTP receiver, both bound to a private,
non-loopback address of this host because loopback is always refused.
"""

from __future__ import annotations

import json
import socket
import ssl
import threading
import time
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID, uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

from markweave.egress.transport import PRIVATE_NETWORKS, tls_context
from markweave.persistence.errors import PersistenceError
from markweave.persistence.schema import (
    UserRow,
    WebhookAuditRow,
    WebhookDeliveryRow,
    WebhookEndpointRow,
)
from markweave.persistence.webhooks import SqlWebhookStore
from markweave.webhooks.delivery import AttemptOutcome, DeliveryError, WebhookSender
from markweave.webhooks.destinations import WebhookDestinationPolicy
from markweave.webhooks.dispatcher import WebhookDispatcher
from markweave.webhooks.models import (
    AUTO_DISABLE_AFTER,
    FAILURE_WINDOW_GAP,
    MAX_ATTEMPTS,
    MAX_MANUAL_BACKLOG,
    MAX_PENDING_AGE,
    RETRY_DELAYS,
    ClaimedDelivery,
    DeliveryState,
)
from markweave.webhooks.secrets import webhook_cipher
from markweave.webhooks.signing import verify
from tests.functional.test_auth_api import csrf, login, session_cookie
from tests.http_client import fastapi_app

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy import Engine

HOOK_HOST = "hooks.test"
USER_PASSWORD = "webhook-user-" + "password"


def private_host_address() -> str:
    """Return a private, non-loopback IPv4 address that this host can bind."""

    for probe in ("10.255.255.254", "172.31.255.254", "192.168.255.254", "8.8.8.8"):
        with suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.connect((probe, 9))
            candidate = udp.getsockname()[0]
            address = ip_address(candidate)
            if not address.is_loopback and any(
                address in network for network in PRIVATE_NETWORKS
            ):
                return candidate
    pytest.fail("Webhook integration tests need a private non-loopback IPv4 address")


def write_key(directory: Path) -> Path:
    path = directory / "webhook.key"
    path.write_text("ab" * 32 + "\n", encoding="ascii")
    path.chmod(0o600)
    return path


def webhook_settings(directory: Path, address: str) -> dict[str, Any]:
    return {
        "webhooks_enabled": True,
        "webhook_secret_key_path": write_key(directory),
        "webhook_allowed_ports": (443, 8443, 8080, *range(1024, 65536)),
        "webhook_private_networks": (f"{address}/32",),
        "webhook_http_networks": (f"{address}/32",),
    }


class ManualClock:
    def __init__(self, now: datetime | None = None) -> None:
        self.current = now or datetime.now(UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current += delta


# Receivers -------------------------------------------------------------------


@dataclass
class Received:
    path: str
    headers: dict[str, str]
    body: bytes


class _ReceiverServer(ThreadingHTTPServer):
    daemon_threads = True
    mode = "ok"
    received: list[Received]
    release: threading.Event


class _Receiver(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        server = cast(_ReceiverServer, self.server)
        length = int(self.headers.get("Content-Length", "0"))
        server.received.append(
            Received(
                self.path,
                {name.lower(): value for name, value in self.headers.items()},
                self.rfile.read(length),
            )
        )
        if server.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "https://example.com/")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif server.mode == "unavailable":
            self._send(503, b"later")
        elif server.mode == "gone":
            self._send(410, b"gone")
        elif server.mode == "invalid_status":
            # Parsable by http.client, but no HTTP status.
            self.send_response(999, "X")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif server.mode == "large":
            self._send(200, b"x" * (1024 * 1024))
        elif server.mode == "slow":
            server.release.wait(10)
            with suppress(OSError):
                self._send(204, b"")
        elif server.mode == "drip":
            # Headers arrive at once; the closing body then trickles in.
            self.send_response(200)
            self.send_header("Content-Length", "1024")
            self.end_headers()
            with suppress(OSError):
                for _ in range(100):
                    if server.release.wait(0.1):
                        break
                    self.wfile.write(b"x")
                    self.wfile.flush()
        else:
            self._send(204, b"")

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with suppress(OSError):
            self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


@dataclass
class Receiver:
    server: _ReceiverServer
    scheme: str
    ca_bundle: bytes = field(default=b"", repr=False)

    @property
    def port(self) -> int:
        return self.server.server_port

    @property
    def received(self) -> list[Received]:
        return self.server.received

    def url(self, target: str = "/hook?token=query-secret") -> str:
        return f"{self.scheme}://{HOOK_HOST}:{self.port}{target}"


def _private_ca(directory: Path) -> tuple[Path, Path, bytes]:
    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Webhook Test CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOOK_HOST)]))
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(HOOK_HOST)]), critical=False
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    certificate = directory / "receiver.pem"
    key = directory / "receiver.key"
    certificate.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return certificate, key, ca.public_bytes(serialization.Encoding.PEM)


@contextmanager
def receiver(directory: Path, address: str, *, secure: bool) -> Generator[Receiver]:
    server = _ReceiverServer((address, 0), _Receiver)
    server.received = []
    server.release = threading.Event()
    ca_bundle = b""
    if secure:
        certificate, key, ca_bundle = _private_ca(directory)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Receiver(server, "https" if secure else "http", ca_bundle)
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()
        thread.join(5)


# Application helpers ----------------------------------------------------------


def session(client: TestClient, username: str = "admin", password: str | None = None):
    payload = login(client, username, password)
    cookie = session_cookie(client)
    client.cookies.clear()
    return {**csrf(payload), "Cookie": f"md_converter_session={cookie}"}


def create_user(client: TestClient, admin: dict[str, str], name: str):
    created = client.post(
        "/api/v1/admin/users",
        headers=admin,
        json={"username": name, "password": USER_PASSWORD},
    )
    assert created.status_code == 201
    return created.json()["id"], session(client, name, USER_PASSWORD)


def take_over_dispatch(client: TestClient) -> None:
    """Stop the lifespan dispatcher so a contract drives every attempt itself."""

    dispatcher = fastapi_app(client).state.components.webhook_dispatcher
    assert dispatcher is not None
    assert dispatcher.running
    dispatcher.stop()
    assert not dispatcher.running


def engine_of(client: TestClient) -> Engine:
    return fastapi_app(client).state.components.owned_engines[0]


def store_of(client: TestClient, clock: ManualClock | None = None) -> SqlWebhookStore:
    store = fastapi_app(client).state.components.webhooks
    assert store is not None
    if clock is None:
        return store
    return SqlWebhookStore(
        engine_of(client),
        store._cipher,
        store.policy,
        clock,
        max_endpoints_per_user=10,
    )


def sender_for(store: SqlWebhookStore, address: str, ca_bundle: bytes, **kwargs):
    return WebhookSender(
        store.policy,
        tls_context(ca_bundle=ca_bundle or None),
        resolver=lambda host, _port: (address,) if host == HOOK_HOST else (),
        **kwargs,
    )


def deliveries(engine: Engine, endpoint_id: str) -> list[WebhookDeliveryRow]:
    with Session(engine) as database:
        return list(
            database.scalars(
                select(WebhookDeliveryRow)
                .where(WebhookDeliveryRow.endpoint_id == endpoint_id)
                .order_by(WebhookDeliveryRow.created_at, WebhookDeliveryRow.id)
            )
        )


def cancel_new_job(client: TestClient, headers: dict[str, str]) -> str:
    submitted = client.post(
        "/api/v1/conversions",
        headers=headers,
        data={"output": "docx"},
        files={"source": ("source.md", b"# Webhook job")},
    )
    assert submitted.status_code == 202, submitted.text
    job_id = submitted.json()["id"]
    cancelled = client.delete(f"/api/v1/conversions/{job_id}", headers=headers)
    assert cancelled.status_code in {200, 202, 204}, cancelled.text
    return job_id


# Contracts --------------------------------------------------------------------


def endpoint_management_contract(client: TestClient) -> None:  # noqa: PLR0915 - one ordered scenario
    """Owner-only management, scopes, secrecy of URLs, rotation, and audit."""

    admin = session(client)
    _, alice = create_user(client, admin, "alice")
    _, bob = create_user(client, admin, "bob")
    url = f"https://{HOOK_HOST}:8443/hook?token=query-secret"

    refused = client.post(
        "/api/v1/webhooks", headers=alice, json={"url": "https://127.0.0.1/x"}
    )
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "WEBHOOK_URL_NOT_ALLOWED"
    assert "127.0.0.1" not in refused.text
    for value in ("ftp://hooks.example.com/", "https://user@hooks.example.com/"):
        response = client.post("/api/v1/webhooks", headers=alice, json={"url": value})
        assert response.status_code == 422
    assert client.post("/api/v1/webhooks", json={"url": url}).status_code == 401

    created = client.post("/api/v1/webhooks", headers=alice, json={"url": url})
    assert created.status_code == 201, created.text
    assert created.headers["Cache-Control"] == "private, no-store"
    endpoint = created.json()
    endpoint_id = endpoint["id"]
    secret = endpoint["secret"]
    assert secret.startswith("whsec_")
    assert endpoint["destination"] == f"https://{HOOK_HOST}:8443"
    assert endpoint["enabled"] is True
    assert endpoint["secret_generation"] == 1
    assert "query-secret" not in created.text

    with Session(engine_of(client)) as database:
        row = database.get(WebhookEndpointRow, endpoint_id)
        assert row is not None
        assert b"query-secret" not in row.url_ciphertext
        assert HOOK_HOST.encode() not in row.url_ciphertext
        assert secret.encode() not in row.secret_ciphertext

    listed = client.get("/api/v1/webhooks", headers=alice).json()
    assert listed["enabled"] is True
    assert [item["id"] for item in listed["endpoints"]] == [endpoint_id]
    assert "secret" not in listed["endpoints"][0]
    assert "query-secret" not in json.dumps(listed)
    path = f"/api/v1/webhooks/{endpoint_id}"
    for other in (bob, admin):
        assert client.get(path, headers=other).status_code == 404
        assert (
            client.patch(path, headers=other, json={"enabled": False}).status_code
            == 404
        )
        assert client.delete(path, headers=other).status_code == 404
        assert client.post(f"{path}/test", headers=other).status_code == 404
        assert client.get("/api/v1/webhooks", headers=other).json()["endpoints"] == []
    assert client.get(path, headers=alice).json()["id"] == endpoint_id

    no_csrf = {"Cookie": alice["Cookie"]}
    assert client.post(f"{path}/rotate-secret", headers=no_csrf).status_code == 403

    rotated = client.post(f"{path}/rotate-secret", headers=alice)
    assert rotated.status_code == 200
    assert rotated.json()["secret"] != secret
    assert rotated.json()["secret_generation"] == 2
    assert rotated.json()["previous_secret_expires_at"] is not None
    again = client.post(f"{path}/rotate-secret", headers=alice)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "WEBHOOK_ROTATION_IN_PROGRESS"
    claimed = store_of(client).claim("contract", limit=10, lease_seconds=60)
    assert claimed == []

    disabled = client.patch(path, headers=alice, json={"enabled": False})
    assert disabled.json()["enabled"] is False
    assert disabled.json()["disabled_reason"] == "owner"
    assert client.post(f"{path}/test", headers=alice).status_code == 409
    enabled = client.patch(path, headers=alice, json={"enabled": True})
    assert enabled.json()["enabled"] is True
    assert enabled.json()["disabled_reason"] is None

    ping = client.post(f"{path}/test", headers=alice)
    assert ping.status_code == 202
    assert ping.json()["event_type"] == "webhook.test"
    assert ping.json()["state"] == "pending"
    history = client.get(f"{path}/deliveries", headers=alice).json()["deliveries"]
    assert [item["id"] for item in history] == [ping.json()["id"]]
    redeliver = f"{path}/deliveries/{ping.json()['id']}/redeliver"
    assert client.post(redeliver, headers=alice).status_code == 409
    assert client.get(f"{path}/deliveries", headers=bob).status_code == 404

    tokens = client.post(
        "/api/v1/tokens",
        headers=alice,
        json={"name": "hooks", "scopes": ["webhooks"]},
    ).json()["token"]
    conversions_only = client.post(
        "/api/v1/tokens",
        headers=alice,
        json={"name": "jobs", "scopes": ["conversions"]},
    ).json()["token"]
    bearer = {"Authorization": f"Bearer {tokens}"}
    assert client.get("/api/v1/webhooks", headers=bearer).status_code == 200
    second = client.post(
        "/api/v1/webhooks",
        headers=bearer,
        json={"url": f"https://{HOOK_HOST}/other"},
    )
    assert second.status_code == 201
    assert (
        client.get(
            "/api/v1/webhooks",
            headers={"Authorization": f"Bearer {conversions_only}"},
        ).status_code
        == 403
    )
    assert (
        client.delete(
            f"/api/v1/webhooks/{second.json()['id']}", headers=bearer
        ).status_code
        == 204
    )
    assert client.delete(path, headers=alice).status_code == 204
    assert client.get(path, headers=alice).status_code == 404
    assert deliveries(engine_of(client), endpoint_id) == []

    operations = [
        row["operation"]
        for row in client.get("/api/v1/audit?limit=100", headers=admin).json()
        if row["target_type"] == "webhook_endpoint"
    ]
    for expected in (
        "webhook_create",
        "webhook_rotate_secret",
        "webhook_disable",
        "webhook_enable",
        "webhook_test",
        "webhook_delete",
    ):
        assert expected in operations
    with Session(engine_of(client)) as database:
        audits = database.scalars(select(WebhookAuditRow)).all()
        assert all(row.owner_id for row in audits)

    for _ in range(9):
        assert (
            client.post(
                "/api/v1/webhooks",
                headers=bob,
                json={"url": f"https://{HOOK_HOST}/{_}"},
            ).status_code
            == 201
        )
    store = store_of(client)
    store._max_endpoints = 9
    limited = client.post(
        "/api/v1/webhooks", headers=bob, json={"url": f"https://{HOOK_HOST}/x"}
    )
    assert limited.status_code == 409
    assert limited.json()["error"]["code"] == "WEBHOOK_LIMIT"


def delivery_contract(  # noqa: PLR0915 - one ordered scenario
    client: TestClient, directory: Path, address: str
) -> None:
    """Outbox from job transitions to a real TLS receiver signed for rotation."""

    admin = session(client)
    _, alice = create_user(client, admin, "alice")
    _, bob = create_user(client, admin, "bob")
    engine = engine_of(client)
    with receiver(directory, address, secure=True) as tls:
        created = client.post(
            "/api/v1/webhooks", headers=alice, json={"url": tls.url()}
        ).json()
        endpoint_id = created["id"]
        old_secret = created["secret"]
        new_secret = client.post(
            f"/api/v1/webhooks/{endpoint_id}/rotate-secret", headers=alice
        ).json()["secret"]

        job_id = cancel_new_job(client, alice)
        cancel_new_job(client, bob)
        rows = deliveries(engine, endpoint_id)
        assert [(row.event_type, row.job_id) for row in rows] == [
            ("conversion.cancelled", job_id)
        ]

        store = store_of(client)
        dispatcher = WebhookDispatcher(
            store,
            sender_for(store, address, tls.ca_bundle),
            concurrency=2,
            poll_seconds=0.05,
            retention=timedelta(days=7),
        )
        assert dispatcher.run_once() == 1
        assert len(tls.received) == 1
        received = tls.received[0]
        assert received.path == "/hook?token=query-secret"
        payload = json.loads(received.body)
        assert payload == {
            "type": "conversion.cancelled",
            "job_id": job_id,
            "kind": "conversion",
            "state": "cancelled",
            "error_code": None,
            "occurred_at": payload["occurred_at"],
        }
        now = int(time.time())
        for secret in (new_secret, old_secret):
            verify(secret, received.headers, received.body, now=now)
        assert len(received.headers["webhook-signature"].split(" ")) == 2
        assert received.headers["webhook-id"] == rows[0].message_id
        assert received.headers["user-agent"] == "Markweave-Webhooks/1"
        delivered = deliveries(engine, endpoint_id)[0]
        assert delivered.state == DeliveryState.SUCCEEDED.value
        assert delivered.attempts == 1
        assert delivered.last_status == 204

        redelivered = client.post(
            f"/api/v1/webhooks/{endpoint_id}/deliveries/{delivered.id}/redeliver",
            headers=alice,
        )
        assert redelivered.status_code == 202
        assert redelivered.json()["message_id"] == delivered.message_id
        assert dispatcher.run_once() == 1
        assert tls.received[1].headers["webhook-id"] == delivered.message_id
        assert tls.received[1].body == received.body

        tls.server.mode = "large"
        client.post(f"/api/v1/webhooks/{endpoint_id}/test", headers=alice)
        assert dispatcher.run_once() == 1
        assert deliveries(engine, endpoint_id)[-1].state == "succeeded"

        tls.server.mode = "redirect"
        client.post(f"/api/v1/webhooks/{endpoint_id}/test", headers=alice)
        assert dispatcher.run_once() == 1
        redirected = deliveries(engine, endpoint_id)[-1]
        assert (redirected.state, redirected.last_error) == ("failed", "redirect")
        assert redirected.attempts == 1

        tls.server.mode = "gone"
        client.post(f"/api/v1/webhooks/{endpoint_id}/test", headers=alice)
        assert dispatcher.run_once() == 1
        gone = deliveries(engine, endpoint_id)[-1]
        assert (gone.state, gone.last_status) == ("failed", 410)

        tls.server.mode = "unavailable"
        client.post(f"/api/v1/webhooks/{endpoint_id}/test", headers=alice)
        assert dispatcher.run_once() == 1
        retried = deliveries(engine, endpoint_id)[-1]
        assert (retried.state, retried.last_status) == ("pending", 503)
        assert retried.last_error == DeliveryError.HTTP_STATUS.value

        tls.server.mode = "slow"
        slow_sender = sender_for(store, address, tls.ca_bundle, timeout_seconds=0.5)
        claimed = store.claim("slow", limit=10, lease_seconds=60)
        assert claimed == []
        client.post(f"/api/v1/webhooks/{endpoint_id}/test", headers=alice)
        (slow,) = store.claim("slow", limit=10, lease_seconds=60)
        started = time.monotonic()
        outcome = slow_sender.send(
            store.policy.parse(slow.url),
            slow.signing_secrets,
            slow.message_id,
            slow.payload,
        )
        assert time.monotonic() - started < 5
        assert outcome == AttemptOutcome(
            False, True, error=DeliveryError.DESTINATION_UNAVAILABLE
        )
        # The endpoint takes its next attempt once this one is recorded.
        assert store.record(slow, outcome) is not None
        tls.server.release.set()

        tls.server.mode = "drip"
        tls.server.release.clear()
        drip_id = client.post(
            f"/api/v1/webhooks/{endpoint_id}/test", headers=alice
        ).json()["id"]
        (drip,) = [
            item
            for item in store.claim("drip", limit=10, lease_seconds=60)
            if item.id == drip_id
        ]
        started = time.monotonic()
        outcome = slow_sender.send(
            store.policy.parse(drip.url),
            drip.signing_secrets,
            drip.message_id,
            drip.payload,
        )
        assert time.monotonic() - started < 3
        assert outcome == AttemptOutcome(
            False, True, error=DeliveryError.DESTINATION_UNAVAILABLE
        )
        tls.server.release.set()

        rebinding = WebhookSender(
            store.policy,
            tls_context(ca_bundle=tls.ca_bundle),
            resolver=lambda _host, _port: ("127.0.0.1",),
        )
        assert rebinding.send(
            store.policy.parse(tls.url()), (new_secret,), "msg_x", b"{}"
        ) == AttemptOutcome(False, False, error=DeliveryError.DESTINATION_NOT_ALLOWED)

        untrusted = WebhookSender(
            store.policy,
            tls_context(),
            resolver=lambda _host, _port: (address,),
        )
        assert untrusted.send(
            store.policy.parse(tls.url()), (new_secret,), "msg_x", b"{}"
        ) == AttemptOutcome(False, True, error=DeliveryError.DESTINATION_UNAVAILABLE)
        assert len(tls.received) == 8

    with receiver(directory, address, secure=False) as plain:
        created = client.post(
            "/api/v1/webhooks", headers=bob, json={"url": plain.url("/plain")}
        )
        assert created.status_code == 201, created.text
        plain_id = created.json()["id"]
        client.post(f"/api/v1/webhooks/{plain_id}/test", headers=bob)
        store = store_of(client)
        dispatcher = WebhookDispatcher(
            store,
            sender_for(store, address, b""),
            concurrency=1,
            poll_seconds=0.05,
            retention=timedelta(days=7),
        )
        dispatcher.start()
        try:
            # Wait for the recorded outcome, not for receipt: the receiver logs
            # the request before it answers, and a stop that interrupts the
            # exchange returns the delivery to the queue by contract.
            deadline = time.monotonic() + 10
            while (
                deliveries(engine, plain_id)[-1].state != "succeeded"
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
        finally:
            dispatcher.stop()
        assert len(plain.received) == 1
        assert json.loads(plain.received[0].body)["type"] == "webhook.test"
        assert deliveries(engine, plain_id)[-1].state == "succeeded"


def retry_and_lease_contract(client: TestClient) -> None:  # noqa: PLR0915 - one ordered scenario
    """Retry schedule, lease fencing and recovery, expiry, auto-disable, purge."""

    admin = session(client)
    _, alice = create_user(client, admin, "alice")
    engine = engine_of(client)
    clock = ManualClock()
    store = store_of(client, clock)
    endpoint_id = client.post(
        "/api/v1/webhooks",
        headers=alice,
        json={"url": f"https://{HOOK_HOST}/retry"},
    ).json()["id"]
    alice_user = fastapi_app(client).state.components.authentication.authenticate(
        alice["Cookie"].split("=", 1)[1]
    )
    store.ping(alice_user, UUID(endpoint_id))

    retry = AttemptOutcome(False, True, error=DeliveryError.DESTINATION_UNAVAILABLE)
    clock.advance(timedelta(seconds=1))
    for attempt, delay in enumerate(RETRY_DELAYS, start=1):
        (claimed,) = store.claim("retry", limit=5, lease_seconds=60)
        assert claimed.attempts == attempt
        assert store.claim("other", limit=5, lease_seconds=60) == []
        recorded = store.record(claimed, retry)
        assert recorded is not None
        assert recorded.state is DeliveryState.PENDING
        assert store.record(claimed, retry) is None
        row = deliveries(engine, endpoint_id)[0]
        assert _utc(row.next_attempt_at) == clock.now() + delay
        clock.advance(delay - timedelta(seconds=1))
        assert store.claim("early", limit=5, lease_seconds=60) == []
        clock.advance(timedelta(seconds=1))
    (final,) = store.claim("retry", limit=5, lease_seconds=60)
    assert final.attempts == MAX_ATTEMPTS
    recorded = store.record(final, retry)
    assert recorded is not None
    assert recorded.state is DeliveryState.FAILED
    total = sum(RETRY_DELAYS, timedelta())
    assert timedelta(hours=20) <= total <= timedelta(hours=26)

    store.ping(alice_user, UUID(endpoint_id))
    (leased,) = store.claim("crashed", limit=5, lease_seconds=30)
    clock.advance(timedelta(seconds=31))
    (recovered,) = store.claim("recovering", limit=5, lease_seconds=30)
    assert recovered.id == leased.id
    assert recovered.attempts == 2
    assert store.record(leased, AttemptOutcome(True, False, status=200)) is None
    store.release(recovered)
    (again,) = store.claim("recovering", limit=5, lease_seconds=30)
    assert again.attempts == 2
    assert store.record(again, AttemptOutcome(True, False, status=200)) is not None

    store.ping(alice_user, UUID(endpoint_id))
    clock.advance(timedelta(days=3, seconds=1))
    assert store.claim("late", limit=5, lease_seconds=30) == []
    expired = deliveries(engine, endpoint_id)[-1]
    assert (expired.state, expired.last_error) == ("discarded", "expired")

    def failing_for_three_days(last_failure: timedelta) -> None:
        with Session(engine) as database, database.begin():
            database.execute(
                update(WebhookEndpointRow)
                .where(WebhookEndpointRow.id == endpoint_id)
                .values(
                    failing_since=clock.now() - AUTO_DISABLE_AFTER,
                    last_failed_at=clock.now() - last_failure,
                )
            )

    # A failure a quiet day after the previous one starts a new window.
    failing_for_three_days(FAILURE_WINDOW_GAP)
    store.ping(alice_user, UUID(endpoint_id))
    (isolated,) = store.claim("isolated", limit=5, lease_seconds=30)
    recorded = store.record(isolated, retry)
    assert recorded is not None and not recorded.auto_disabled
    with Session(engine) as database:
        row = database.get(WebhookEndpointRow, endpoint_id)
        assert row is not None and row.failing_since is not None
        assert _utc(row.failing_since) == clock.now()

    failing_for_three_days(timedelta(hours=1))
    store.ping(alice_user, UUID(endpoint_id))
    (first,) = store.claim("disable", limit=5, lease_seconds=30)
    assert first.id != isolated.id
    recorded = store.record(first, retry)
    assert recorded is not None and recorded.auto_disabled
    endpoint = client.get(f"/api/v1/webhooks/{endpoint_id}", headers=alice).json()
    assert (endpoint["enabled"], endpoint["disabled_reason"]) == (False, "failures")
    clock.advance(timedelta(minutes=10))
    # Each claim discards the next due delivery of a disabled endpoint.
    for _ in range(2):
        assert store.claim("disabled", limit=5, lease_seconds=30) == []
    assert [row.state for row in deliveries(engine, endpoint_id)[-2:]] == [
        "discarded",
        "discarded",
    ]
    assert any(
        row["operation"] == "webhook_auto_disable"
        for row in client.get("/api/v1/audit?limit=100", headers=admin).json()
    )

    clock.advance(timedelta(days=8))
    assert store.purge(retention=timedelta(days=7), limit=500) > 0
    assert deliveries(engine, endpoint_id) == []
    with Session(engine) as database:
        row = database.get(WebhookEndpointRow, endpoint_id)
        assert row is not None
        assert row.previous_secret_ciphertext is None


def concurrent_claim_contract(client: TestClient) -> None:
    """Parallel dispatchers lease every due delivery exactly once."""

    admin = session(client)
    _, alice = create_user(client, admin, "alice")
    store = store_of(client)
    endpoint_ids = [
        client.post(
            "/api/v1/webhooks",
            headers=alice,
            json={"url": f"https://{HOOK_HOST}/concurrent{index}"},
        ).json()["id"]
        for index in range(3)
    ]
    for endpoint_id in endpoint_ids:
        for _ in range(MAX_MANUAL_BACKLOG):
            assert (
                client.post(
                    f"/api/v1/webhooks/{endpoint_id}/test", headers=alice
                ).status_code
                == 202
            )
    # An unanswered backlog caps manual queueing on that endpoint only.
    refused = client.post(f"/api/v1/webhooks/{endpoint_ids[0]}/test", headers=alice)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "WEBHOOK_BACKLOG"
    base = f"/api/v1/webhooks/{endpoint_ids[0]}/deliveries"
    pending = deliveries(engine_of(client), endpoint_ids[0])[0].id
    for delivery_id, status, code in (
        (uuid4(), 404, "WEBHOOK_DELIVERY_NOT_FOUND"),
        (pending, 409, "WEBHOOK_DELIVERY_IN_PROGRESS"),
    ):
        response = client.post(f"{base}/{delivery_id}/redeliver", headers=alice)
        assert (response.status_code, response.json()["error"]["code"]) == (
            status,
            code,
        )
    expected = 3 * MAX_MANUAL_BACKLOG
    barrier = threading.Barrier(4, timeout=10)

    def drain(worker: int) -> list[str]:
        barrier.wait()
        leased: list[str] = []
        while batch := store.claim(f"worker-{worker}", limit=3, lease_seconds=60):
            # An endpoint never has two attempts in flight.
            assert len({item.endpoint_id for item in batch}) == len(batch)
            for item in batch:
                leased.append(item.id)
                assert store.record(item, AttemptOutcome(True, False, status=204))
        return leased

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(drain, range(4)))
    claimed = [identifier for batch in results for identifier in batch]
    assert len(claimed) == expected
    assert len(set(claimed)) == expected
    for endpoint_id in endpoint_ids:
        rows = deliveries(engine_of(client), endpoint_id)
        assert {row.state for row in rows} == {"succeeded"}
        assert {row.attempts for row in rows} == {1}


def _wait_until(condition: Callable[[], bool], seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "condition not reached in time"
        time.sleep(0.05)


def fairness_and_resilience_contract(  # noqa: PLR0915 - one ordered scenario
    client: TestClient, directory: Path, address: str
) -> None:
    """Owners take turns, slow endpoints hold only their slot, and no reply stops
    the dispatcher."""

    admin = session(client)
    users = {name: create_user(client, admin, name)[1] for name in ("a", "b", "c", "d")}
    engine = engine_of(client)
    store = store_of(client)

    def endpoint(owner: str, url: str) -> str:
        created = client.post(
            "/api/v1/webhooks", headers=users[owner], json={"url": url}
        )
        assert created.status_code == 201, created.text
        return created.json()["id"]

    def ping(owner: str, endpoint_id: str) -> str:
        sent = client.post(f"/api/v1/webhooks/{endpoint_id}/test", headers=users[owner])
        assert sent.status_code == 202
        return sent.json()["id"]

    def state(endpoint_id: str, delivery_id: str) -> WebhookDeliveryRow:
        (row,) = [
            row for row in deliveries(engine, endpoint_id) if row.id == delivery_id
        ]
        return row

    # Owners take turns, counting the attempts each already has in flight, and
    # an endpoint never has two attempts in flight.
    owners = {endpoint("a", f"https://{HOOK_HOST}/a{index}"): "a" for index in range(3)}
    owners |= {
        endpoint("b", f"https://{HOOK_HOST}/b{index}"): "b" for index in range(2)
    }
    for endpoint_id, owner in owners.items():
        for _ in range(2 if owner == "a" else 1):
            ping(owner, endpoint_id)
    turns = [
        sorted(
            owners[item.endpoint_id]
            for item in store.claim("fair", limit=2, lease_seconds=60)
        )
        for _ in range(3)
    ]
    assert turns == [["a", "b"], ["a", "b"], ["a"]]
    assert store.claim("fair", limit=2, lease_seconds=60) == []
    for endpoint_id, owner in owners.items():
        removed = client.delete(f"/api/v1/webhooks/{endpoint_id}", headers=users[owner])
        assert removed.status_code == 204

    # With nothing in flight, a single free slot still rotates between owners.
    rotation = {
        endpoint("a", f"https://{HOOK_HOST}/r{index}"): "a" for index in range(3)
    }
    rotation[endpoint("b", f"https://{HOOK_HOST}/r")] = "b"
    for endpoint_id, owner in rotation.items():
        ping(owner, endpoint_id)
    served: list[str] = []
    while claimed := store.claim("single", limit=1, lease_seconds=60):
        (item,) = claimed
        served.append(rotation[item.endpoint_id])
        assert store.record(item, AttemptOutcome(True, False, status=204))
    assert served == ["a", "b", "a", "a"]

    with (
        receiver(directory, address, secure=False) as slow,
        receiver(directory, address, secure=False) as fast,
    ):
        slow.server.mode = "slow"
        fast.server.mode = "invalid_status"
        held = {endpoint("c", slow.url(f"/slow{index}")): [] for index in range(2)}
        for endpoint_id, sent in held.items():
            sent.extend(ping("c", endpoint_id) for _ in range(2))
        quick = endpoint("d", fast.url("/fast"))
        odd = ping("d", quick)
        dispatcher = WebhookDispatcher(
            store,
            sender_for(store, address, b""),
            concurrency=3,
            poll_seconds=0.05,
            retention=timedelta(days=7),
        )
        dispatcher.start()
        try:
            # A reply that is no HTTP status is a retryable unavailable
            # destination, logged without a status, and the loop keeps going.
            _wait_until(lambda: state(quick, odd).last_error is not None)
            retried = state(quick, odd)
            assert (retried.state, retried.attempts) == ("pending", 1)
            assert retried.last_error == "destination_unavailable"
            assert retried.last_status is None
            assert any(
                thread.name == "webhook-dispatcher" and thread.is_alive()
                for thread in threading.enumerate()
            )
            # The other owner's slow endpoints hold their own slots only.
            fast.server.mode = "ok"
            later = ping("d", quick)
            _wait_until(lambda: state(quick, later).state == "succeeded", 5)
            assert not slow.server.release.is_set()
            assert len(slow.received) == len(held)
            slow.server.release.set()
            _wait_until(
                lambda: all(
                    state(endpoint_id, delivery_id).state == "succeeded"
                    for endpoint_id, sent in held.items()
                    for delivery_id in sent
                )
            )
        finally:
            dispatcher.stop()


# Claim hardening (T185) ------------------------------------------------------


def _owner_helpers(client: TestClient, users: dict[str, dict[str, str]]):
    def endpoint(owner: str, target: str, base: str | None = None) -> str:
        url = f"{base}{target}" if base else f"https://{HOOK_HOST}{target}"
        created = client.post(
            "/api/v1/webhooks", headers=users[owner], json={"url": url}
        )
        assert created.status_code == 201, created.text
        return created.json()["id"]

    def ping(owner: str, endpoint_id: str) -> str:
        sent = client.post(f"/api/v1/webhooks/{endpoint_id}/test", headers=users[owner])
        assert sent.status_code == 202, sent.text
        return sent.json()["id"]

    return endpoint, ping


def _captured(engine: Engine, action: Callable[[], object]) -> list[tuple[str, Any]]:
    statements: list[tuple[str, Any]] = []

    def capture(*arguments: Any) -> None:
        statements.append((arguments[2], arguments[3]))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        action()
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    return statements


def _plan(engine: Engine, statement: str, parameters: Any) -> str:
    with engine.connect() as connection:
        if engine.dialect.name == "sqlite":
            rows = connection.exec_driver_sql(
                f"EXPLAIN QUERY PLAN {statement}", parameters
            )
            return " ".join(str(row[-1]) for row in rows)
        # Tiny test tables would otherwise be read sequentially.
        connection.exec_driver_sql("SET enable_seqscan = off")
        rows = connection.exec_driver_sql(f"EXPLAIN {statement}", parameters)
        return " ".join(str(row[0]) for row in rows)


def claim_plan_contract(client: TestClient) -> None:
    """Claims probe one head per endpoint and expiry batches through partial
    indexes, never scanning the whole backlog."""

    admin = session(client)
    users = {name: create_user(client, admin, name)[1] for name in ("a", "b")}
    endpoint, ping = _owner_helpers(client, users)
    engine = engine_of(client)
    store = store_of(client)
    backlog = endpoint("a", "/plan-a")
    for _ in range(MAX_MANUAL_BACKLOG):
        ping("a", backlog)
    ping("b", endpoint("b", "/plan-b"))
    (leased,) = store.claim("plan", limit=1, lease_seconds=60)
    statements = _captured(
        engine, lambda: store.claim("plan", limit=1, lease_seconds=60)
    )
    ranked = [item for item in statements if "row_number" in item[0].lower()]
    assert len(ranked) == 1
    plan = _plan(engine, *ranked[0])
    assert "ix_webhook_deliveries_active" in plan
    assert "ix_webhook_deliveries_leased" in plan
    assert store.record(leased, AttemptOutcome(True, False, status=204))

    maintenance = _captured(
        engine, lambda: store.purge(retention=timedelta(days=7), limit=10)
    )
    expiry = [
        item
        for item in maintenance
        if "webhook_deliveries.state = 'pending'" in item[0]
        and item[0].lstrip().upper().startswith("SELECT")
    ]
    assert len(expiry) == 1
    assert "ix_webhook_deliveries_pending_age" in _plan(engine, *expiry[0])


def discarded_candidates_contract(client: TestClient) -> None:
    """Discarded, expired, and failed candidates take no claim slot."""

    admin = session(client)
    users = {"a": create_user(client, admin, "a")[1]}
    endpoint, ping = _owner_helpers(client, users)
    engine = engine_of(client)
    store = store_of(client)
    stale = endpoint("a", "/stale")
    disabled = endpoint("a", "/disabled")
    live = endpoint("a", "/live")
    for _ in range(3):
        ping("a", stale)
    for _ in range(3):
        ping("a", disabled)
    wanted = ping("a", live)
    old = datetime.now(UTC) - MAX_PENDING_AGE - timedelta(minutes=1)
    with Session(engine) as database, database.begin():
        # The expired delivery and then the disabled endpoint rank first.
        database.execute(
            update(WebhookDeliveryRow)
            .where(WebhookDeliveryRow.endpoint_id == stale)
            .values(created_at=old, next_attempt_at=old)
        )
        database.execute(
            update(WebhookDeliveryRow)
            .where(WebhookDeliveryRow.endpoint_id == disabled)
            .values(next_attempt_at=old + timedelta(seconds=1))
        )
    turned_off = client.patch(
        f"/api/v1/webhooks/{disabled}", headers=users["a"], json={"enabled": False}
    )
    assert turned_off.status_code == 200
    stale_backlog = {row.id for row in deliveries(engine, stale)}
    disabled_backlog = {row.id for row in deliveries(engine, disabled)}
    batch: list[Any] = []
    statements = _captured(
        engine,
        lambda: batch.extend(store.claim("slots", limit=1, lease_seconds=60)),
    )
    (claimed,) = batch
    assert (claimed.endpoint_id, claimed.id) == (live, wanted)
    # The backlog is discarded in one statement, never one parameter per row:
    # at most the ranked head's ID is ever bound.
    for _, parameters in statements:
        values = parameters.values() if isinstance(parameters, dict) else parameters
        assert len(stale_backlog.intersection(values)) <= 1
        assert len(disabled_backlog.intersection(values)) <= 1
    assert len(_backlog_expiry_updates(statements)) == 1
    assert [(row.state, row.last_error) for row in deliveries(engine, stale)] == [
        ("discarded", "expired")
    ] * 3
    # Every due delivery of the disabled endpoint goes in that same claim.
    assert [row.state for row in deliveries(engine, disabled)] == ["discarded"] * 3
    assert store.record(claimed, AttemptOutcome(True, False, status=204))
    assert store.claim("slots", limit=1, lease_seconds=60) == []


def _backlog_expiry_updates(statements: list[tuple[str, Any]]) -> list[str]:
    return [
        sql
        for sql, _ in statements
        if sql.startswith("UPDATE webhook_deliveries SET ") and "created_at <" in sql
    ]


def backlog_room_contract(client: TestClient) -> None:
    """Manual admission discards only expired, due deliveries before counting."""

    admin = session(client)
    users = {"a": create_user(client, admin, "a")[1]}
    endpoint, ping = _owner_helpers(client, users)
    engine = engine_of(client)
    store = store_of(client)
    target = endpoint("a", "/backlog-room")
    held_id = ping("a", target)
    (held,) = store.claim("held", limit=1, lease_seconds=600)
    assert held.id == held_id
    future_id = ping("a", target)
    expired_deliveries = {ping("a", target) for _ in range(MAX_MANUAL_BACKLOG - 2)}
    now = datetime.now(UTC)
    with Session(engine) as database, database.begin():
        database.execute(
            update(WebhookDeliveryRow)
            .where(WebhookDeliveryRow.endpoint_id == target)
            .values(created_at=now - MAX_PENDING_AGE - timedelta(minutes=1))
        )
        database.execute(
            update(WebhookDeliveryRow)
            .where(WebhookDeliveryRow.id == future_id)
            .values(next_attempt_at=now + timedelta(minutes=10))
        )

    statements = _captured(engine, lambda: ping("a", target))
    assert len(_backlog_expiry_updates(statements)) == 1
    rows = {row.id: row for row in deliveries(engine, target)}
    assert rows[held_id].state == "delivering"
    assert rows[future_id].state == "pending"
    for identifier in expired_deliveries:
        row = rows[identifier]
        assert (row.state, row.last_error) == ("discarded", "expired")
        assert row.completed_at is not None
    assert store.record(held, AttemptOutcome(True, False, status=204))


def recreated_endpoint_fairness_contract(client: TestClient) -> None:
    """Deleting and recreating an endpoint never moves its owner forward."""

    admin = session(client)
    users = {name: create_user(client, admin, name)[1] for name in ("a", "b")}
    endpoint, ping = _owner_helpers(client, users)
    store = store_of(client)
    owners = {endpoint("b", "/b"): "b", endpoint("a", "/a"): "a"}
    for endpoint_id, owner in owners.items():
        ping(owner, endpoint_id)
    served: list[str] = []
    while claimed := store.claim("turns", limit=1, lease_seconds=60):
        (item,) = claimed
        served.append(owners[item.endpoint_id])
        assert store.record(item, AttemptOutcome(True, False, status=204))
    # Never-leased endpoints count as served when created: the oldest goes first.
    assert served == ["b", "a"]
    # Owner "a" was served last; a fresh endpoint must not put it ahead of "b".
    (first,) = [key for key, owner in owners.items() if owner == "a"]
    removed = client.delete(f"/api/v1/webhooks/{first}", headers=users["a"])
    assert removed.status_code == 204
    recreated = endpoint("a", "/a-again")
    ping("a", recreated)
    (b_endpoint,) = [key for key, owner in owners.items() if owner == "b"]
    ping("b", b_endpoint)
    (item,) = store.claim("turns", limit=1, lease_seconds=60)
    assert item.endpoint_id == b_endpoint
    assert store.record(item, AttemptOutcome(True, False, status=204))
    (item,) = store.claim("turns", limit=1, lease_seconds=60)
    assert item.endpoint_id == recreated


def expiry_batch_contract(client: TestClient) -> None:
    """Maintenance discards expired deliveries in bounded batches and never one
    a dispatcher holds."""

    admin = session(client)
    users = {"a": create_user(client, admin, "a")[1]}
    endpoint, ping = _owner_helpers(client, users)
    engine = engine_of(client)
    store = store_of(client)
    target = endpoint("a", "/expiring")
    for _ in range(3):
        ping("a", target)
    (held,) = store.claim("held", limit=1, lease_seconds=600)
    old = datetime.now(UTC) - MAX_PENDING_AGE - timedelta(minutes=1)
    with Session(engine) as database, database.begin():
        database.execute(
            update(WebhookDeliveryRow)
            .where(WebhookDeliveryRow.endpoint_id == target)
            .values(created_at=old)
        )

    def states() -> list[tuple[str, str | None]]:
        return sorted((row.state, row.last_error) for row in deliveries(engine, target))

    store.purge(retention=timedelta(days=7), limit=1)
    assert states() == [
        ("delivering", None),
        ("discarded", "expired"),
        ("pending", None),
    ]
    store.purge(retention=timedelta(days=7), limit=10)
    assert states() == [
        ("delivering", None),
        ("discarded", "expired"),
        ("discarded", "expired"),
    ]
    # The leased delivery stays with its dispatcher, which still records it.
    assert store.record(held, AttemptOutcome(True, False, status=204))


class _FailingPurgeStore(SqlWebhookStore):
    def purge(self, *, retention: timedelta, limit: int) -> int:
        raise PersistenceError


class _StallingStore(SqlWebhookStore):
    """Claims, then stalls past the lease before the attempt may start."""

    def __init__(self, *arguments: Any, now: list[float], **options: Any) -> None:
        super().__init__(*arguments, **options)
        self._now = now

    def claim(
        self, worker_id: str, *, limit: int, lease_seconds: float
    ) -> list[ClaimedDelivery]:
        claimed = super().claim(worker_id, limit=limit, lease_seconds=lease_seconds)
        self._now[0] += lease_seconds
        return claimed


def dispatcher_lease_contract(
    client: TestClient, directory: Path, address: str
) -> None:
    """A failed purge never blocks claims, an attempt past its lease deadline is
    handed back unsent, and stopping releases attempts still queued."""

    admin = session(client)
    users = {"a": create_user(client, admin, "a")[1]}
    endpoint, ping = _owner_helpers(client, users)
    engine = engine_of(client)
    store = store_of(client)
    sealed = (engine, store._cipher, store.policy, store._clock)
    with receiver(directory, address, secure=False) as plain:
        target = endpoint("a", "/lease", plain.url(""))
        sender = sender_for(store, address, b"")

        def dispatcher(over: SqlWebhookStore, **options: Any) -> WebhookDispatcher:
            return WebhookDispatcher(
                over,
                sender,
                concurrency=1,
                poll_seconds=0.05,
                retention=timedelta(days=7),
                **options,
            )

        first = ping("a", target)
        failing = _FailingPurgeStore(*sealed, max_endpoints_per_user=10)
        assert dispatcher(failing).run_once() == 1
        assert len(plain.received) == 1
        assert _delivery_state(engine, target, first) == ("succeeded", 1)

        late = ping("a", target)
        now = [1_000.0]
        stalling = _StallingStore(*sealed, now=now, max_endpoints_per_user=10)
        assert dispatcher(stalling, monotonic=lambda: now[0]).run_once() == 1
        assert len(plain.received) == 1
        # Handed back without consuming the attempt, then sent normally.
        assert _delivery_state(engine, target, late) == ("pending", 0)
        assert dispatcher(store).run_once() == 1
        assert len(plain.received) == 2
        assert _delivery_state(engine, target, late) == ("succeeded", 1)

        queued = ping("a", target)
        stopping = dispatcher(store)
        executor = ThreadPoolExecutor(max_workers=1)
        stopping._executor = executor
        gate = threading.Event()
        executor.submit(gate.wait, 10)
        assert len(stopping._fill(set())) == 1
        assert _delivery_state(engine, target, queued) == ("delivering", 1)
        stopper = threading.Thread(target=stopping.stop)
        stopper.start()
        try:
            _wait_until(
                lambda: _delivery_state(engine, target, queued) == ("pending", 0)
            )
        finally:
            gate.set()
            stopper.join(10)
        assert not stopper.is_alive()
        assert len(plain.received) == 2


def stop_during_exchange_contract(
    client: TestClient, directory: Path, address: str
) -> None:
    """A stop that interrupts an exchange hands the attempt back, unconsumed and
    unleased, and the next dispatcher delivers it under the same message ID."""

    admin = session(client)
    users = {"a": create_user(client, admin, "a")[1]}
    endpoint, ping = _owner_helpers(client, users)
    engine = engine_of(client)
    store = store_of(client)

    def dispatcher(sender: WebhookSender) -> WebhookDispatcher:
        return WebhookDispatcher(
            store,
            sender,
            concurrency=1,
            poll_seconds=0.05,
            retention=timedelta(days=7),
        )

    for secure in (False, True):
        with receiver(directory, address, secure=secure) as blocked:
            target = endpoint("a", f"/stop-{blocked.scheme}", blocked.url(""))
            sender = sender_for(store, address, blocked.ca_bundle)
            delivery_id = ping("a", target)
            blocked.server.mode = "slow"
            interrupted = dispatcher(sender)
            interrupted.start()
            try:
                # The receiver holds its response until released, so the
                # attempt is in flight once the request has arrived.
                _wait_until(lambda: len(blocked.received) == 1)
                assert _delivery_state(engine, target, delivery_id) == (
                    "delivering",
                    1,
                )
            finally:
                started = time.monotonic()
                interrupted.stop()
            # The stop cancels the exchange instead of waiting out the receiver.
            assert time.monotonic() - started < 5
            assert not blocked.server.release.is_set()
            (row,) = [
                row for row in deliveries(engine, target) if row.id == delivery_id
            ]
            assert (row.state, row.attempts) == ("pending", 0)
            assert (row.lease_owner, row.lease_token, row.lease_expires_at) == (
                None,
                None,
                None,
            )
            message_id = row.message_id

            blocked.server.mode = "ok"
            blocked.server.release.set()
            resumed = dispatcher(sender)
            resumed.start()
            try:
                _wait_until(
                    partial(_is_state, engine, target, delivery_id, ("succeeded", 1))
                )
            finally:
                resumed.stop()
            assert len(blocked.received) == 2
            assert [item.headers["webhook-id"] for item in blocked.received] == [
                message_id,
                message_id,
            ]


def _is_state(
    engine: Engine, endpoint_id: str, delivery_id: str, expected: tuple[str, int]
) -> bool:
    return _delivery_state(engine, endpoint_id, delivery_id) == expected


def _delivery_state(engine: Engine, endpoint_id: str, delivery_id: str):
    (row,) = [row for row in deliveries(engine, endpoint_id) if row.id == delivery_id]
    return row.state, row.attempts


def key_and_disabled_contract(client: TestClient, directory: Path) -> None:
    """Sealed records stay bound to the key and endpoint."""

    admin = session(client)
    alice_id, alice = create_user(client, admin, "alice")
    endpoint_id = client.post(
        "/api/v1/webhooks",
        headers=alice,
        json={"url": f"https://{HOOK_HOST}/key"},
    ).json()["id"]
    other_key = directory / "other.key"
    other_key.write_text("cd" * 32, encoding="ascii")
    other_key.chmod(0o600)
    client.post(f"/api/v1/webhooks/{endpoint_id}/test", headers=alice)
    store = store_of(client)
    wrong = SqlWebhookStore(
        engine_of(client),
        webhook_cipher(other_key),
        store.policy,
        ManualClock(),
        max_endpoints_per_user=10,
    )
    assert wrong.claim("wrong-key", limit=5, lease_seconds=30) == []
    row = deliveries(engine_of(client), endpoint_id)[0]
    assert (row.state, row.last_error) == ("pending", "endpoint_unavailable")
    tightened = SqlWebhookStore(
        engine_of(client),
        store._cipher,
        WebhookDestinationPolicy(allowed_hosts=("hooks.example.com",)),
        ManualClock(datetime.now(UTC) + timedelta(minutes=1)),
        max_endpoints_per_user=10,
    )
    assert tightened.claim("narrowed", limit=5, lease_seconds=30) == []
    row = deliveries(engine_of(client), endpoint_id)[0]
    assert (row.state, row.last_error) == ("failed", "destination_not_allowed")
    listed = client.get("/api/v1/webhooks", headers=alice).json()["endpoints"]
    assert listed[0]["destination"] == f"https://{HOOK_HOST}"

    # An owner forced to change password, as after a compromise, receives nothing.
    client.post(f"/api/v1/webhooks/{endpoint_id}/test", headers=alice)
    with Session(engine_of(client)) as database, database.begin():
        database.execute(
            update(UserRow)
            .where(UserRow.id == alice_id)
            .values(password_change_required=True)
        )
    assert store.claim("reset", limit=5, lease_seconds=30) == []
    assert deliveries(engine_of(client), endpoint_id)[-1].state == "discarded"


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
