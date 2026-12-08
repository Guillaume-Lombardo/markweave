"""Run presentation previews in real child processes, away from the API process."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from time import perf_counter
from typing import Any

import anyio
import pytest
from fastapi.testclient import TestClient

from markweave.app import create_app
from markweave.malware import TrustingUploadScanner
from markweave.presentations import preparation, preview
from markweave.presentations.preview import (
    PreviewProcesses,
    PreviewWorkerFailed,
    PreviewWorkerUnavailable,
)
from tests.blockquote_corpus import quoted_document
from tests.functional.test_presentation_api import authenticate, settings_for
from tests.unit.conversion.test_archive import LIMITS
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
LARGE_REQUEST = replace(
    REQUEST, archive_limits=replace(LIMITS, max_archive_bytes=2_000_000)
)


def _plan(processes: PreviewProcesses, request=REQUEST):
    return anyio.run(processes.plan, request)


def test_preview_runs_in_a_separate_process() -> None:
    first = _plan(PreviewProcesses(1))
    second = _plan(PreviewProcesses(1))

    assert first.titles == ("First", "Second")
    assert first.error is None
    assert first.process_id not in {0, os.getpid()}
    assert second.process_id != first.process_id


def test_preview_process_returns_safe_validation_errors() -> None:
    outcome = _plan(
        PreviewProcesses(1), replace(REQUEST, content=b"---\ntitle: [private\n---\n")
    )

    assert outcome.error is not None
    assert outcome.error.startswith("[yaml_front_matter at ")
    assert "private" not in outcome.error


def test_preview_process_reports_internal_failures_without_detail() -> None:
    broken: Any = None
    with pytest.raises(PreviewWorkerFailed):
        _plan(
            PreviewProcesses(1), replace(REQUEST, archive=True, archive_limits=broken)
        )


@pytest.mark.parametrize("source", [REQUEST.content, SLOW_SOURCE])
def test_stopped_preview_process_is_unavailable(mocker, source) -> None:
    # The child exits before reading: a small request fits in the pipe, while
    # a large one breaks it.
    mocker.patch.object(preview, "_PREVIEW_PROCESS_MODULE", "markweave.missing")

    with pytest.raises(PreviewWorkerUnavailable):
        _plan(PreviewProcesses(1), replace(REQUEST, content=source))


def test_preview_process_that_cannot_start_is_unavailable(mocker) -> None:
    mocker.patch.object(
        preview, "open_process", side_effect=BlockingIOError("process limit")
    )

    with pytest.raises(PreviewWorkerUnavailable):
        _plan(PreviewProcesses(1))


def test_cancelled_preview_kills_its_process(mocker) -> None:
    started = []
    open_process = preview.open_process

    async def record(*args, **kwargs):
        process = await open_process(*args, **kwargs)
        started.append(process)
        return process

    mocker.patch.object(preview, "open_process", side_effect=record)

    async def cancel_running_preview() -> None:
        with anyio.move_on_after(1.0) as scope:
            await PreviewProcesses(1).plan(replace(LARGE_REQUEST, content=SLOW_SOURCE))
        assert scope.cancelled_caught

    anyio.run(cancel_running_preview)

    assert len(started) == 1
    assert started[0].returncode is not None
    assert started[0].returncode < 0


def test_preview_processes_respect_the_concurrency_limit(mocker) -> None:
    active = 0
    peak = 0
    read_all = preview._read_all

    async def count(stream):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            return await read_all(stream)
        finally:
            active -= 1

    mocker.patch.object(preview, "_read_all", side_effect=count)
    processes = PreviewProcesses(1)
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
        TestClient(
            create_app(settings_for(tmp_path), scanner=TrustingUploadScanner()),
            base_url="https://testserver",
        ) as client,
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
