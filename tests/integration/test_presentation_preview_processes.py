"""Run presentation previews in real child processes, away from the API process."""

import math
import os
import socket
import time
import zipfile
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from threading import Barrier, Thread
from time import perf_counter
from typing import Any

import anyio
import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from markweave.app import create_app
from markweave.http.routers import presentations as presentation_routes
from markweave.malware import TrustingUploadScanner
from markweave.presentations import preparation, preview
from markweave.presentations.preview import (
    PreviewFailure,
    PreviewLimits,
    PreviewProcesses,
    PreviewWorkerFailed,
    PreviewWorkerUnavailable,
)
from tests.blockquote_corpus import quoted_document
from tests.functional.test_presentation_api import authenticate, settings_for
from tests.unit.conversion.test_archive import LIMITS, archive_bytes
from tests.unit.presentations.test_preview import REQUEST

pytestmark = [pytest.mark.integration, pytest.mark.light_coverage]

# Several seconds of planning CPU, so cancellation always finds it running.
SLOW_SOURCE = quoted_document("technical", 1_000_000)
# Enough planning CPU per preview to overlap unrelated requests, kept small for
# the shared test machine.
CONCURRENT_SOURCE = quoted_document("technical", 300_000)
# Generous bound for an unrelated request while previews run. Measured at under
# 0.1 s on a loaded four-core machine; in-process parsing measured over 1 s.
UNRELATED_REQUEST_BOUND_SECONDS = 2.0
# Far below the address space any real preview needs, so the cap is hit.
MEMORY_CAP_BYTES = 1 << 26
LARGE_REQUEST = replace(
    REQUEST, archive_limits=replace(LIMITS, max_archive_bytes=2_000_000)
)


def _processes(**limits: Any) -> PreviewProcesses:
    return PreviewProcesses(PreviewLimits(**limits))


def _plan(processes: PreviewProcesses, request=REQUEST):
    return anyio.run(processes.plan, request)


def _record_processes(mocker) -> list[Any]:
    started: list[Any] = []
    open_process = preview.open_process

    async def record(*args, **kwargs):
        process = await open_process(*args, **kwargs)
        started.append(process)
        return process

    mocker.patch.object(preview, "open_process", side_effect=record)
    return started


# A child that reads its request, then waits until the API process kills it.
WAIT_FOR_KILL = "import sys, time; sys.stdin.buffer.read(); time.sleep(300)"
# A child that reads its request, then receives a SIGKILL that the API process
# did not send. Nothing here says why, as in production.
KILLED_ELSEWHERE = (
    "import os, signal, sys; sys.stdin.buffer.read(); "
    "os.kill(os.getpid(), signal.SIGKILL)"
)


def _gated_child(gate) -> str:
    """Serve the request for real, but only once ``gate`` exists."""
    return (
        "import io, os, sys, time\n"
        "from markweave.presentations.preview import serve_one\n"
        "request = io.BytesIO(sys.stdin.buffer.read())\n"
        "deadline = time.monotonic() + 60\n"
        f"while not os.path.exists({str(gate)!r}):\n"
        "    if time.monotonic() > deadline:\n"
        "        sys.exit(3)\n"
        "    time.sleep(0.01)\n"
        "serve_one(request, sys.stdout.buffer)\n"
    )


def _substitute_child(mocker, script: str, *, first_only: bool = False) -> list[Any]:
    """Run ``script`` in the real preview child instead of the preview module.

    The child keeps the real interpreter, isolation flags, memory argument,
    pipes, and environment, so the API process treats it like a preview. With
    ``first_only``, later previews run the real preview module.
    """
    started: list[Any] = []
    open_process = preview.open_process

    async def substitute(command, **kwargs):
        if not (first_only and started):
            interpreter, isolated, _module_flag, _module, *arguments = command
            command = [interpreter, isolated, "-c", script, *arguments]
        process = await open_process(command, **kwargs)
        started.append(process)
        return process

    mocker.patch.object(preview, "open_process", side_effect=substitute)
    return started


def test_preview_runs_in_a_separate_process() -> None:
    first = _plan(_processes())
    second = _plan(_processes())

    assert first.titles == ("First", "Second")
    assert first.error is None
    assert first.process_id not in {0, os.getpid()}
    assert second.process_id != first.process_id


def test_preview_process_returns_safe_validation_errors() -> None:
    outcome = _plan(
        _processes(), replace(REQUEST, content=b"---\ntitle: [private\n---\n")
    )

    assert outcome.error is not None
    assert outcome.error.startswith("[yaml_front_matter at ")
    assert "private" not in outcome.error


