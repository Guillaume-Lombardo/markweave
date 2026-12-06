"""Content-free D9 payloads and stable message identifiers."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from markweave.webhooks.events import (
    MESSAGE_ID_PREFIX,
    WebhookEventType,
    conversion_event,
    ping_event,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 6, 12, 30, 15, 123456, tzinfo=UTC)


@pytest.mark.parametrize(
    ("state", "event_type", "error_code", "expected_error"),
    [
        ("succeeded", WebhookEventType.CONVERSION_SUCCEEDED, None, None),
        (
            "failed",
            WebhookEventType.CONVERSION_FAILED,
            "pandoc_failure",
            "pandoc_failure",
        ),
        ("cancelled", WebhookEventType.CONVERSION_CANCELLED, "ignored", None),
    ],
)
def test_terminal_conversion_payload_has_exactly_the_d9_fields(
    state: str,
    event_type: WebhookEventType,
    error_code: str | None,
    expected_error: str | None,
) -> None:
    job_id = uuid4()
    event = conversion_event(job_id, state, error_code, NOW)
    assert event is not None
    payload = json.loads(event.payload())
    assert payload == {
        "type": event_type.value,
        "job_id": str(job_id),
        "kind": "conversion",
        "state": state,
        "error_code": expected_error,
        "occurred_at": "2026-12-06T12:30:15Z",
    }
    assert " " not in event.payload()


@pytest.mark.parametrize("state", ["queued", "running", "expired", "unknown"])
def test_non_terminal_states_produce_no_event(state: str) -> None:
    assert conversion_event(uuid4(), state, None, NOW) is None


def test_message_identifier_is_stable_per_job_and_type() -> None:
    job_id = uuid4()
    succeeded = conversion_event(job_id, "succeeded", None, NOW)
    again = conversion_event(job_id, "succeeded", None, NOW + timedelta(hours=1))
    failed = conversion_event(job_id, "failed", "validation", NOW)
    assert succeeded is not None and again is not None and failed is not None
    assert succeeded.message_id() == again.message_id()
    assert succeeded.message_id() != failed.message_id()
    assert succeeded.message_id().startswith(MESSAGE_ID_PREFIX)
    assert len(succeeded.message_id()) <= 40


def test_ping_is_content_free_and_uniquely_identified() -> None:
    offset = timezone(timedelta(hours=2))
    event = ping_event(NOW.astimezone(offset))
    assert json.loads(event.payload()) == {
        "type": "webhook.test",
        "job_id": None,
        "kind": "test",
        "state": None,
        "error_code": None,
        "occurred_at": "2026-12-06T12:30:15Z",
    }
    assert event.message_id() != event.message_id()
