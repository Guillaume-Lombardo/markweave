"""Webhook domain records, delivery schedule, and safe errors."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

# D9: about eight attempts over 24 hours. Delay ``n`` follows attempt ``n + 1``.
RETRY_DELAYS: tuple[timedelta, ...] = (
    timedelta(seconds=10),
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
    timedelta(hours=15),
)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
AUTO_DISABLE_AFTER = timedelta(days=3)
# A failure this long after the previous one starts a new failure window.
FAILURE_WINDOW_GAP = timedelta(hours=24)
MAX_PENDING_AGE = timedelta(days=3)
# Unfinished deliveries above which an endpoint refuses test pings and redelivery.
MAX_MANUAL_BACKLOG = 10
SECRET_ROTATION_OVERLAP = timedelta(hours=24)


class DeliveryState(StrEnum):
    PENDING = "pending"
    DELIVERING = "delivering"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DISCARDED = "discarded"


TERMINAL_DELIVERY_STATES = frozenset(
    {DeliveryState.SUCCEEDED, DeliveryState.FAILED, DeliveryState.DISCARDED}
)


class DisabledReason(StrEnum):
    OWNER = "owner"
    FAILURES = "failures"


class WebhookAuditOperation(StrEnum):
    CREATED = "webhook_create"
    DELETED = "webhook_delete"
    ENABLED = "webhook_enable"
    DISABLED = "webhook_disable"
    AUTO_DISABLED = "webhook_auto_disable"
    SECRET_ROTATED = "webhook_rotate_secret"  # noqa: S105 - audit operation name
    TESTED = "webhook_test"
    REDELIVERED = "webhook_redeliver"


class WebhookError(Exception):
    """Safe HTTP failure raised by the webhook store."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def webhooks_disabled() -> WebhookError:
    return WebhookError(403, "WEBHOOKS_DISABLED", "Webhooks are disabled.")


def endpoint_not_found() -> WebhookError:
    return WebhookError(404, "WEBHOOK_NOT_FOUND", "Webhook endpoint not found.")


@dataclass(frozen=True, slots=True)
class WebhookEndpoint:
    """Owner-visible endpoint metadata; the full URL is never returned."""

    id: UUID
    owner_id: UUID
    destination: str
    enabled: bool
    disabled_reason: DisabledReason | None
    failing_since: datetime | None
    previous_secret_expires_at: datetime | None
    secret_generation: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class WebhookDelivery:
    id: UUID
    endpoint_id: UUID
    message_id: str
    event_type: str
    job_id: UUID | None
    state: DeliveryState
    attempts: int
    next_attempt_at: datetime
    last_status: int | None
    last_error: str | None
    created_at: datetime
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class ClaimedDelivery:
    """One leased delivery with the opened endpoint material it needs."""

    id: str
    lease_token: str
    endpoint_id: str
    owner_id: str
    message_id: str
    attempts: int
    payload: bytes = field(repr=False)
    url: str = field(repr=False)
    signing_secrets: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class RecordedOutcome:
    state: DeliveryState
    auto_disabled: bool = False