def test_preview_process_reports_internal_failures_without_detail() -> None:
    broken: Any = None
    with pytest.raises(PreviewWorkerFailed):
        _plan(_processes(), replace(REQUEST, footnote_expansion_max_bytes=broken))


@pytest.mark.parametrize("source", [REQUEST.content, SLOW_SOURCE])
def test_stopped_preview_process_is_unavailable(mocker, source) -> None:
    # The child exits before reading: a small request fits in the pipe, while
    # a large one breaks it.
    mocker.patch.object(preview, "_PREVIEW_PROCESS_MODULE", "markweave.missing")

    with pytest.raises(PreviewWorkerUnavailable) as raised:
        _plan(_processes(), replace(REQUEST, content=source))

    assert raised.value.reason in {PreviewFailure.EXITED, PreviewFailure.BROKEN_PIPE}
    # The traceback is counted, never kept.
    assert raised.value.stderr_bytes > 0
    if raised.value.reason is PreviewFailure.EXITED:
        assert raised.value.exit_code == 1


def test_preview_process_that_cannot_start_is_unavailable(mocker) -> None:
    mocker.patch.object(
        preview, "open_process", side_effect=BlockingIOError("process limit")
    )

    with pytest.raises(PreviewWorkerUnavailable) as raised:
        _plan(_processes())

    assert raised.value.reason is PreviewFailure.START_FAILED


def test_cancelled_preview_kills_its_process(mocker) -> None:
    started = _record_processes(mocker)
    read_bounded = preview._read_bounded
    scopes: list[anyio.CancelScope] = []

    async def cancel_once_running(stream, limit):
        # The child has the request; cancel the caller now.
        scopes[0].cancel()
        return await read_bounded(stream, limit)

    mocker.patch.object(preview, "_read_bounded", side_effect=cancel_once_running)

    async def cancel_running_preview() -> bool:
        with anyio.CancelScope() as scope:
            scopes.append(scope)
            await _processes().plan(replace(LARGE_REQUEST, content=SLOW_SOURCE))
        return scope.cancelled_caught

    assert anyio.run(cancel_running_preview)

    assert len(started) == 1
    assert started[0].returncode is not None
    assert started[0].returncode < 0


def test_preview_processes_respect_the_concurrency_limit(mocker) -> None:
    active = 0
    peak = 0
    read_bounded = preview._read_bounded

    async def count(stream, limit):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            return await read_bounded(stream, limit)
        finally:
            active -= 1

    mocker.patch.object(preview, "_read_bounded", side_effect=count)
    processes = _processes()
    request = replace(LARGE_REQUEST, content=CONCURRENT_SOURCE)

    outcomes = []

    async def plan_three() -> None:
        async def plan_one() -> None:
            outcomes.append(await processes.plan(request))

        async with anyio.create_task_group() as group:
            for _ in range(3):
                group.start_soon(plan_one)

    anyio.run(plan_three)

    assert peak == 1
    assert [outcome.titles for outcome in outcomes] == [("Handover",)] * 3


def test_concurrent_previews_do_not_delay_unrelated_requests(tmp_path, mocker) -> None:
    in_api_process = mocker.spy(preparation, "plan_presentation")
    planned = mocker.spy(PreviewProcesses, "plan")
    count = 3
    ready = Barrier(count + 1, timeout=30)
    with (
        # One user sends every preview here, so only the per-user cap is raised.
        _client(tmp_path, presentation_preview_max_per_user=count) as client,
        ThreadPoolExecutor(max_workers=count) as pool,
    ):
        headers = authenticate(client)

        def submit_preview(_: int) -> int:
            ready.wait()
            return client.post(
                "/api/v1/presentation-plan",
                headers=headers,
                files={"source": ("handover.md", CONCURRENT_SOURCE)},
            ).status_code

        previews = [pool.submit(submit_preview, index) for index in range(count)]
        ready.wait()
        latencies = []
        while not all(future.done() for future in previews):
            started = perf_counter()
            assert client.get("/api/v1/session").status_code == 200
            latencies.append(perf_counter() - started)
        statuses = [future.result() for future in previews]

    assert statuses == [200] * count
    assert latencies
    assert max(latencies) < UNRELATED_REQUEST_BOUND_SECONDS
    in_api_process.assert_not_called()
    process_ids = {outcome.process_id for outcome in planned.spy_return_list}
    assert len(process_ids) == count
    assert os.getpid() not in process_ids


