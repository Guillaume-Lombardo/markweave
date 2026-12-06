"""Real external-worker process shutdown while PostgreSQL stops answering.

T149: a worker whose database connection attempt hangs used to wait for the
psycopg 130-second connect default before it could observe SIGTERM, so
``podman stop`` escalated to SIGKILL. The worker now bounds connection
establishment and must exit cleanly within the documented shutdown bound.
"""

from __future__ import annotations

import os
import selectors
import signal
import socket
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from time import monotonic, sleep

import pytest
from sqlalchemy.engine import make_url

from tests.settings import template_settings

CONNECT_TIMEOUT_SECONDS = 3
METRICS_REQUEST_TIMEOUT_SECONDS = 1.0
# Documented bound: one bounded connection attempt, then the metrics listener
# stop budget (observation cancellation plus listener join).
SHUTDOWN_BOUND_SECONDS = (
    CONNECT_TIMEOUT_SECONDS + 2 * METRICS_REQUEST_TIMEOUT_SECONDS + 1.0
)
# Interpreter exit after the worker loop and runtime close.
EXIT_SLACK_SECONDS = 1.0
# Diagnostic wait only: lets a slow exit be measured instead of killed.
DIAGNOSTIC_WAIT_SECONDS = 30.0
STARTUP_TIMEOUT_SECONDS = 60.0


class SilenceableTcpProxy:
    """Forward TCP to PostgreSQL until told to drop links and stop answering."""

    def __init__(self, upstream: tuple[str, int]) -> None:
        self._upstream = upstream
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._lock = threading.Lock()
        self._links: list[socket.socket] = []
        self._held: list[socket.socket] = []
        self._silent = threading.Event()
        self._closed = threading.Event()
        self._threads: list[threading.Thread] = []
        self._accept_thread = threading.Thread(
            target=self._accept, name="t149-proxy-accept", daemon=True
        )
        self._accept_thread.start()

    @property
    def port(self) -> int:
        return int(self._listener.getsockname()[1])

    @property
    def held_connections(self) -> int:
        with self._lock:
            return len(self._held)

    def silence(self) -> None:
        """Simulate an unreachable server: drop links, then never answer."""
        self._silent.set()
        with self._lock:
            links, self._links = self._links, []
        for link in links:
            with suppress(OSError):
                link.shutdown(socket.SHUT_RDWR)
            link.close()

    def close(self) -> None:
        self._closed.set()
        self.silence()
        # Closing alone does not wake a blocked accept() on Linux.
        with suppress(OSError):
            self._listener.shutdown(socket.SHUT_RDWR)
        self._listener.close()
        with self._lock:
            held, self._held = self._held, []
        for connection in held:
            connection.close()
        self._accept_thread.join(5)
        for thread in self._threads:
            thread.join(5)

    def _accept(self) -> None:
        while not self._closed.is_set():
            try:
                client, _address = self._listener.accept()
            except OSError:
                return
            if self._silent.is_set():
                with self._lock:
                    self._held.append(client)
                continue
            try:
                upstream = socket.create_connection(self._upstream, timeout=5)
            except OSError:
                client.close()
                continue
            with self._lock:
                self._links.extend((client, upstream))
            thread = threading.Thread(
                target=self._pump,
                args=(client, upstream),
                name="t149-proxy-pump",
                daemon=True,
            )
            self._threads.append(thread)
            thread.start()

    def _pump(self, client: socket.socket, upstream: socket.socket) -> None:
        peers = {client: upstream, upstream: client}
        with selectors.DefaultSelector() as selector:
            for endpoint in peers:
                selector.register(endpoint, selectors.EVENT_READ)
            try:
                while not self._silent.is_set():
                    for key, _events in selector.select(timeout=0.1):
                        source = key.fileobj
                        assert isinstance(source, socket.socket)
                        data = source.recv(65_536)
                        if not data:
                            return
                        peers[source].sendall(data)
            except OSError:
                return
            finally:
                for endpoint in peers:
                    endpoint.close()


@pytest.fixture
def postgres_proxy() -> Iterator[SilenceableTcpProxy]:
    url = make_url(os.environ["MARKWEAVE_TEST_POSTGRES_URL"])
    proxy = SilenceableTcpProxy((url.host or "127.0.0.1", url.port or 5432))
    try:
        yield proxy
    finally:
        proxy.close()


def _free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        return int(probe.getsockname()[1])


