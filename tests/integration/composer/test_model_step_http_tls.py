"""Real HTTP, SQL, and private HTTPS cancellation preserves pending review state."""

import os
import ssl
from collections.abc import Generator, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_network
from pathlib import Path
from queue import Queue
from threading import Event, Thread
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from pytest_mock import MockerFixture
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from markweave.app import AppComponents, create_app
from markweave.auth.memory import MemoryReadinessProbe
from markweave.auth.models import Role, User
from markweave.auth.service import AuthenticationService
from markweave.composer import egress as composer_egress
from markweave.composer.connections import (
    AllowedDestination,
    ConnectionActor,
    ConnectionPolicy,
    ConnectionService,
    ConnectionState,
)
from markweave.composer.drafts import ComposerDraft
from markweave.composer.egress import ConnectionEgress
from markweave.composer.secrets import SecretCipher
from markweave.config import Settings
from markweave.http import composer_step_runner
from markweave.http.composer_step_runner import ComposerStepRunner
from markweave.observability import OperationalMetrics
from markweave.persistence.composer import (
    ComposerModelStep,
    SqlComposerModelStepRepository,
    SqlComposerRepository,
    SqlConnectionRepository,
)
from markweave.persistence.migrations import upgrade_database
from markweave.persistence.schema import (
    ComposerConnectionGrantRow,
    ComposerConnectionRow,
    ComposerCredentialRow,
    ComposerProposalRow,
    UserRow,
)
from markweave.persistence.sql import create_database_engine
from markweave.storage import FilesystemObjectStore
from tests.integration.postgres.test_postgres_composer_foundations import _store
from tests.settings import template_settings

pytestmark = pytest.mark.integration
_EVENT_TIMEOUT = 10
_CSRF_HEADERS = {"X-CSRF-Token": "csrf"}


class _Provider(ThreadingHTTPServer):
    entered: Event
    release: Event


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        provider = cast(_Provider, self.server)
        entered, release = provider.entered, provider.release
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        entered.set()
        release.wait()
        body = b'{"choices":[{"message":{"content":"Pending review"}}]}'
        with suppress(OSError):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