def test_stopped_preview_process_returns_a_retryable_error(tmp_path, mocker) -> None:
    mocker.patch.object(preview, "_PREVIEW_PROCESS_MODULE", "markweave.missing")
    with TestClient(
        create_app(settings_for(tmp_path), scanner=TrustingUploadScanner()),
        base_url="https://testserver",
    ) as client:
        response = client.post(
            "/api/v1/presentation-plan",
            headers=authenticate(client),
            files={"source": ("slides.md", b"# One\n")},
        )

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "1"
    assert response.json()["error"]["code"] == "PRESENTATION_PREVIEW_UNAVAILABLE"


@pytest.fixture
def expired_first_deadline(mocker) -> list[Any]:
    """Expire the first preview's deadline once its child is running.

    Later previews get no deadline, so the outcome never depends on how fast
    the machine is.
    """
    fail_after = preview.fail_after
    read_bounded = preview._read_bounded
    scopes: list[Any] = []

    @contextmanager
    def controlled(_delay: float):
        with fail_after(math.inf) as scope:
            scopes.append(scope)
            yield scope

    async def expire_first(stream, limit):
        if len(scopes) == 1 and scopes[0].deadline == math.inf:
            # The child has the request; its deadline passes now.
            scopes[0].deadline = anyio.current_time()
        return await read_bounded(stream, limit)

    mocker.patch.object(preview, "fail_after", side_effect=controlled)
    mocker.patch.object(preview, "_read_bounded", side_effect=expire_first)
    return scopes


def test_preview_past_its_deadline_is_killed_and_frees_its_slot(
    mocker, expired_first_deadline
) -> None:
    started = _record_processes(mocker)
    processes = _processes()

    async def time_out_then_preview_again():
        with pytest.raises(PreviewWorkerUnavailable) as raised:
            await processes.plan(replace(LARGE_REQUEST, content=SLOW_SOURCE))
        borrowed = processes._current_limiter().borrowed_tokens
        outcome = await processes.plan(REQUEST)
        return raised.value.reason, borrowed, outcome

    reason, borrowed_after_timeout, outcome = anyio.run(time_out_then_preview_again)

    assert reason is PreviewFailure.TIMED_OUT
    # The timed-out child was killed by a signal, not left to finish.
    assert started[0].returncode is not None
    assert started[0].returncode < 0
    # Its slot was released, so the only slot served the next preview.
    assert borrowed_after_timeout == 0
    assert outcome.titles == ("First", "Second")
    assert len(started) == 2
    assert started[1].returncode == 0
    assert len(expired_first_deadline) == 2


def test_queued_preview_times_out_without_a_process_or_a_copy(mocker) -> None:
    started = _record_processes(mocker)
    pickled = mocker.spy(preview.pickle, "dumps")
    processes = _processes(timeout_seconds=0.2)

    async def wait_behind_a_busy_slot():
        held = anyio.Event()
        release = anyio.Event()

        async def hold_the_only_slot() -> None:
            async with processes._current_limiter():
                held.set()
                await release.wait()

        async with anyio.create_task_group() as group:
            group.start_soon(hold_the_only_slot)
            await held.wait()
            with pytest.raises(PreviewWorkerUnavailable) as raised:
                await processes.plan(REQUEST)
            release.set()
        return raised.value.reason

    assert anyio.run(wait_behind_a_busy_slot) is PreviewFailure.TIMED_OUT
    assert started == []
    pickled.assert_not_called()


def test_malformed_preview_output_is_unavailable(mocker) -> None:
    # This module exits successfully without writing an outcome.
    mocker.patch.object(preview, "_PREVIEW_PROCESS_MODULE", "markweave.version")

    with pytest.raises(PreviewWorkerUnavailable) as raised:
        _plan(_processes())

    assert raised.value.reason is PreviewFailure.MALFORMED_OUTPUT


def test_oversized_preview_output_is_refused_and_killed(mocker) -> None:
    started = _record_processes(mocker)
    mocker.patch.object(preview, "_OUTPUT_BASE_BYTES", 16)
    mocker.patch.object(preview, "_OUTPUT_BYTES_PER_SOURCE_BYTE", 0)

    with pytest.raises(PreviewWorkerUnavailable) as raised:
        _plan(_processes())

    assert raised.value.reason is PreviewFailure.OUTPUT_TOO_LARGE
    assert started[0].returncode is not None


# Highly compressible slides: the plan is far larger than the compressed archive.
COMPRESSIBLE_SLIDES = b"# Repeated slide title\n\n" * 2_000
COMPRESSIBLE_ARCHIVE_LIMITS = replace(
    LIMITS, max_compression_ratio=1_000.0, max_markdown_bytes=len(COMPRESSIBLE_SLIDES)
)


