"""Dispatcher control flow: claims, outcomes, release, logging, and lifecycle."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from datetime import timedelta
from ipaddress import ip_network
from typing import Any

import pytest
from pytest_mock import MockerFixture

from markweave.egress.transport import tls_context
from markweave.persistence.errors import PersistenceError
from markweave.webhooks.delivery import (
    ATTEMPT_TIMEOUT_SECONDS,
    AttemptOutcome,
    DeliveryCancelledError,
    DeliveryError,
    WebhookSender,
)
from markweave.webhooks.destinations import WebhookDestinationPolicy
from markweave.webhooks.dispatcher import (
    LEASE_SAFETY_SECONDS,
    WebhookDispatcher,
    _Attempt,
)
from markweave.webhooks.models import ClaimedDelivery, DeliveryState, RecordedOutcome

pytestmark = pytest.mark.unit

POLICY = WebhookDestinationPolicy(
    private_networks=(ip_network("10.20.0.0/16"),),
)
URL = "https://hooks.example.com/in?token=hidden"
ENDPOINT_ID = "0b9d4c1e-6b3f-4f1c-9a54-3e2f0d7e8a11"


def _claimed(identifier: str = "d1", url: str = URL) -> ClaimedDelivery:
    return ClaimedDelivery(
        id=identifier,
        lease_token="lease",  # noqa: S106 - lease identifier
        endpoint_id=ENDPOINT_ID,
        owner_id="5d1f0b9e-6a4c-4d2f-9f3e-2b7c8a1e4d60",
        message_id="msg_1",
        attempts=1,
        payload=b"{}",
        url=url,
        signing_secrets=("whsec_AAAA",),
    )


class Store:
    """In-memory stand-in recording every dispatcher call."""

    def __init__(
        self,
        batches: list[list[ClaimedDelivery]] | None = None,
        recorded: RecordedOutcome | None = None,
    ) -> None:
        self.batches = list(batches or [])
        self.recorded = recorded
        self.record_error: Exception | None = None
        self.claim_error: Exception | None = None
        self.purges = 0
        self.records: list[tuple[str, AttemptOutcome]] = []
        self.released: list[str] = []

    def purge(self, *, retention: timedelta, limit: int) -> int:
        assert retention == timedelta(days=7)
        assert limit > 0
        self.purges += 1
        return 0

    def claim(
        self, worker_id: str, *, limit: int, lease_seconds: float
    ) -> list[ClaimedDelivery]:
        assert worker_id.startswith("webhooks-")
        assert 1 <= limit <= 2
        assert lease_seconds > 0
        if self.claim_error is not None:
            raise self.claim_error
        return self.batches.pop(0) if self.batches else []

    def record(
        self, claimed: ClaimedDelivery, outcome: AttemptOutcome
    ) -> RecordedOutcome | None:
        if self.record_error is not None:
            raise self.record_error
        self.records.append((claimed.id, outcome))
        return self.recorded

    def release(self, claimed: ClaimedDelivery) -> None:
        self.released.append(claimed.id)


def _sender(mocker: MockerFixture, **behaviour: Any) -> WebhookSender:
    sender = WebhookSender(POLICY, tls_context())
    mocker.patch.object(WebhookSender, "send", autospec=True, **behaviour)
    return sender


def _dispatcher(
    store: Store, sender: WebhookSender, **options: Any
) -> WebhookDispatcher:
    return WebhookDispatcher(
        store,  # ty: ignore[invalid-argument-type]
        sender,
        concurrency=2,
        poll_seconds=0.01,
        retention=timedelta(days=7),
        **options,
    )


@pytest.mark.parametrize(
    ("recorded", "outcome", "event", "level"),
    [
        (
            RecordedOutcome(DeliveryState.SUCCEEDED),
            AttemptOutcome(True, False, status=204),
            "webhook_delivery_succeeded",
            logging.INFO,
        ),
        (
            RecordedOutcome(DeliveryState.PENDING),
            AttemptOutcome(False, True, status=503, error=DeliveryError.HTTP_STATUS),
            "webhook_delivery_retry_scheduled",
            logging.INFO,
        ),
        (
            RecordedOutcome(DeliveryState.FAILED),
            AttemptOutcome(False, False, error=DeliveryError.REDIRECT),
            "webhook_delivery_failed",
            logging.WARNING,
        ),
    ],
)
def test_outcomes_are_recorded_and_logged_without_destinations(
    mocker: MockerFixture,
    recorded: RecordedOutcome,
    outcome: AttemptOutcome,
    event: str,
    level: int,
) -> None:
    log = mocker.patch("markweave.webhooks.dispatcher.log_event")
    store = Store([[_claimed()]], recorded)
    sender = _sender(mocker, return_value=outcome)
    dispatcher = _dispatcher(store, sender)
    assert dispatcher.run_once() == 1
    assert store.records == [("d1", outcome)]
    call = log.call_args
    assert call.args == (event,)
    assert call.kwargs["level"] == level
    assert call.kwargs["target_id"] == ENDPOINT_ID
    assert call.kwargs.get("status_code") == outcome.status
    if outcome.error is not None:
        assert call.kwargs["error_code"] == outcome.error.value
    assert "hooks.example.com" not in repr(log.call_args_list)
    assert "hidden" not in repr(log.call_args_list)


def test_auto_disable_is_logged_after_the_failure(mocker: MockerFixture) -> None:
    log = mocker.patch("markweave.webhooks.dispatcher.log_event")
    store = Store([[_claimed()]], RecordedOutcome(DeliveryState.FAILED, True))
    sender = _sender(
        mocker,
        return_value=AttemptOutcome(
            False, False, error=DeliveryError.DESTINATION_UNAVAILABLE
        ),
    )
    _dispatcher(store, sender).run_once()
    assert [call.args[0] for call in log.call_args_list] == [
        "webhook_delivery_failed",
        "webhook_endpoint_auto_disabled",
    ]


def test_lost_lease_records_nothing_further(mocker: MockerFixture) -> None:
    log = mocker.patch("markweave.webhooks.dispatcher.log_event")
    store = Store([[_claimed()]], None)
    sender = _sender(mocker, return_value=AttemptOutcome(True, False, status=200))
    assert _dispatcher(store, sender).run_once() == 1
    log.assert_not_called()


def test_persistence_failure_while_recording_is_logged(mocker: MockerFixture) -> None:
    log = mocker.patch("markweave.webhooks.dispatcher.log_event")
    store = Store([[_claimed()]])
    store.record_error = PersistenceError()
    sender = _sender(mocker, return_value=AttemptOutcome(True, False, status=200))
    _dispatcher(store, sender).run_once()
    log.assert_called_once_with(
        "webhook_dispatch_failed",
        level=logging.WARNING,
        error_code="persistence_failure",
    )


def test_cancelled_attempt_is_released_not_recorded(mocker: MockerFixture) -> None:
    store = Store([[_claimed()]])
    sender = _sender(mocker, side_effect=DeliveryCancelledError())
    _dispatcher(store, sender).run_once()
    assert store.released == ["d1"]
    assert store.records == []


def test_url_rejected_by_the_current_policy_fails_without_sending(
    mocker: MockerFixture,
) -> None:
    store = Store(
        [[_claimed(url="https://127.0.0.1/x")]], RecordedOutcome(DeliveryState.FAILED)
    )
    sender = _sender(mocker)
    _dispatcher(store, sender).run_once()
    assert store.records == [
        (
            "d1",
            AttemptOutcome(False, False, error=DeliveryError.DESTINATION_NOT_ALLOWED),
        )
    ]
    WebhookSender.send.assert_not_called()  # ty: ignore[missing-attribute]


def test_maintenance_runs_once_per_interval_and_empty_claims_return_zero(
    mocker: MockerFixture,
) -> None:
    store = Store()
    dispatcher = _dispatcher(store, _sender(mocker))
    assert dispatcher.run_once() == 0
    assert dispatcher.run_once() == 0
    assert store.purges == 1


def test_started_dispatcher_delivers_concurrently_and_stops(
    mocker: MockerFixture,
) -> None:
    delivered = threading.Event()
    store = Store(
        [[_claimed("d1"), _claimed("d2")]], RecordedOutcome(DeliveryState.SUCCEEDED)
    )
    seen: list[threading.Thread] = []

    def send(*_arguments: object) -> AttemptOutcome:
        seen.append(threading.current_thread())
        if len(seen) == 2:
            delivered.set()
        return AttemptOutcome(True, False, status=200)

    dispatcher = _dispatcher(store, _sender(mocker, side_effect=send))
    assert not dispatcher.running
    dispatcher.start()
    dispatcher.start()
    assert dispatcher.running
    assert delivered.wait(5)
    dispatcher.stop()
    assert not dispatcher.running
    assert sorted(identifier for identifier, _ in store.records) == ["d1", "d2"]
    assert all(thread.name.startswith("webhook-delivery") for thread in seen)
    dispatcher.stop()


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (PersistenceError(), "persistence_failure"),
        (AttributeError("private detail"), "unexpected_failure"),
    ],
)
def test_loop_survives_a_failed_batch(
    mocker: MockerFixture, error: Exception, code: str
) -> None:
    log = mocker.patch("markweave.webhooks.dispatcher.log_event")
    store = Store()
    store.claim_error = error
    dispatcher = _dispatcher(store, _sender(mocker))
    logged = threading.Event()
    log.side_effect = lambda *_args, **_kwargs: logged.set()
    dispatcher.start()
    assert logged.wait(5)
    dispatcher.stop()
    assert log.call_args.args == ("webhook_dispatch_failed",)
    assert log.call_args.kwargs["error_code"] == code
    assert "private detail" not in repr(log.call_args_list)


@pytest.mark.parametrize(
    "bounds",
    [
        {"concurrency": 0},
        {"poll_seconds": 0},
        {"lease_seconds": 0},
        # No attempt could start and still finish inside the lease.
        {"lease_seconds": ATTEMPT_TIMEOUT_SECONDS + LEASE_SAFETY_SECONDS},
    ],
)
def test_invalid_bounds_are_refused(mocker: MockerFixture, bounds: dict) -> None:
    options: dict[str, Any] = {
        "concurrency": 1,
        "poll_seconds": 1.0,
        "lease_seconds": 60.0,
    } | bounds
    with pytest.raises(ValueError, match="bounds"):
        WebhookDispatcher(
            Store(),  # ty: ignore[invalid-argument-type]
            _sender(mocker),
            retention=timedelta(days=7),
            **options,
        )


def test_loop_survives_logging_that_raises(mocker: MockerFixture) -> None:
    calls = threading.Semaphore(0)

    def broken(*_args: object, **_kwargs: object) -> None:
        calls.release()
        raise ValueError("log refused")

    mocker.patch("markweave.webhooks.dispatcher.log_event", side_effect=broken)
    store = Store()
    store.claim_error = AttributeError("private detail")
    dispatcher = _dispatcher(store, _sender(mocker))
    dispatcher.start()
    try:
        # Two reports prove the loop went round again after the first raised.
        assert calls.acquire(timeout=5)
        assert calls.acquire(timeout=5)
        assert dispatcher.running
    finally:
        dispatcher.stop()


def test_an_attempt_that_raises_frees_its_slot(mocker: MockerFixture) -> None:
    log = mocker.patch("markweave.webhooks.dispatcher.log_event")
    store = Store(
        [[_claimed("d1")], [_claimed("d2")]], RecordedOutcome(DeliveryState.SUCCEEDED)
    )
    delivered = threading.Event()
    record = store.record

    def record_or_fail(
        claimed: ClaimedDelivery, outcome: AttemptOutcome
    ) -> RecordedOutcome | None:
        if claimed.id == "d1":
            raise AttributeError("private detail")
        delivered.set()
        return record(claimed, outcome)

    mocker.patch.object(store, "record", side_effect=record_or_fail)
    sender = _sender(mocker, return_value=AttemptOutcome(True, False, status=200))
    dispatcher = _dispatcher(store, sender)
    dispatcher.start()
    try:
        assert delivered.wait(5)
    finally:
        dispatcher.stop()
    assert [identifier for identifier, _ in store.records] == ["d2"]
    assert (
        mocker.call(
            "webhook_dispatch_failed",
            level=logging.ERROR,
            error_code="unexpected_failure",
        )
        in log.call_args_list
    )
    assert "private detail" not in repr(log.call_args_list)


def test_deliveries_claimed_while_stopping_are_released(
    mocker: MockerFixture,
) -> None:
    claiming = threading.Event()
    resume = threading.Event()
    store = Store()

    def claim(*_args: object, **_kwargs: object) -> list[ClaimedDelivery]:
        claiming.set()
        assert resume.wait(5)
        return [_claimed("d1"), _claimed("d2")]

    mocker.patch.object(store, "claim", side_effect=claim)
    dispatcher = _dispatcher(store, _sender(mocker))
    dispatcher.start()
    assert claiming.wait(5)
    stopping = threading.Thread(target=dispatcher.stop)
    stopping.start()
    # ``running`` turns false only once the stop flag is set.
    while dispatcher.running:
        time.sleep(0.01)
    resume.set()
    stopping.join(10)
    assert sorted(store.released) == ["d1", "d2"]
    assert store.records == []
    WebhookSender.send.assert_not_called()  # ty: ignore[missing-attribute]


@pytest.mark.parametrize("stopping", [False, True])
def test_a_failed_submission_is_released_once_and_never_sent(
    mocker: MockerFixture, stopping: bool
) -> None:
    log = mocker.patch("markweave.webhooks.dispatcher.log_event")
    store = Store([[_claimed("d1"), _claimed("d2")]])
    dispatcher = _dispatcher(store, _sender(mocker))
    queued: list[tuple[Callable[[Any], None], Any]] = []

    def submit(function: Callable[[Any], None], attempt: object) -> None:
        # The work item is queued, then the executor fails to start a thread.
        queued.append((function, attempt))
        if stopping:
            dispatcher._stop.set()
        raise RuntimeError("cannot start a thread")

    dispatcher._executor = mocker.Mock(submit=mocker.Mock(side_effect=submit))
    assert dispatcher._fill(set()) == set()
    # d1 never started, so it is abandoned and handed back with d2.
    assert store.released == ["d1", "d2"]
    # Should the queued work item still run, it neither sends nor releases.
    function, attempt = queued[0]
    function(attempt)
    assert store.released == ["d1", "d2"]
    WebhookSender.send.assert_not_called()  # ty: ignore[missing-attribute]
    if stopping:
        log.assert_not_called()
    else:
        log.assert_called_once_with(
            "webhook_dispatch_failed",
            level=logging.ERROR,
            error_code="unexpected_failure",
        )


def test_a_submission_that_already_started_keeps_its_lease(
    mocker: MockerFixture,
) -> None:
    mocker.patch("markweave.webhooks.dispatcher.log_event")
    store = Store([[_claimed("d1")]], RecordedOutcome(DeliveryState.SUCCEEDED))
    outcome = AttemptOutcome(True, False, status=200)
    dispatcher = _dispatcher(store, _sender(mocker, return_value=outcome))

    def submit(function: Callable[[Any], None], attempt: object) -> None:
        # A worker runs the item before the executor reports its error.
        function(attempt)
        raise RuntimeError("cannot start a thread")

    dispatcher._executor = mocker.Mock(submit=mocker.Mock(side_effect=submit))
    assert dispatcher._fill(set()) == set()
    assert store.released == []
    assert store.records == [("d1", outcome)]


class QueueingExecutor:
    """Executor whose work items wait in its queue until run by hand."""

    def __init__(self) -> None:
        self.queued: list[tuple[Callable[[Any], None], Any]] = []
        self.shutdowns: list[tuple[bool, bool]] = []

    def submit(self, function: Callable[[Any], None], attempt: object) -> Future:
        self.queued.append((function, attempt))
        return Future()

    def shutdown(self, *, wait: bool, cancel_futures: bool) -> None:
        self.shutdowns.append((wait, cancel_futures))


def test_stop_releases_attempts_still_queued_in_the_executor(
    mocker: MockerFixture,
) -> None:
    store = Store([[_claimed("d1"), _claimed("d2")]])
    dispatcher = _dispatcher(store, _sender(mocker))
    executor = QueueingExecutor()
    dispatcher._executor = executor  # ty: ignore[invalid-assignment]
    assert len(dispatcher._fill(set())) == 2
    assert store.released == []
    dispatcher.stop()
    assert executor.shutdowns == [(True, True)]
    assert sorted(store.released) == ["d1", "d2"]
    # A cancelled work item that runs anyway neither sends nor releases again.
    for function, attempt in executor.queued:
        function(attempt)
    assert sorted(store.released) == ["d1", "d2"]
    assert store.records == []
    WebhookSender.send.assert_not_called()  # ty: ignore[missing-attribute]


def test_stop_leaves_an_attempt_that_won_the_start(mocker: MockerFixture) -> None:
    store = Store([[_claimed("d1")]])
    dispatcher = _dispatcher(store, _sender(mocker))
    # Without an executor nothing is claimed.
    assert dispatcher._fill(set()) == set()
    assert store.batches
    started = _Attempt(_claimed("d1"), 0.0)
    assert started.start()
    dispatcher._queued.add(started)
    dispatcher.stop()
    # The started attempt owns its lease and releases or records it itself.
    assert store.released == []
    assert not started.abandon()


def test_an_attempt_starting_after_stop_is_released_unsent(
    mocker: MockerFixture,
) -> None:
    store = Store([[_claimed("d1")]])
    dispatcher = _dispatcher(store, _sender(mocker))
    dispatcher._stop.set()
    assert dispatcher.run_once() == 1
    assert store.released == ["d1"]
    WebhookSender.send.assert_not_called()  # ty: ignore[missing-attribute]


def test_an_attempt_past_its_lease_deadline_is_released_unsent(
    mocker: MockerFixture,
) -> None:
    log = mocker.patch("markweave.webhooks.dispatcher.log_event")
    now = [1_000.0]
    store = Store(
        [[_claimed("d1"), _claimed("d2")]], RecordedOutcome(DeliveryState.SUCCEEDED)
    )
    lease = 60.0
    latest_start = lease - ATTEMPT_TIMEOUT_SECONDS - LEASE_SAFETY_SECONDS

    def slow(*_arguments: object) -> AttemptOutcome:
        # The first attempt ends exactly when the second could last start.
        now[0] += latest_start
        return AttemptOutcome(True, False, status=200)

    dispatcher = _dispatcher(
        store,
        _sender(mocker, side_effect=slow),
        lease_seconds=lease,
        monotonic=lambda: now[0],
    )
    assert dispatcher.run_once() == 2
    assert [identifier for identifier, _ in store.records] == ["d1"]
    assert store.released == ["d2"]
    assert WebhookSender.send.call_count == 1  # ty: ignore[missing-attribute]
    assert (
        mocker.call(
            "webhook_dispatch_failed", level=logging.WARNING, error_code="lease_lost"
        )
        in log.call_args_list
    )


def test_an_attempt_inside_its_lease_deadline_is_sent(mocker: MockerFixture) -> None:
    now = [1_000.0]
    store = Store([[_claimed("d1")]], RecordedOutcome(DeliveryState.SUCCEEDED))
    outcome = AttemptOutcome(True, False, status=200)
    dispatcher = _dispatcher(
        store,
        _sender(mocker, return_value=outcome),
        monotonic=lambda: now[0],
    )
    assert dispatcher.run_once() == 1
    assert store.records == [("d1", outcome)]


@pytest.mark.parametrize(
    ("error", "code", "level"),
    [
        (PersistenceError(), "persistence_failure", logging.WARNING),
        (AttributeError("private detail"), "unexpected_failure", logging.ERROR),
    ],
)
def test_a_failed_purge_never_blocks_claims(
    mocker: MockerFixture, error: Exception, code: str, level: int
) -> None:
    log = mocker.patch("markweave.webhooks.dispatcher.log_event")
    store = Store([[_claimed("d1")]], RecordedOutcome(DeliveryState.SUCCEEDED))
    purge = mocker.patch.object(store, "purge", side_effect=error)
    outcome = AttemptOutcome(True, False, status=200)
    dispatcher = _dispatcher(store, _sender(mocker, return_value=outcome))
    assert dispatcher.run_once() == 1
    assert store.records == [("d1", outcome)]
    # The failed run still waits a full interval before the next one.
    assert dispatcher.run_once() == 0
    assert purge.call_count == 1
    assert (
        mocker.call("webhook_dispatch_failed", level=level, error_code=code)
        in log.call_args_list
    )
    assert "private detail" not in repr(log.call_args_list)


def test_a_failed_release_is_reported(mocker: MockerFixture) -> None:
    log = mocker.patch("markweave.webhooks.dispatcher.log_event")
    store = Store([[_claimed("d1")]])
    mocker.patch.object(store, "release", side_effect=PersistenceError())
    dispatcher = _dispatcher(store, _sender(mocker))
    dispatcher._executor = mocker.Mock()
    dispatcher._stop.set()
    assert dispatcher._fill(set()) == set()
    log.assert_called_once_with(
        "webhook_dispatch_failed",
        level=logging.WARNING,
        error_code="persistence_failure",
    )
