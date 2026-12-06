"""One signed delivery attempt through the shared egress transport.

Every attempt resolves the endpoint host again and pins the connection to the
address that passed the D9 policy, so a DNS answer that changes between attempts
is checked again. Redirects and policy refusals are final; network failures and
HTTP 408, 429, and 5xx are retryable. The response body is capped and discarded.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from enum import StrEnum
from time import monotonic
from typing import TYPE_CHECKING

from markweave.egress.transport import (
    EgressCancelledError,
    EgressCapacityError,
    EgressMessages,
    EgressPolicyError,
    EgressRedirectError,
    EgressResponseError,
    EgressUnavailableError,
    PinnedRequest,
    exchange,
    resolve_pinned,
    system_resolver,
)
from markweave.webhooks.signing import signed_headers

if TYPE_CHECKING:
    import ssl
    from collections.abc import Callable, Sequence

    from markweave.egress.transport import Resolver
    from markweave.webhooks.destinations import WebhookDestinationPolicy, WebhookUrl

ATTEMPT_TIMEOUT_SECONDS = 10.0
MAXIMUM_RESPONSE_BYTES = 1024
USER_AGENT = "Markweave-Webhooks/1"
_SUCCESS_MIN = 200
_SUCCESS_MAX = 300
_RETRYABLE_STATUSES = frozenset({408, 429})
_SERVER_ERROR_MIN = 500
_SERVER_ERROR_MAX = 600
_STATUS_MIN = 100

MESSAGES = EgressMessages(
    cancelled="Webhook delivery was cancelled",
    resolution_timed_out="Webhook destination resolution timed out",
    resolution_busy="Webhook destination resolution is busy",
    resolution_failed="Webhook destination resolution failed",
    unresolved="Webhook destination could not be resolved",
    address_not_allowed="Webhook destination is not allowed",
    redirect="Webhook destination redirected",
    unavailable="Webhook destination is unavailable",
    response_too_large="Webhook response exceeds its limit",
    timed_out="Webhook destination timed out",
)


class DeliveryError(StrEnum):
    """Content-free failure classes recorded on a delivery."""

    DESTINATION_NOT_ALLOWED = "destination_not_allowed"
    REDIRECT = "redirect"
    DESTINATION_UNAVAILABLE = "destination_unavailable"
    LOCAL_CAPACITY = "local_capacity"
    HTTP_STATUS = "http_status"
    ENDPOINT_UNAVAILABLE = "endpoint_unavailable"
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class AttemptOutcome:
    delivered: bool
    retryable: bool
    status: int | None = None
    error: DeliveryError | None = None


class DeliveryCancelledError(Exception):
    """The dispatcher stopped while an attempt was in flight."""


def classify_status(status: int) -> AttemptOutcome:
    if not _STATUS_MIN <= status < _SERVER_ERROR_MAX:
        # Not an HTTP status code: an unreliable destination, never recorded.
        return AttemptOutcome(False, True, error=DeliveryError.DESTINATION_UNAVAILABLE)
    if _SUCCESS_MIN <= status < _SUCCESS_MAX:
        return AttemptOutcome(delivered=True, retryable=False, status=status)
    retryable = (
        status in _RETRYABLE_STATUSES or _SERVER_ERROR_MIN <= status < _SERVER_ERROR_MAX
    )
    return AttemptOutcome(
        delivered=False,
        retryable=retryable,
        status=status,
        error=DeliveryError.HTTP_STATUS,
    )


@dataclass(slots=True)
class WebhookSender:
    """Send one signed POST within one attempt budget; never raise transport detail."""

    policy: WebhookDestinationPolicy
    context: ssl.SSLContext = field(repr=False)
    resolver: Resolver = system_resolver
    resolution_slots: threading.BoundedSemaphore = field(
        default_factory=lambda: threading.BoundedSemaphore(8)
    )
    timeout_seconds: float = ATTEMPT_TIMEOUT_SECONDS
    maximum_response_bytes: int = MAXIMUM_RESPONSE_BYTES
    wall_clock: Callable[[], float] = time.time

    def __post_init__(self) -> None:
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("Webhook attempt timeout is invalid")

    def send(
        self,
        url: WebhookUrl,
        signing_secrets: Sequence[str],
        message_id: str,
        body: bytes,
        cancel_event: threading.Event | None = None,
    ) -> AttemptOutcome:
        deadline = monotonic() + self.timeout_seconds
        try:
            pinned = resolve_pinned(
                url.host,
                url.port,
                resolver=self.resolver,
                slots=self.resolution_slots,
                allowed_networks=self.policy.address_policy,
                timeout=self.timeout_seconds,
                cancel_event=cancel_event,
                messages=MESSAGES,
            )
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise EgressUnavailableError(MESSAGES.timed_out)
            headers = {
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
                **signed_headers(
                    signing_secrets, message_id, int(self.wall_clock()), body
                ),
            }
            response = exchange(
                PinnedRequest(
                    host=url.host,
                    port=url.port,
                    address=pinned,
                    method="POST",
                    path=url.target,
                    body=body,
                    headers=headers,
                    maximum_response_bytes=self.maximum_response_bytes,
                    timeout_seconds=remaining,
                    accepted_statuses=None,
                    cancel_event=cancel_event,
                    messages=MESSAGES,
                    discard_excess_response=True,
                ),
                self.context if url.secure else None,
            )
        except EgressCancelledError:
            raise DeliveryCancelledError from None
        except EgressRedirectError:
            return AttemptOutcome(False, False, error=DeliveryError.REDIRECT)
        except EgressPolicyError:
            return AttemptOutcome(
                False, False, error=DeliveryError.DESTINATION_NOT_ALLOWED
            )
        except EgressCapacityError:
            return AttemptOutcome(False, True, error=DeliveryError.LOCAL_CAPACITY)
        except EgressUnavailableError, EgressResponseError:
            return AttemptOutcome(
                False, True, error=DeliveryError.DESTINATION_UNAVAILABLE
            )
        return classify_status(response.status)