def test_archive_preview_output_is_bounded_by_its_markdown_limit(mocker) -> None:
    started = _record_processes(mocker)
    # Small enough that a cap derived from the compressed archive refuses this
    # legitimate plan.
    mocker.patch.object(preview, "_OUTPUT_BASE_BYTES", 1_024)
    archive = archive_bytes(
        [("slides.md", COMPRESSIBLE_SLIDES)], compression=zipfile.ZIP_DEFLATED
    )
    request = replace(
        REQUEST,
        content=archive,
        archive=True,
        archive_limits=COMPRESSIBLE_ARCHIVE_LIMITS,
    )
    plan_bytes = len(
        preview.PreviewOutcome(
            REQUEST.dialect, ("Repeated slide title",) * 2_000
        ).to_json()
    )
    assert plan_bytes > 1_024 + 8 * len(archive)

    outcome = _plan(_processes(), request)

    assert outcome.titles == ("Repeated slide title",) * 2_000
    assert started[0].returncode == 0


def test_unsignalled_sigkill_is_reported_as_killed(mocker) -> None:
    started = _substitute_child(mocker, KILLED_ELSEWHERE)

    with pytest.raises(PreviewWorkerUnavailable) as raised:
        _plan(_processes())

    # Logs can tell this kill from a crash or from the API's own kills.
    assert raised.value.reason is PreviewFailure.KILLED
    assert raised.value.exit_code == -9
    assert started[0].returncode == -9


def test_unexpected_failure_while_reading_kills_the_preview(mocker) -> None:
    started = _substitute_child(mocker, WAIT_FOR_KILL)
    mocker.patch.object(
        preview, "_read_bounded", side_effect=RuntimeError("unexpected")
    )

    with pytest.raises(RuntimeError, match="unexpected"):
        _plan(_processes())

    # The child would have waited five minutes; it was killed instead.
    assert started[0].returncode == -9


def test_preview_over_its_memory_cap_fails_with_memory_error() -> None:
    with pytest.raises(PreviewWorkerFailed) as raised:
        _plan(
            _processes(memory_limit_bytes=MEMORY_CAP_BYTES),
            replace(LARGE_REQUEST, content=SLOW_SOURCE),
        )

    assert raised.value.exception_type == "MemoryError"


def _client(tmp_path, **settings: Any) -> TestClient:
    return TestClient(
        create_app(
            settings_for(tmp_path).model_copy(update=settings),
            scanner=TrustingUploadScanner(),
        ),
        base_url="https://testserver",
    )


def _post_preview(client, headers, source: bytes):
    return client.post(
        "/api/v1/presentation-plan",
        headers=headers,
        files={"source": ("slides.md", source)},
    )


@pytest.mark.usefixtures("expired_first_deadline")
def test_preview_past_its_deadline_returns_a_retryable_error(tmp_path) -> None:
    with _client(tmp_path) as client:
        response = _post_preview(client, authenticate(client), SLOW_SOURCE)

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "1"
    assert response.json()["error"]["code"] == "PRESENTATION_PREVIEW_UNAVAILABLE"


def test_preview_over_its_memory_cap_returns_a_validation_error(
    tmp_path, mocker
) -> None:
    def capped(**limits: Any) -> PreviewLimits:
        return PreviewLimits(**{**limits, "memory_limit_bytes": MEMORY_CAP_BYTES})

    mocker.patch.object(presentation_routes, "PreviewLimits", side_effect=capped)
    with _client(tmp_path) as client:
        response = _post_preview(client, authenticate(client), SLOW_SOURCE)

    assert response.status_code == 422
    message = response.json()["error"]["message"]
    assert "memory" in message
    # The message names the next step and the setting that raises the cap.
    assert "Split the document" in message
    assert "MARKWEAVE_PRESENTATION_PREVIEW_MEMORY_LIMIT_BYTES" in message


def test_unsignalled_sigkill_returns_a_retryable_error(tmp_path, mocker) -> None:
    logged = mocker.spy(preview, "log_event")
    started = _substitute_child(mocker, KILLED_ELSEWHERE)
    with _client(tmp_path) as client:
        response = _post_preview(client, authenticate(client), b"# One\n")

    # A SIGKILL does not prove the document needs too much memory: the same
    # preview may succeed once memory pressure falls, so the client may retry.
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "1"
    assert response.json()["error"]["code"] == "PRESENTATION_PREVIEW_UNAVAILABLE"
    assert started[0].returncode == -9
    assert logged.call_args.kwargs["preview_failure"] == "killed"
    assert logged.call_args.kwargs["exit_code"] == -9


