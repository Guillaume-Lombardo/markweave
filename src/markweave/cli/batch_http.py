"""Bound each remote batch operation and share server backoff across workers."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC
from email.utils import parsedate_to_datetime
from threading import Event, Lock
from typing import TYPE_CHECKING

from markweave.cli.batch import cancelled_error
from markweave.cli.errors import CliError

if TYPE_CHECKING:
    from markweave.cli.commands.conversion_http import ConversionHttpResponse

_TOO_MANY_REQUESTS = 429
_BACKOFF_STATUSES = frozenset({_TOO_MANY_REQUESTS, 503})


class ServerBackoff:
    """A server-imposed minimum delay shared by all requests in a batch."""

    def __init__(self, cancelled: Event) -> None:
        self._cancelled = cancelled
        self._lock = Lock()
        self._retry_at = 0.0

    def request(
        self,
        deadline: float,
        send: Callable[[float], ConversionHttpResponse],
    ) -> ConversionHttpResponse:
        response = None
        while not self._cancelled.is_set():
            with self._lock:
                now = time.monotonic()
                remaining = deadline - now
                delay = self._retry_at - now
            if remaining <= 0 or delay >= remaining:
                if response is not None:
                    return response
                raise CliError(
                    "batch_timeout",
                    "The batch document timed out while waiting for the service.",
                )
            if delay > 0:
                self.wait(delay)
                continue
            response = send(remaining)
            retry = _retry_delay(response)
            if retry is None and response.status != _TOO_MANY_REQUESTS:
                return response
            with self._lock:
                self._retry_at = max(self._retry_at, time.monotonic() + (retry or 1.0))
            if retry is None:
                return response
        raise cancelled_error()

    def wait(self, delay: float) -> None:
        if self._cancelled.wait(delay):
            raise cancelled_error()


def _retry_delay(response: ConversionHttpResponse) -> float | None:
    raw = response.headers.get("retry-after")
    if response.status not in _BACKOFF_STATUSES or raw is None:
        return None
    if raw.isascii() and raw.isdecimal():
        delay = float(raw)
    else:
        try:
            date = parsedate_to_datetime(raw)
            if date.tzinfo is None:
                date = date.replace(tzinfo=UTC)
            delay = date.timestamp() - time.time()
        except ValueError, OverflowError, TypeError, OSError:
            return None
    # A zero or elapsed Retry-After permits a retry, but should not spin.
    return max(1.0, delay)
