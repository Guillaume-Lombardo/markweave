"""Preview planning that runs in the short-lived preview process."""

import io
import json
import os
import pickle
from dataclasses import replace

import pytest

from markweave.conversion import markdown_blockquote
from markweave.presentations import preview
from markweave.presentations.models import PresentationDialect
from markweave.presentations.preview import (
    PreviewOutcome,
    PreviewRequest,
    PreviewWorkerFailed,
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


def test_outcome_reports_an_internal_failure_without_detail() -> None:
    with pytest.raises(PreviewWorkerFailed):
        PreviewOutcome.from_json(b'{"internal_error": true}')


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

    assert json.loads(sink.getvalue()) == {"internal_error": True}
