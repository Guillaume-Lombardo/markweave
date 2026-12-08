"""Preview planning that runs in the short-lived preview process."""

import io
import json
import logging
import os
import pickle
from dataclasses import replace
from uuid import uuid4

import anyio
import pytest

from markweave import observability
from markweave.conversion import markdown_blockquote
from markweave.http.routers import presentations as presentation_routes
from markweave.presentations import preview, preview_process
from markweave.presentations.models import PresentationDialect
from markweave.presentations.preview import (
    PreviewFailure,
    PreviewLimits,
    PreviewOutcome,
    PreviewProcesses,
    PreviewRequest,
    PreviewUserLimitExceeded,
    PreviewWorkerFailed,
    PreviewWorkerUnavailable,
    log_preview_failure,
    output_limit,
    plan_preview,
    serve_one,
)
from tests.unit.conversion.test_archive import IMAGE_LIMITS, LIMITS, archive_bytes

pytestmark = pytest.mark.unit

REQUEST = PreviewRequest(
    b"# First\n\nText.\n\n# Second\n",
    archive=False,
    archive_limits=LIMITS,
    image_limits=IMAGE_LIMITS,
    raster_policy="resize",
    dialect=PresentationDialect.AUTO,
    slide_level=1,
    html_policy="sanitize",
    blockquote_max_line_visits=256,
    blockquote_timeout_seconds=3.0,
    footnote_expansion_max_bytes=4_000_000,
)


def test_plan_preview_returns_the_outline_and_its_process() -> None:
    outcome = plan_preview(REQUEST)

    assert outcome.error is None
    assert outcome.dialect is PresentationDialect.MARKDOWN
    assert outcome.titles == ("First", "Second")
    assert outcome.explicit_breaks is False
    assert outcome.process_id == os.getpid()
    assert any(warning.startswith("[slide_layout]") for warning in outcome.warnings)


def test_plan_preview_plans_archives() -> None:
    source = archive_bytes([("document.md", b"## Packaged\n")])

    outcome = plan_preview(replace(REQUEST, content=source, archive=True))

    assert outcome.titles == ("Packaged",)


def test_plan_preview_returns_a_safe_conversion_error() -> None:
    outcome = plan_preview(replace(REQUEST, content=b"---\ntitle: [private\n---\n"))

    assert outcome.titles == ()
    assert outcome.error is not None
    assert outcome.error.startswith("[yaml_front_matter at ")
    assert "private" not in outcome.error


def test_plan_preview_applies_the_requested_blockquote_limits(mocker) -> None:
    observed = []

    def record(*_args, **_kwargs):
        observed.append(markdown_blockquote.blockquote_max_line_visits.get())
        raise RuntimeError

    mocker.patch.object(preview, "prepare_source", side_effect=record)

    with pytest.raises(RuntimeError):
        plan_preview(replace(REQUEST, blockquote_max_line_visits=7))
    assert observed == [7]
    assert markdown_blockquote.blockquote_max_line_visits.get() == 256


def test_outcome_round_trips_as_json() -> None:
    outcome = PreviewOutcome(
        PresentationDialect.MARP, ("One",), ("note",), True, None, 42
    )

    assert PreviewOutcome.from_json(outcome.to_json()) == outcome


@pytest.mark.parametrize(
    ("payload", "exception_type"),
    [
        (b'{"internal_error": "MemoryError"}', "MemoryError"),
        (b'{"internal_error": true}', "unknown"),
    ],
)
def test_outcome_reports_an_internal_failure_by_type_only(
    payload, exception_type
) -> None:
    with pytest.raises(PreviewWorkerFailed) as raised:
        PreviewOutcome.from_json(payload)

    assert raised.value.exception_type == exception_type


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        b"\xff",
        b"[]",
        b'{"dialect": "markdown"}',
        b'{"dialect": "unknown", "titles": [], "warnings": [],'
        b' "explicit_breaks": false, "error": null, "process_id": 1}',
        b'{"dialect": "markdown", "titles": [1], "warnings": [],'
        b' "explicit_breaks": false, "error": null, "process_id": 1}',
        b'{"dialect": "markdown", "titles": [], "warnings": [],'
        b' "explicit_breaks": "yes", "error": null, "process_id": 1}',
        b'{"dialect": "markdown", "titles": [], "warnings": [],'
        b' "explicit_breaks": false, "error": 3, "process_id": 1}',
        b'{"dialect": "markdown", "titles": [], "warnings": [],'
        b' "explicit_breaks": false, "error": null, "process_id": "1"}',
        b'{"dialect": "markdown", "titles": 5, "warnings": [],'
        b' "explicit_breaks": false, "error": null, "process_id": 1}',
    ],
)
def test_outcome_rejects_malformed_output(payload) -> None:
    with pytest.raises(ValueError):
        PreviewOutcome.from_json(payload)


def test_serve_one_reads_a_pickled_request_and_writes_json() -> None:
    sink = io.BytesIO()

    serve_one(io.BytesIO(pickle.dumps(REQUEST)), sink)

    written = json.loads(sink.getvalue())
    assert written["titles"] == ["First", "Second"]
    assert written["error"] is None


def test_serve_one_hides_unexpected_failure_messages(mocker) -> None:
    mocker.patch.object(
        preview, "plan_preview", side_effect=ValueError("Private quotation")
    )
    sink = io.BytesIO()

    serve_one(io.BytesIO(pickle.dumps(REQUEST)), sink)

    assert json.loads(sink.getvalue()) == {"internal_error": "ValueError"}