def _worker_environment(proxy_port: int, metrics_port: int) -> dict[str, str]:
    database_url = make_url(os.environ["MARKWEAVE_TEST_POSTGRES_URL"]).set(
        host="127.0.0.1", port=proxy_port
    )
    values = {
        **template_settings(
            worker_idle_poll_seconds=0.05,
            worker_error_backoff_seconds=0.1,
            worker_heartbeat_seconds=1.0,
            worker_lease_seconds=6.0,
            worker_cleanup_interval_seconds=1.0,
            conversion_font_manifest_path=str(
                Path("toolchain/document-engines/fonts/manifest.json").resolve()
            ),
        ),
        "initial_admin_username": "admin",
        "initial_admin_password": "admin-" + "password",
        "storage_profile": "distributed",
        "distributed_database_url": database_url.render_as_string(hide_password=False),
        "s3_bucket": os.environ["MARKWEAVE_TEST_S3_BUCKET"],
        "s3_endpoint_url": os.environ["MARKWEAVE_TEST_S3_ENDPOINT_URL"],
        "s3_region": os.environ["MARKWEAVE_TEST_S3_REGION"],
        "s3_access_key_id": os.environ["MARKWEAVE_TEST_S3_ACCESS_KEY_ID"],
        "s3_secret_access_key": os.environ["MARKWEAVE_TEST_S3_SECRET_ACCESS_KEY"],
        "conversion_upload_max_bytes": 1_000_000,
        "conversion_request_max_bytes": 1_100_000,
        "conversion_retry_after_seconds": 1,
        "job_result_retention_seconds": 3_600,
        "worker_metrics_port": metrics_port,
        "worker_metrics_request_timeout_seconds": METRICS_REQUEST_TIMEOUT_SECONDS,
        "database_connect_timeout_seconds": CONNECT_TIMEOUT_SECONDS,
    }
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("MARKWEAVE_", "MD_CONVERTER_"))
    }
    environment.update(
        {f"MARKWEAVE_{name.upper()}": str(value) for name, value in values.items()}
    )
    return environment


def _wait_for_metrics(worker: subprocess.Popen[bytes], port: int) -> None:
    deadline = monotonic() + STARTUP_TIMEOUT_SECONDS
    while monotonic() < deadline:
        if worker.poll() is not None:
            pytest.fail(f"worker exited during start-up with {worker.returncode}")
        with (
            suppress(OSError, urllib.error.URLError),
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/metrics", timeout=2
            ) as response,
        ):
            if response.status == 200:
                return
        sleep(0.1)
    pytest.fail("worker metrics listener did not start")


def _wait_for_held_connection(proxy: SilenceableTcpProxy) -> None:
    deadline = monotonic() + 10
    while proxy.held_connections == 0:
        if monotonic() >= deadline:
            pytest.fail("worker never retried its database connection")
        sleep(0.05)


@pytest.mark.integration
@pytest.mark.requires_postgres
@pytest.mark.requires_s3
@pytest.mark.requires_linux
def test_worker_blocked_on_unanswered_database_connect_exits_on_sigterm(
    postgres_proxy: SilenceableTcpProxy,
    tmp_path: Path,
) -> None:
    metrics_port = _free_port()
    log_path = tmp_path / "worker.log"
    with log_path.open("wb") as log:
        worker = subprocess.Popen(
            [sys.executable, "-m", "markweave.runtime", "external-worker"],
            env=_worker_environment(postgres_proxy.port, metrics_port),
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    try:
        _wait_for_metrics(worker, metrics_port)
        # Drop live sessions as a PostgreSQL restart does, then leave the next
        # connection attempt unanswered as an unreachable server does.
        postgres_proxy.silence()
        _wait_for_held_connection(postgres_proxy)
        # The worker is now inside a pending database connection attempt.
        sleep(0.5)
        assert worker.poll() is None

        started = monotonic()
        worker.send_signal(signal.SIGTERM)
        try:
            worker.wait(timeout=DIAGNOSTIC_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            pytest.fail(
                "worker ignored SIGTERM while its database connection attempt "
                f"was pending for more than {DIAGNOSTIC_WAIT_SECONDS:.0f} s"
            )
        elapsed = monotonic() - started
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait()

    output = log_path.read_text(errors="replace")
    assert worker.returncode == 0, output[-4_000:]
    assert elapsed <= SHUTDOWN_BOUND_SECONDS + EXIT_SLACK_SECONDS, (
        f"worker exited {elapsed:.2f} s after SIGTERM; "
        f"documented bound is {SHUTDOWN_BOUND_SECONDS:.0f} s"
    )
    assert "Traceback" not in output
