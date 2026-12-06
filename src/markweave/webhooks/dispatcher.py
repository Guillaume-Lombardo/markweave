"""Background webhook dispatcher run by the API process in both profiles.

The dispatcher never runs in a document-engine sandbox: conversion workers keep
no network access, and only this loop reaches webhook destinations, through the
shared egress transport. Several API replicas may run it at once; database
leases keep each attempt with one dispatcher.
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

from markweave.observability import log_event
from markweave.persistence.errors import PersistenceError
from markweave.webhooks.delivery import (
    ATTEMPT_TIMEOUT_SECONDS,
    AttemptOutcome,
    DeliveryCancelledError,
    DeliveryError,
)
from markweave.webhooks.destinations import WebhookUrlError
from markweave.webhooks.models import DeliveryState

if TYPE_CHECKING:
    from markweave.persistence.webhooks import SqlWebhookStore
    from markweave.webhooks.delivery import WebhookSender
    from markweave.webhooks.models import ClaimedDelivery

LEASE_SECONDS = ATTEMPT_TIMEOUT_SECONDS * 6
MAINTENANCE_INTERVAL_SECONDS = 60.0
PURGE_BATCH = 500


class WebhookDispatcher:
    """Claim due deliveries, send them concurrently, and record each outcome."""

    def __init__(  # noqa: PLR0913 - explicit runtime bounds
        self,
        store: SqlWebhookStore,
        sender: WebhookSender,
        *,
        concurrency: int,
        poll_seconds: float,
        retention: timedelta,
        lease_seconds: float = LEASE_SECONDS,
    ) -> None:
        if concurrency < 1 or poll_seconds <= 0 or lease_seconds <= 0:
            raise ValueError("Webhook dispatcher bounds are invalid")
        self._store = store
        self._sender = sender
        self._concurrency = concurrency
        self._poll_seconds = poll_seconds
        self._retention = retention
        self._lease_seconds = lease_seconds
        self._worker_id = f"webhooks-{uuid4().hex[:16]}"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._next_maintenance = 0.0

    @property
    def running(self) -> bool:
        return self._thread is not None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._executor = ThreadPoolExecutor(
            max_workers=self._concurrency, thread_name_prefix="webhook-delivery"
        )
        self._thread = threading.Thread(
            target=self._run, name="webhook-dispatcher", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = ATTEMPT_TIMEOUT_SECONDS + 5) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout)
        executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                processed = self.run_once()
            except PersistenceError:
                log_event(
                    "webhook_dispatch_failed",
                    level=logging.WARNING,
                    error_code="persistence_failure",
                )
                processed = 0
            except Exception:
                # One bad batch must not stop delivery; its leases expire and
                # are claimed again.
                log_event(
                    "webhook_dispatch_failed",
                    level=logging.ERROR,
                    error_code="unexpected_failure",
                )
                processed = 0
            if processed == 0:
                self._stop.wait(self._poll_seconds)

    def run_once(self) -> int:
        """Run maintenance when due, then claim and deliver one batch."""

        if time.monotonic() >= self._next_maintenance:
            self._store.purge(retention=self._retention, limit=PURGE_BATCH)
            self._next_maintenance = time.monotonic() + MAINTENANCE_INTERVAL_SECONDS
        claimed = self._store.claim(
            self._worker_id, limit=self._concurrency, lease_seconds=self._lease_seconds
        )
        if not claimed:
            return 0
        executor = self._executor
        if executor is None:
            for item in claimed:
                self._deliver(item)
        else:
            for future in [executor.submit(self._deliver, item) for item in claimed]:
                future.result()
        return len(claimed)

    def _deliver(self, claimed: ClaimedDelivery) -> None:
        try:
            outcome = self._attempt(claimed)
        except DeliveryCancelledError:
            self._store.release(claimed)
            return
        try:
            recorded = self._store.record(claimed, outcome)
        except PersistenceError:
            log_event(
                "webhook_dispatch_failed",
                level=logging.WARNING,
                error_code="persistence_failure",
            )
            return
        if recorded is None:
            return
        if recorded.state is DeliveryState.SUCCEEDED:
            event, level = "webhook_delivery_succeeded", logging.INFO
        elif recorded.state is DeliveryState.PENDING:
            event, level = "webhook_delivery_retry_scheduled", logging.INFO
        else:
            event, level = "webhook_delivery_failed", logging.WARNING
        _log_outcome(event, level, claimed.endpoint_id, outcome)
        if recorded.auto_disabled:
            log_event(
                "webhook_endpoint_auto_disabled",
                level=logging.WARNING,
                target_id=claimed.endpoint_id,
            )

    def _attempt(self, claimed: ClaimedDelivery) -> AttemptOutcome:
        try:
            url = self._sender.policy.parse(claimed.url)
        except WebhookUrlError:
            return AttemptOutcome(
                False, False, error=DeliveryError.DESTINATION_NOT_ALLOWED
            )
        return self._sender.send(
            url,
            claimed.signing_secrets,
            claimed.message_id,
            claimed.payload,
            self._stop,
        )


def _log_outcome(
    event: str, level: int, endpoint_id: str, outcome: AttemptOutcome
) -> None:
    if outcome.error is None:
        log_event(event, level=level, target_id=endpoint_id, status_code=outcome.status)
    elif outcome.status is None:
        log_event(
            event, level=level, target_id=endpoint_id, error_code=outcome.error.value
        )
    else:
        log_event(
            event,
            level=level,
            target_id=endpoint_id,
            status_code=outcome.status,
            error_code=outcome.error.value,
        )
