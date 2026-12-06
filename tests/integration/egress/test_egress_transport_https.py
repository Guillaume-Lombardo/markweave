"""Shared pinned transport against a real local TLS server over real sockets."""

from __future__ import annotations

import ssl
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import ip_network
from pathlib import Path
from typing import cast

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from pytest_mock import MockerFixture

from markweave.egress.transport import (
    EgressCancelledError,
    EgressPolicyError,
    EgressResponseError,
    EgressUnavailableError,
    PinnedAddress,
    PinnedRequest,
    exchange,
    resolve_pinned,
    tls_context,
)

pytestmark = [pytest.mark.integration, pytest.mark.light_coverage]
LOOPBACK = (ip_network("127.0.0.0/8"),)
LIMIT = 64
# Reserved by RFC 6761: the system resolver can never answer for this name.
UNRESOLVABLE = "hooks.invalid"


class HookServer(HTTPServer):
    mode = "ok"
    requests: list[tuple[str, str, dict[str, str], bytes]]
    delayed_started: threading.Event
    release_delayed: threading.Event


class HookHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        server = cast(HookServer, self.server)
        length = int(self.headers.get("Content-Length", "0"))
        server.requests.append(
            (
                self.command,
                self.path,
                {name.lower(): value for name, value in self.headers.items()},
                self.rfile.read(length),
            )
        )
        if server.mode == "redirect":
            self.send_response(307)
            self.send_header("Location", "https://127.0.0.1:1/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if server.mode == "error":
            self._send(b"retry later", status=503)
            return
        if server.mode == "oversize":
            self._send(b"x" * (LIMIT + 1))
            return
        if server.mode == "huge_length":
            self.send_response(200)
            self.send_header("Content-Length", "9" * 400)
            self.end_headers()
            return
        if server.mode == "no_length_oversize":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"x" * 5000)
            return
        if server.mode == "delayed":
            server.delayed_started.set()
            server.release_delayed.wait(timeout=3)
            with suppress(OSError):
                self._send(b"late")
            return
        self._send(b"accepted")

    def _send(self, body: bytes, *, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


@dataclass
class Hook:
    server: HookServer
    ca_bundle: bytes
    client_certificate: bytes
    client_private_key: bytes

    @property
    def port(self) -> int:
        return self.server.server_port


def _certificate(root: Path) -> tuple[Path, Path, bytes, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.DNSName(UNRESOLVABLE)]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage(
                [ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_pem = certificate.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    cert_path = root / "server.crt"
    key_path = root / "server.key"
    cert_path.write_bytes(cert_pem)
    key_path.write_bytes(key_pem)
    return cert_path, key_path, cert_pem, key_pem


def _serve(tmp_path: Path, *, require_client_certificate: bool) -> Iterator[Hook]:
    cert_path, key_path, cert_pem, key_pem = _certificate(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    if require_client_certificate:
        context.verify_mode = ssl.CERT_REQUIRED
        context.load_verify_locations(cadata=cert_pem.decode("ascii"))
    server = HookServer(("127.0.0.1", 0), HookHandler)
    server.requests = []
    server.delayed_started = threading.Event()
    server.release_delayed = threading.Event()
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Hook(server, cert_pem, cert_pem, key_pem)
    finally:
        server.release_delayed.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def hook(tmp_path: Path) -> Iterator[Hook]:
    yield from _serve(tmp_path, require_client_certificate=False)


def _pin(
    port: int, names: Sequence[str] = ("127.0.0.1",), host: str = "localhost"
) -> PinnedAddress:
    return resolve_pinned(
        host,
        port,
        resolver=lambda _host, _port: names,
        slots=threading.BoundedSemaphore(1),
        allowed_networks=LOOPBACK,
        timeout=2,
    )


def _send(
    hook: Hook,
    *,
    accepted: frozenset[int] | None = frozenset({200}),
    timeout: float = 2,
    cancel_event: threading.Event | None = None,
    context: ssl.SSLContext | None = None,
) -> tuple[int, bytes]:
    response = exchange(
        PinnedRequest(
            host="localhost",
            port=hook.port,
            address=_pin(hook.port),
            method="POST",
            path="/hooks/job?attempt=1",
            body=b'{"type":"job.completed"}',
            headers={"Content-Type": "application/json", "Connection": "keep-alive"},
            maximum_response_bytes=LIMIT,
            timeout_seconds=timeout,
            accepted_statuses=accepted,
            cancel_event=cancel_event,
        ),
        context or tls_context(ca_bundle=hook.ca_bundle),
    )
    return response.status, response.body


def test_primary_path_delivers_to_pinned_address_with_verified_tls(
    hook: Hook,
) -> None:
    assert _send(hook) == (200, b"accepted")
    [(method, path, headers, body)] = hook.server.requests
    assert (method, path, body) == (
        "POST",
        "/hooks/job?attempt=1",
        b'{"type":"job.completed"}',
    )
    assert headers["host"] == f"localhost:{hook.port}"
    assert headers["connection"] == "close"
    assert headers["content-type"] == "application/json"


def test_rebinding_after_resolution_cannot_move_the_connection(hook: Hook) -> None:
    answers = iter([["127.0.0.1"], ["10.0.0.1"]])
    address = resolve_pinned(
        UNRESOLVABLE,
        hook.port,
        resolver=lambda _host, _port: next(answers),
        slots=threading.BoundedSemaphore(1),
        allowed_networks=LOOPBACK,
        timeout=2,
    )
    response = exchange(
        PinnedRequest(
            host=UNRESOLVABLE,
            port=hook.port,
            address=address,
            method="POST",
            path="/",
            body=b"",
            headers={},
            maximum_response_bytes=LIMIT,
            timeout_seconds=2,
            accepted_statuses=frozenset({200}),
        ),
        tls_context(ca_bundle=hook.ca_bundle),
    )
    assert response.status == 200
    [(_, _, headers, _)] = hook.server.requests
    assert headers["host"] == f"{UNRESOLVABLE}:{hook.port}"


def test_refused_address_never_reaches_the_server(hook: Hook) -> None:
    with pytest.raises(EgressPolicyError):
        resolve_pinned(
            "localhost",
            hook.port,
            resolver=lambda _host, _port: ("127.0.0.1",),
            slots=threading.BoundedSemaphore(1),
            allowed_networks=(ip_network("203.0.113.0/24"),),
            timeout=2,
        )
    assert hook.server.requests == []


def test_redirect_is_refused_and_not_followed(hook: Hook) -> None:
    hook.server.mode = "redirect"
    for accepted in (frozenset({200}), None):
        with pytest.raises(EgressResponseError, match="Redirect is not allowed"):
            _send(hook, accepted=accepted)
    assert len(hook.server.requests) == 2


def test_status_policy_is_caller_defined(hook: Hook) -> None:
    hook.server.mode = "error"
    with pytest.raises(EgressUnavailableError, match=r"^Destination is unavailable$"):
        _send(hook)
    assert _send(hook, accepted=None) == (503, b"retry later")


@pytest.mark.parametrize("mode", ["oversize", "huge_length", "no_length_oversize"])
def test_response_size_is_bounded(hook: Hook, mode: str) -> None:
    hook.server.mode = mode
    with pytest.raises(EgressResponseError, match="exceeds its configured limit"):
        _send(hook)


def test_untrusted_certificate_is_a_safe_unavailable_error(hook: Hook) -> None:
    with pytest.raises(EgressUnavailableError) as error:
        _send(hook, context=tls_context())
    assert str(error.value) == "Destination is unavailable"
    assert error.value.__cause__ is None
    assert hook.server.requests == []


def test_certificate_must_match_the_requested_host(hook: Hook) -> None:
    context = tls_context(ca_bundle=hook.ca_bundle)
    with pytest.raises(EgressUnavailableError):
        exchange(
            PinnedRequest(
                host="other.example",
                port=hook.port,
                address=_pin(hook.port, host="other.example"),
                method="POST",
                path="/",
                body=b"",
                headers={},
                maximum_response_bytes=LIMIT,
                timeout_seconds=2,
                accepted_statuses=None,
            ),
            context,
        )


def test_slow_destination_times_out(hook: Hook) -> None:
    hook.server.mode = "delayed"
    started = time.monotonic()
    with pytest.raises(EgressUnavailableError):
        _send(hook, timeout=0.2)
    assert time.monotonic() - started < 2


def test_response_completed_after_the_deadline_is_discarded(
    hook: Hook, mocker: MockerFixture
) -> None:
    real = time.monotonic
    calls = 0

    def clock() -> float:
        nonlocal calls
        calls += 1
        return real() + (0 if calls == 1 else 60)

    context = tls_context(ca_bundle=hook.ca_bundle)
    address = _pin(hook.port)
    mocker.patch("markweave.egress.transport.time.monotonic", side_effect=clock)
    with pytest.raises(EgressUnavailableError, match=r"^Destination timed out$"):
        exchange(
            PinnedRequest(
                host="localhost",
                port=hook.port,
                address=address,
                method="POST",
                path="/",
                body=b"",
                headers={},
                maximum_response_bytes=LIMIT,
                timeout_seconds=2,
                accepted_statuses=frozenset({200}),
            ),
            context,
        )
    assert len(hook.server.requests) == 1


def test_cancellation_aborts_an_in_flight_request(hook: Hook) -> None:
    hook.server.mode = "delayed"
    cancelled = threading.Event()
    outcome: list[BaseException] = []

    def call() -> None:
        try:
            _send(hook, cancel_event=cancelled)
        except BaseException as error:
            outcome.append(error)

    worker = threading.Thread(target=call)
    worker.start()
    try:
        assert hook.server.delayed_started.wait(timeout=2)
        cancelled.set()
        worker.join(timeout=1)
        assert not worker.is_alive()
        assert isinstance(outcome[0], EgressCancelledError)
    finally:
        hook.server.release_delayed.set()
        worker.join(timeout=2)


@pytest.mark.requires_linux
def test_client_certificate_is_presented_in_memory(tmp_path: Path) -> None:
    for mtls in _serve(tmp_path, require_client_certificate=True):
        with pytest.raises(EgressUnavailableError):
            _send(mtls)
        context = tls_context(
            ca_bundle=mtls.ca_bundle,
            client_certificate=mtls.client_certificate,
            client_private_key=mtls.client_private_key,
        )
        assert _send(mtls, context=context) == (200, b"accepted")