def test_oversized_preview_output_returns_a_validation_error(tmp_path, mocker) -> None:
    mocker.patch.object(preview, "_OUTPUT_BASE_BYTES", 16)
    mocker.patch.object(preview, "_OUTPUT_BYTES_PER_SOURCE_BYTE", 0)
    with _client(tmp_path) as client:
        response = _post_preview(client, authenticate(client), b"# One\n")

    assert response.status_code == 422
    assert "Retry-After" not in response.headers
    assert response.json()["error"] == {
        "code": "CONVERSION_VALIDATION",
        "message": "The presentation outline is too large to preview. "
        "Split the document or reduce its size.",
    }


def test_second_preview_from_one_user_is_refused_while_others_proceed(
    tmp_path, mocker
) -> None:
    gate = tmp_path / "release-first-preview"
    started = _substitute_child(mocker, _gated_child(gate), first_only=True)
    with (
        # A second process slot lets Alice preview while the first one is held.
        _client(tmp_path, presentation_preview_max_processes=2) as client,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        admin = authenticate(client)
        assert (
            client.post(
                "/api/v1/admin/users",
                headers=admin,
                json={"username": "alice", "password": "alice-password"},
            ).status_code
            == 201
        )
        first = pool.submit(_post_preview, client, admin, b"# Held\n")
        try:
            # The first preview's child waits for the gate, so it is still in
            # flight for every request below.
            assert _wait_until(lambda: bool(started), 30)
            refused = _post_preview(client, admin, b"# One\n")
            alice = client.post(
                "/api/v1/login",
                json={"username": "alice", "password": "alice-password"},
            )
            accepted = _post_preview(
                client, {"X-CSRF-Token": alice.json()["csrf_token"]}, b"# One\n"
            )
        finally:
            gate.touch()
        held = first.result()

    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == "1"
    assert refused.json()["error"]["code"] == "PRESENTATION_PREVIEW_USER_LIMIT_EXCEEDED"
    assert accepted.status_code == 200
    assert accepted.json()["titles"] == ["One"]
    assert held.status_code == 200
    assert held.json()["titles"] == ["Held"]
    # The held preview and Alice's preview each ran in their own child.
    assert [process.returncode for process in started] == [0, 0]


@contextmanager
def _running_server(app: FastAPI) -> Generator[tuple[str, int]]:
    """Serve ``app`` with Uvicorn on a loopback port and always stop it."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    try:
        assert server.started
        yield "127.0.0.1", port
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        assert not thread.is_alive()


def _wait_until(condition, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def test_client_disconnect_kills_the_preview_process(tmp_path, mocker) -> None:
    # This child never finishes on its own, so only the disconnect can stop it.
    started = _substitute_child(mocker, WAIT_FOR_KILL, first_only=True)
    app = create_app(settings_for(tmp_path), scanner=TrustingUploadScanner())
    with _running_server(app) as (host, port):
        base_url = f"http://{host}:{port}"
        with httpx.Client(base_url=base_url) as client:
            login = client.post(
                "/api/v1/login",
                headers={"Origin": base_url},
                json={"username": "admin", "password": "test-password"},
            )
            assert login.status_code == 200
            headers = {
                "Cookie": f"md_converter_session={login.cookies['md_converter_session']}",
                "X-CSRF-Token": login.json()["csrf_token"],
            }
            upload = client.build_request(
                "POST",
                "/api/v1/presentation-plan",
                headers=headers,
                files={"source": ("handover.md", b"# Abandoned\n")},
            )
            body = upload.read()
            head = "".join(
                f"{name}: {value}\r\n"
                for name, value in upload.headers.items()
                if name.lower() != "connection"
            )
            with socket.create_connection((host, port), timeout=30) as raw:
                raw.sendall(
                    f"POST /api/v1/presentation-plan HTTP/1.1\r\n{head}\r\n".encode()
                    + body
                )
                assert _wait_until(lambda: bool(started), 30)
            # The client is gone, so the API process kills its preview.
            assert _wait_until(lambda: started[0].returncode is not None, 60)
            assert started[0].returncode < 0

            again = client.post(
                "/api/v1/presentation-plan",
                headers=headers,
                files={"source": ("slides.md", b"# One\n")},
            )
    assert again.status_code == 200
    assert again.json()["titles"] == ["One"]
