"""Content-free D9 event payloads for forward conversions and test pings."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4, uuid5

# Stable namespace for message identifiers derived from (job, event type).
_MESSAGE_NAMESPACE = UUID("8f6f3c3e-4f87-4b1f-9d0e-5b9b8f7c0a11")
MESSAGE_ID_PREFIX = "msg_"


class WebhookEventType(StrEnum):
    CONVERSION_SUCCEEDED = "conversion.succeeded"
    CONVERSION_FAILED = "conversion.failed"
    CONVERSION_CANCELLED = "conversion.cancelled"
    TEST = "webhook.test"


TERMINAL_CONVERSION_EVENTS: dict[str, WebhookEventType] = {
    "succeeded": WebhookEventType.CONVERSION_SUCCEEDED,
    "failed": WebhookEventType.CONVERSION_FAILED,
    "cancelled": WebhookEventType.CONVERSION_CANCELLED,
}


@dataclass(frozen=True, slots=True)
class WebhookEvent:
    """Exactly the D9 fields: type, job ID, kind, state, error code, time."""

    type: WebhookEventType
    job_id: UUID | None
    kind: str
    state: str | None
    error_code: str | None
    occurred_at: datetime

    def message_id(self) -> str:
        if self.job_id is None:
            return MESSAGE_ID_PREFIX + uuid4().hex
        return (
            MESSAGE_ID_PREFIX
            + uuid5(_MESSAGE_NAMESPACE, f"{self.job_id}:{self.type.value}").hex
        )

    def payload(self) -> str:
        occurred = self.occurred_at.astimezone(UTC).isoformat(timespec="seconds")
        return json.dumps(
            {
                "type": self.type.value,
                "job_id": str(self.job_id) if self.job_id is not None else None,
                "kind": self.kind,
                "state": self.state,
                "error_code": self.error_code,
                "occurred_at": occurred.replace("+00:00", "Z"),
            },
            separators=(",", ":"),
        )


def conversion_event(
    job_id: UUID, state: str, error_code: str | None, occurred_at: datetime
) -> WebhookEvent | None:
    """Return the terminal forward-conversion event, or ``None`` if not terminal."""

    event_type = TERMINAL_CONVERSION_EVENTS.get(state)
    if event_type is None:
        return None
    return WebhookEvent(
        event_type,
        job_id,
        "conversion",
        state,
        error_code if state == "failed" else None,
        occurred_at,
    )


def ping_event(occurred_at: datetime) -> WebhookEvent:
    return WebhookEvent(WebhookEventType.TEST, None, "test", None, None, occurred_at)