def test_serve_one_reports_an_unreadable_request_by_type() -> None:
    sink = io.BytesIO()

    serve_one(io.BytesIO(b"not a pickle"), sink)

    assert json.loads(sink.getvalue()) == {"internal_error": "UnpicklingError"}


def test_limit_preview_process_caps_memory_and_raises_the_oom_score(mocker) -> None:
    score = io.BytesIO()
    score.close = lambda: None
    opened = mocker.patch("builtins.open", return_value=score)
    mocker.patch.object(
        preview.resource, "getrlimit", return_value=(1, preview.resource.RLIM_INFINITY)
    )
    setrlimit = mocker.patch.object(preview.resource, "setrlimit")

    preview.limit_preview_process(1 << 30)

    opened.assert_called_once_with("/proc/self/oom_score_adj", "wb")
    assert score.getvalue() == b"1000"
    setrlimit.assert_called_once_with(
        preview.resource.RLIMIT_AS, (1 << 30, preview.resource.RLIM_INFINITY)
    )


def test_limit_preview_process_keeps_a_lower_hard_limit(mocker) -> None:
    mocker.patch("builtins.open", side_effect=PermissionError)
    mocker.patch.object(preview.resource, "getrlimit", return_value=(1, 1 << 28))
    setrlimit = mocker.patch.object(preview.resource, "setrlimit")

    preview.limit_preview_process(1 << 30)

    setrlimit.assert_called_once_with(preview.resource.RLIMIT_AS, (1 << 28, 1 << 28))


def test_preview_process_main_limits_itself_then_serves_one_request(mocker) -> None:
    limit = mocker.patch.object(preview_process, "limit_preview_process")
    sink = io.BytesIO()

    preview_process.main(["268435456"], io.BytesIO(pickle.dumps(REQUEST)), sink)

    limit.assert_called_once_with(268_435_456)
    assert json.loads(sink.getvalue())["titles"] == ["First", "Second"]


def test_output_limit_follows_the_markdown_a_source_can_hold() -> None:
    markdown = replace(REQUEST, content=b"x" * 1_000)
    small_archive = replace(markdown, archive=True)
    large_archive = replace(
        small_archive, archive_limits=replace(LIMITS, max_markdown_bytes=100)
    )

    assert output_limit(markdown) == preview._OUTPUT_BASE_BYTES + 8 * 1_000
    # A compressed archive can hold Markdown up to its limit, which is larger.
    assert output_limit(small_archive) == preview._OUTPUT_BASE_BYTES + 8 * 50_000
    # The archive's own size still applies when it is the larger bound.
    assert output_limit(large_archive) == preview._OUTPUT_BASE_BYTES + 8 * 1_000


def test_admit_limits_each_user_independently() -> None:
    processes = PreviewProcesses(PreviewLimits(max_per_user=1))
    first, second = uuid4(), uuid4()

    with (
        processes.admit(first),
        processes.admit(second),
        pytest.raises(PreviewUserLimitExceeded),
        processes.admit(first),
    ):
        pass
    with processes.admit(first):
        pass


def test_admit_counts_up_to_the_configured_limit() -> None:
    processes = PreviewProcesses(PreviewLimits(max_per_user=2))
    owner = uuid4()

    with (
        processes.admit(owner),
        processes.admit(owner),
        pytest.raises(PreviewUserLimitExceeded),
        processes.admit(owner),
    ):
        pass
    with processes.admit(owner), processes.admit(owner):
        pass


@pytest.mark.parametrize(
    ("error", "level", "fields"),
    [
        (
            PreviewWorkerFailed("MemoryError"),
            logging.ERROR,
            {"exception_type": "MemoryError"},
        ),
        (
            PreviewWorkerUnavailable(
                PreviewFailure.EXITED, exit_code=-9, stderr_bytes=12
            ),
            logging.WARNING,
            {"preview_failure": "exited", "exit_code": -9, "stderr_bytes": 12},
        ),
        (
            PreviewWorkerUnavailable(
                PreviewFailure.KILLED, exit_code=-9, stderr_bytes=0
            ),
            logging.WARNING,
            {"preview_failure": "killed", "exit_code": -9, "stderr_bytes": 0},
        ),
        (
            PreviewWorkerUnavailable(PreviewFailure.DISCONNECTED),
            logging.INFO,
            {"preview_failure": "disconnected", "stderr_bytes": 0},
        ),
    ],
)
def test_log_preview_failure_records_content_free_fields(
    mocker, error, level, fields
) -> None:
    logged = mocker.spy(preview, "log_event")
    owner = uuid4()

    log_preview_failure(error, owner)

    logged.assert_called_once_with(
        "presentation_preview_failed", level=level, owner_id=str(owner), **fields
    )


def test_every_preview_failure_reason_can_be_logged() -> None:
    assert {reason.value for reason in PreviewFailure} == (
        observability._PREVIEW_FAILURES
    )


def test_disconnect_waiter_ignores_other_messages_until_disconnect() -> None:
    messages = iter([{"type": "http.request"}, {"type": "http.disconnect"}])

    async def receive():
        return next(messages)

    anyio.run(presentation_routes._disconnect_waiter(receive))

    assert next(messages, None) is None


def test_disconnect_waiter_without_a_receive_channel_never_finishes() -> None:
    async def wait_briefly() -> bool:
        with anyio.move_on_after(0.05) as scope:
            await presentation_routes._disconnect_waiter(None)()
        return scope.cancelled_caught

    assert anyio.run(wait_briefly)