def _certificate(tmp_path: Path) -> tuple[Path, Path, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "provider.crt", tmp_path / "provider.key"
    cert = certificate.public_bytes(serialization.Encoding.PEM)
    cert_path.write_bytes(cert)
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path, cert


@pytest.fixture
def provider(tmp_path: Path) -> Iterator[tuple[_Provider, bytes]]:
    cert_path, key_path, cert = _certificate(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server = _Provider(("127.0.0.1", 0), _Handler)
    server.entered, server.release = Event(), Event()
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, cert
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@dataclass(frozen=True)
class _StepHarness:
    client: TestClient
    draft: ComposerDraft
    engine: Engine
    drafts: SqlComposerRepository
    connection_id: UUID
    endpoint: str
    egress: ConnectionEgress
    service: ConnectionService
    runner: ComposerStepRunner
    worker_outcomes: Queue[str]

    @property
    def path(self) -> str:
        return f"/api/v1/composer/drafts/{self.draft.id}/model-steps"

    def start_step(self, idempotency_key: str, *, etag: str) -> UUID:
        response = self.client.post(
            self.path,
            json={
                "connection_id": str(self.connection_id),
                "approved_endpoint": self.endpoint,
                "approved_model": "model-1",
                "content": "Explicitly approved text",
                "max_output_tokens": 2,
            },
            headers={
                **_CSRF_HEADERS,
                "If-Match": etag,
                "Idempotency-Key": idempotency_key,
            },
        )
        assert response.status_code == 202, response.text
        return UUID(response.json()["id"])

    def assert_status(self, step_id: UUID, state: str) -> dict:
        response = self.client.get(f"{self.path}/{step_id}")
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] == state, result
        return result

    def proposal_ids(self) -> list[str]:
        with Session(self.engine) as database:
            return list(
                database.scalars(
                    select(ComposerProposalRow.id).where(
                        ComposerProposalRow.draft_id == str(self.draft.id)
                    )
                )
            )


@pytest.fixture(
    params=[
        pytest.param("standalone", marks=pytest.mark.light_coverage),
        pytest.param(
            "distributed",
            marks=[pytest.mark.requires_postgres, pytest.mark.requires_s3],
        ),
    ],
)
def step_harness(
    tmp_path: Path,
    provider: tuple[_Provider, bytes],
    mocker: MockerFixture,
    request: pytest.FixtureRequest,
) -> Iterator[_StepHarness]:
    server, cert = provider
    if request.param == "distributed":
        engine = create_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"])
        objects = _store()
    else:
        engine = create_database_engine(
            f"sqlite+pysqlite:///{tmp_path / 'metadata.sqlite3'}"
        )
        objects = FilesystemObjectStore(tmp_path)
    upgrade_database(engine)
    owner_id, connection_id = uuid4(), uuid4()
    username = str(owner_id)
    endpoint = f"https://localhost:{server.server_port}/v1"
    cipher = SecretCipher(b"s" * 32)
    with Session(engine) as database, database.begin():
        database.add(
            UserRow(
                id=str(owner_id),
                username=username,
                normalized_username=username,
                password_hash="hash",  # noqa: S106 - isolated fixture
                role="user",
                active=True,
                auth_version=0,
                password_change_required=False,
            )
        )
        database.flush()
        database.add(
            ComposerConnectionRow(
                id=str(connection_id),
                scope="instance",
                owner_id=None,
                identity_mode="shared",
                name="Private TLS",
                endpoint=endpoint,
                selected_model="model-1",
                permitted_models='["model-1"]',
                enabled=True,
                version=1,
                generation=1,
                outage=False,
            )
        )
        database.flush()
        database.add(
            ComposerConnectionGrantRow(
                connection_id=str(connection_id), user_id=str(owner_id)
            )
        )
        database.add(
            ComposerCredentialRow(
                id=str(uuid4()),
                connection_id=str(connection_id),
                user_id=None,
                api_key=cipher.seal(connection_id, "api_key", b"private-key"),
                client_certificate=None,
                client_private_key=None,
                ca_bundle=cipher.seal(connection_id, "ca_bundle", cert),
                outage=False,
            )
        )
    drafts = SqlComposerRepository(engine, objects)
    draft = drafts.create_draft_with_source(
        owner_id,
        b"source",
        "scanner-approved",
        title="Draft",
        content="original",
        media_type="text/markdown",
    )
    policy = ConnectionPolicy(
        destinations=frozenset({AllowedDestination("localhost", server.server_port)}),
        allowed_networks=(ip_network("127.0.0.0/8"),),
        maximum_request_bytes=1024,
        maximum_response_bytes=1024,
        maximum_models=10,
        maximum_model_name_length=100,
        maximum_credential_bytes=4096,
        maximum_output_tokens=8,
        maximum_concurrent_calls=1,
        maximum_allowed_users=10,
        # A missing transport cancellation must fail the event wait before
        # the provider deadline can end the request on its own.
        timeout_seconds=30,
    )
    connections = SqlConnectionRepository(engine, maximum_allowed_users=10)
    egress = ConnectionEgress(policy, lambda _host, _port: ("127.0.0.1",))
    service = ConnectionService(connections, cipher, egress, policy)
    steps = SqlComposerModelStepRepository(engine)
    worker_outcomes: Queue[str] = Queue()
    metrics = OperationalMetrics()
    mocker.patch.object(
        metrics,
        "record_composer_model_step_duration",
        side_effect=lambda outcome, _duration: worker_outcomes.put(outcome),
    )
    runner = ComposerStepRunner(
        steps, service, maximum_active=1, lease=timedelta(seconds=40), metrics=metrics
    )
    owner = User(owner_id, username, username, "hash", Role.USER)
    authentication = mocker.Mock(spec=AuthenticationService)
    authentication.bootstrap_admin.return_value = owner
    authentication.authenticate.return_value = owner
    settings = Settings(
        **template_settings(),
        initial_admin_username="owner",
        initial_admin_password="owner-" + "password",
        storage_profile="standalone",
        standalone_data_directory=str(tmp_path),
        conversion_upload_max_bytes=1_000_000,
        conversion_request_max_bytes=1_100_000,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3600,
        composer_http_request_max_bytes=4096,
        composer_maximum_request_bytes=1024,
        composer_maximum_output_tokens=8,
    )
    app = create_app(
        settings,
        components=AppComponents(
            authentication=authentication,
            readiness=MemoryReadinessProbe(),
            object_store=objects,
            jobs=mocker.Mock(),
            composer_store=drafts,
            composer_connection_repository=connections,
            composer_connections=service,
            composer_model_step_repository=steps,
            composer_steps=runner,
        ),
    )
    client = TestClient(app, base_url="https://testserver")
    cancelled_reply = server.release
    with client:
        try:
            yield _StepHarness(
                client,
                draft,
                engine,
                drafts,
                connection_id,
                endpoint,
                egress,
                service,
                runner,
                worker_outcomes,
            )
        finally:
            cancelled_reply.set()
            server.release.set()
            runner.close()


def _slot_is_free(egress: ConnectionEgress) -> bool:
    if not egress._slots.acquire(blocking=False):
        return False
    egress._slots.release()
    return True


@contextmanager
def _hold_egress_slot(mocker: MockerFixture) -> Generator[Event]:
    release_slot, gate_expired = Event(), Event()
    exchange = composer_egress._exchange

    def hold_slot(*args: Any, **kwargs: Any) -> bytes:
        try:
            return exchange(*args, **kwargs)
        finally:
            # Keep the permit after the real TLS exchange observes cancellation.
            if not release_slot.wait(_EVENT_TIMEOUT):
                gate_expired.set()

    patch = mocker.patch.object(composer_egress, "_exchange", side_effect=hold_slot)
    try:
        yield release_slot
    finally:
        release_slot.set()
        mocker.stop(patch)
        assert not gate_expired.is_set(), "The test's egress release gate expired"


def test_http_cancel_reaches_sql_and_private_tls_without_late_proposal(
    step_harness: _StepHarness, provider: tuple[_Provider, bytes], mocker: MockerFixture
) -> None:
    server, _ = provider
    runner = step_harness.runner
    cancel = runner.cancel

    def assert_released_on_return(
        owner_id: UUID, draft_id: UUID, step_id: UUID
    ) -> ComposerModelStep:
        step = cancel(owner_id, draft_id, step_id)
        assert _slot_is_free(step_harness.egress), (
            "cancel() returned with the slot held"
        )
        return step

    mocker.patch.object(runner, "cancel", side_effect=assert_released_on_return)
    with _hold_egress_slot(mocker) as release_slot:
        step_id = step_harness.start_step(
            "cancelled-call", etag=step_harness.draft.etag
        )
        assert server.entered.wait(_EVENT_TIMEOUT)
        egress_done = runner._active[step_id].egress_done
        wait_for_release = egress_done.wait

        def release_when_delete_waits(_timeout: float) -> bool:
            # Use the test deadline for worker scheduling. The 503 case checks the HTTP bound.
            release_slot.set()
            return wait_for_release(_EVENT_TIMEOUT)

        mocker.patch.object(egress_done, "wait", side_effect=release_when_delete_waits)
        cancelled = step_harness.client.delete(
            f"{step_harness.path}/{step_id}", headers=_CSRF_HEADERS
        )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["proposal_id"] is None

    # Keep the cancelled reply held while the next call uses the sole slot.
    cancelled_reply = server.release
    server.release = Event()
    server.release.set()
    next_id = step_harness.start_step("next-call", etag=step_harness.draft.etag)
    assert sorted(
        step_harness.worker_outcomes.get(timeout=_EVENT_TIMEOUT) for _ in range(2)
    ) == ["cancelled", "completed"]
    cancelled_reply.set()
    completed = step_harness.assert_status(next_id, "completed")
    assert completed["proposal_id"] is not None
    assert step_harness.assert_status(step_id, "cancelled")["proposal_id"] is None
    assert step_harness.proposal_ids() == [completed["proposal_id"]]
    _assert_capacity_after_admission(step_harness, server, completed["proposal_id"])


def _assert_capacity_after_admission(
    step_harness: _StepHarness, server: _Provider, proposal_id: str
) -> None:
    server.entered, server.release = Event(), Event()
    draft = step_harness.draft
    actor = ConnectionActor(draft.owner_id, is_admin=False, can_manage_personal=False)
    test_errors: list[Exception] = []

    def occupying_connection_test() -> None:
        try:
            step_harness.service.test(
                actor, step_harness.connection_id, model="model-1"
            )
        except Exception as error:
            test_errors.append(error)

    occupying = Thread(target=occupying_connection_test)
    occupying.start()
    try:
        assert server.entered.wait(_EVENT_TIMEOUT)
        admitted_id = step_harness.start_step(
            "capacity-after-admission",
            etag=step_harness.drafts.get_draft(draft.owner_id, draft.id).etag,
        )
        assert step_harness.worker_outcomes.get(timeout=_EVENT_TIMEOUT) == "failed"
        exhausted = step_harness.assert_status(admitted_id, "failed")
        assert exhausted["error_code"] == "capacity_exhausted"
        assert exhausted["proposal_id"] is None
        assert step_harness.service.availability(actor).state is ConnectionState.READY
        assert step_harness.proposal_ids() == [proposal_id]
    finally:
        server.release.set()
        occupying.join(timeout=_EVENT_TIMEOUT)
    assert not occupying.is_alive()
    assert test_errors == []


def test_http_cancel_returns_503_until_egress_slot_is_free(
    step_harness: _StepHarness, provider: tuple[_Provider, bytes], mocker: MockerFixture
) -> None:
    server, _ = provider
    with _hold_egress_slot(mocker) as release_slot:
        step_id = step_harness.start_step(
            "blocked-release", etag=step_harness.draft.etag
        )
        assert server.entered.wait(_EVENT_TIMEOUT)
        egress_done = step_harness.runner._active[step_id].egress_done
        wait_for_release = mocker.spy(egress_done, "wait")
        step_path = f"{step_harness.path}/{step_id}"
        unavailable = step_harness.client.delete(step_path, headers=_CSRF_HEADERS)
        assert unavailable.status_code == 503, unavailable.text
        timeout = composer_step_runner._CANCELLATION_EGRESS_WAIT_SECONDS
        assert timeout > 0, "DELETE must wait before returning 503"
        wait_for_release.assert_called_once_with(timeout)
        assert wait_for_release.spy_return is False
        assert unavailable.json()["error"]["code"] == "COMPOSER_SERVICE_UNAVAILABLE"
        assert unavailable.headers["Retry-After"] == "1"
        assert not _slot_is_free(step_harness.egress)
        assert step_harness.assert_status(step_id, "cancelled")["proposal_id"] is None
        release_slot.set()
        assert step_harness.worker_outcomes.get(timeout=_EVENT_TIMEOUT) == "cancelled"

    retried = step_harness.client.delete(step_path, headers=_CSRF_HEADERS)
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "cancelled"
    assert retried.json()["proposal_id"] is None
    assert _slot_is_free(step_harness.egress)
    assert step_harness.proposal_ids() == []
