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
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import suppress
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
    from collections.abc import Callable
    from concurrent.futures import Future

    from markweave.persistence.webhooks import SqlWebhookStore
    from markweave.webhooks.delivery import WebhookSender
    from markweave.webhooks.models import ClaimedDelivery

LEASE_SECONDS = ATTEMPT_TIMEOUT_SECONDS * 6
# Margin kept between the last moment an attempt may start and its lease
# expiry, for recording the outcome and for clock differences between replicas.
LEASE_SAFETY_SECONDS = 5.0
MAINTENANCE_INTERVAL_SECONDS = 60.0
PURGE_BATCH = 500

_QUEUED = "queued"
_STARTED = "started"
_ABANDONED = "abandoned"


class _Attempt:
    """One claimed delivery handed to a slot, with the moment it may last start.

    A queued attempt either starts or is abandoned, never both: whichever side
    wins the transition owns the lease, so an attempt the executor never runs is
    released exactly once.
    """

    __slots__ = ("_lock", "_state", "claimed", "start_by")

    def __init__(self, claimed: ClaimedDelivery, start_by: float) -> None:
        self.claimed = claimed
        self.start_by = start_by
        self._lock = threading.Lock()
        self._state = _QUEUED

    def _move(self, state: str) -> bool:
        with self._lock:
            if self._state != _QUEUED:
                return False
            self._state = state
            return True

    def start(self) -> bool:
        return self._move(_STARTED)

    def abandon(self) -> bool:
        return self._move(_ABANDONED)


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
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            concurrency < 1
            or poll_seconds <= 0
            or lease_seconds <= sender.timeout_seconds + LEASE_SAFETY_SECONDS
        ):
            raise ValueError("Webhook dispatcher bounds are invalid")
        self._store = store
        self._sender = sender
        self._concurrency = concurrency
        self._poll_seconds = poll_seconds
        self._retention = retention
        self._lease_seconds = lease_seconds
        self._monotonic = monotonic
        self._worker_id = f"webhooks-{uuid4().hex[:16]}"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._next_maintenance = 0.0
        self._queued: set[_Attempt] = set()
        self._queued_lock = threading.Lock()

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
        """Stop claiming, cancel attempts in flight, and release queued ones.

        Attempts in flight observe the stop flag and release their lease;
        attempts still queued in the executor are abandoned and released here
        instead of holding their lease until it expires.
        """

        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout)
        executor, self._executor = self._executor, None
        self._release_queued()
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
        # A submission racing the shutdown may have queued one more attempt.
        self._release_queued()

    def _release_queued(self) -> None:
        with self._queued_lock:
            queued, self._queued = self._queued, set()
        for attempt in queued:
            if attempt.abandon():
                self._release(attempt.claimed)

    def _run(self) -> None:
        """Keep every slot busy without waiting for the slowest attempt.

        A slot is claimed again as soon as its attempt ends, so a slow
        destination holds only its own slot. Nothing raised by one iteration,
        its logging included, ends the loop: abandoned leases expire and are
        claimed again.
        """

        inflight: set[Future[None]] = set()
        while not self._stop.is_set():
            try:
                inflight = self._fill(inflight)
            except PersistenceError:
                _report("persistence_failure", logging.WARNING)
            except Exception:  # the loop must survive any batch
                _report("unexpected_failure", logging.ERROR)
            if inflight:
                _, inflight = wait(
                    inflight, timeout=self._poll_seconds, return_when=FIRST_COMPLETED
                )
            else:
                self._stop.wait(self._poll_seconds)

    def _fill(self, inflight: set[Future[None]]) -> set[Future[None]]:
        executor = self._executor
        free = self._concurrency - len(inflight)
        if executor is None or free < 1:
            return inflight
        unsent = self._claim(free)
        while unsent and not self._stop.is_set():
            attempt = unsent.pop(0)
            with self._queued_lock:
                self._queued.add(attempt)
            try:
                future = executor.submit(self._run_attempt, attempt)
            except RuntimeError:
                # Whether or not the executor queued it, an attempt that never
                # started is abandoned here and released; one that did start
                # owns its lease and finishes normally.
                self._forget(attempt)
                if attempt.abandon():
                    self._release(attempt.claimed)
                if not self._stop.is_set():
                    _report("unexpected_failure", logging.ERROR)
                break
            inflight = inflight | {future}
        # Hand back what was never submitted instead of holding its lease.
        for attempt in unsent:
            self._release(attempt.claimed)
        return inflight

    def _forget(self, attempt: _Attempt) -> None:
        with self._queued_lock:
            self._queued.discard(attempt)

    def _maintain(self) -> None:
        """Run maintenance when due; a failure never blocks the claim after it."""

        if self._monotonic() < self._next_maintenance:
            return
        self._next_maintenance = self._monotonic() + MAINTENANCE_INTERVAL_SECONDS
        try:
            self._store.purge(retention=self._retention, limit=PURGE_BATCH)
        except PersistenceError:
            _report("persistence_failure", logging.WARNING)
        except Exception:  # maintenance must not stop delivery
            _report("unexpected_failure", logging.ERROR)

    def _claim(self, limit: int) -> list[_Attempt]:
        self._maintain()
        # Measured before the lease is taken, so the local deadline is never
        # later than the lease the store records.
        start_by = (
            self._monotonic()
            + self._lease_seconds
            - self._sender.timeout_seconds
            - LEASE_SAFETY_SECONDS
        )
        claimed = self._store.claim(
            self._worker_id, limit=limit, lease_seconds=self._lease_seconds
        )
        return [_Attempt(item, start_by) for item in claimed]

    def run_once(self) -> int:
        """Run maintenance when due, then claim and deliver one batch in turn."""

        attempts = self._claim(self._concurrency)
        for attempt in attempts:
            self._deliver(attempt)
        return len(attempts)

    def _run_attempt(self, attempt: _Attempt) -> None:
        self._forget(attempt)
        if not attempt.start():
            return
        try:
            self._deliver(attempt)
        except Exception:  # one attempt must not stop its slot
            _report("unexpected_failure", logging.ERROR)

    def _release(self, claimed: ClaimedDelivery) -> None:
        try:
            self._store.release(claimed)
        except PersistenceError:
            _report("persistence_failure", logging.WARNING)

    def _deliver(self, attempt: _Attempt) -> None:
        claimed = attempt.claimed
        if self._stop.is_set():
            self._release(claimed)
            return
        if self._monotonic() >= attempt.start_by:
            # Too late to finish inside the lease: another dispatcher may
            # already own this delivery, so it is handed back unsent.
            _report("lease_lost", logging.WARNING)
            self._release(claimed)
            return
        try:
            outcome = self._attempt(claimed)
        except DeliveryCancelledError:
            self._release(claimed)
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


def _report(error_code: str, level: int) -> None:
    # Logging must never be what stops delivery.
    with suppress(Exception):
        log_event("webhook_dispatch_failed", level=level, error_code=error_code)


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
