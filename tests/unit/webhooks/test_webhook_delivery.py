"""One delivery attempt: SSRF matrix, DNS rebinding, signing, and outcome mapping."""

from __future__ import annotations

import ssl
import threading
from ipaddress import ip_network

import pytest
from pytest_mock import MockerFixture

from markweave.egress.transport import (
    EgressCancelledError,
    EgressCapacityError,
    EgressPolicyError,
    EgressRedirectError,
    EgressResponseError,
    EgressUnavailableError,
    PinnedRequest,
    PinnedResponse,
    tls_context,
)
from markweave.webhooks.delivery import (
    MAXIMUM_RESPONSE_BYTES,
    USER_AGENT,
    AttemptOutcome,
    DeliveryCancelledError,
    DeliveryError,
    WebhookSender,
    classify_status,
)
from markweave.webhooks.destinations import WebhookDestinationPolicy
from markweave.webhooks.signing import generate_secret, verify

pytestmark = pytest.mark.unit

POLICY = WebhookDestinationPolicy(
    allowed_ports=frozenset({443, 8080}),
    private_networks=(ip_network("10.20.0.0/16"), ip_network("fd12:3456::/32")),
    http_networks=(ip_network("10.20.30.0/24"),),
)
SECRET = generate_secret()
BODY = b'{"type":"webhook.test"}'
NOW = 1_800_000_000


class Resolver:
    """Programmable resolver returning successive answers for each call."""

    def __init__(self, *answers: tuple[str, ...]) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, int]] = []

    def __call__(self, host: str, port: int) -> tuple[str, ...]:
        self.calls.append((host, port))
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def _sender(resolver: Resolver) -> WebhookSender:
    return WebhookSender(
        POLICY, tls_context(), resolver=resolver, wall_clock=lambda: NOW
    )


def _send(sender: WebhookSender, url: str) -> AttemptOutcome:
    return sender.send(POLICY.parse(url), (SECRET,), "msg_1", BODY)


SPECIAL_PURPOSE_ANSWERS = [
    "127.0.0.1",
    "127.10.20.30",
    "0.0.0.0",  # noqa: S104 - refused destination, not a bind
    "169.254.169.254",
    "169.254.1.1",
    "100.100.100.200",
    "168.63.129.16",
    "224.0.0.1",
    "239.255.255.250",
    "240.0.0.1",
    "255.255.255.255",
    "192.0.0.8",
    "192.0.2.10",
    "198.18.0.1",
    "198.51.100.1",
    "203.0.113.1",
    "::1",
    "::",
    "::ffff:127.0.0.1",
    "::ffff:169.254.169.254",
    "::127.0.0.1",
    "64:ff9b::7f00:1",
    "64:ff9b:1::a9fe:a9fe",
    "2002:7f00:1::",
    "2001:0:4136:e378:8000:63bf:80ff:fffe",
    "fe80::1",
    "fec0::1",
    "ff02::1",
    "fd00:ec2::254",
    "2001:db8::1",
    "100::1",
]


@pytest.mark.parametrize("answer", SPECIAL_PURPOSE_ANSWERS)
def test_special_purpose_answers_are_refused_without_connecting(
    mocker: MockerFixture, answer: str
) -> None:
    exchange = mocker.patch("markweave.webhooks.delivery.exchange")
    outcome = _send(_sender(Resolver((answer,))), "https://hooks.example.com/x")
    assert outcome == AttemptOutcome(
        False, False, error=DeliveryError.DESTINATION_NOT_ALLOWED
    )
    exchange.assert_not_called()


@pytest.mark.parametrize(
    "answer",
    ["10.1.2.3", "172.16.0.1", "192.168.1.1", "fd00::1", "fc00::1"],
)
def test_private_answers_need_an_operator_cidr(
    mocker: MockerFixture, answer: str
) -> None:
    exchange = mocker.patch("markweave.webhooks.delivery.exchange")
    outcome = _send(_sender(Resolver((answer,))), "https://hooks.example.com/x")
    assert outcome.error is DeliveryError.DESTINATION_NOT_ALLOWED
    exchange.assert_not_called()


def test_one_special_answer_among_public_ones_refuses_the_attempt(
    mocker: MockerFixture,
) -> None:
    exchange = mocker.patch("markweave.webhooks.delivery.exchange")
    outcome = _send(
        _sender(Resolver(("93.184.216.34", "127.0.0.1"))),
        "https://hooks.example.com/x",
    )
    assert outcome.error is DeliveryError.DESTINATION_NOT_ALLOWED
    exchange.assert_not_called()


def test_dns_is_resolved_again_and_rebinding_is_refused_on_the_next_attempt(
    mocker: MockerFixture,
) -> None:
    exchange = mocker.patch(
        "markweave.webhooks.delivery.exchange",
        return_value=PinnedResponse(503, b""),
    )
    resolver = Resolver(("93.184.216.34",), ("169.254.169.254",))
    sender = _sender(resolver)
    first = _send(sender, "https://hooks.example.com/x")
    assert first == AttemptOutcome(
        False, True, status=503, error=DeliveryError.HTTP_STATUS
    )
    request: PinnedRequest = exchange.call_args.args[0]
    assert str(request.address) == "93.184.216.34"
    second = _send(sender, "https://hooks.example.com/x")
    assert second.error is DeliveryError.DESTINATION_NOT_ALLOWED
    assert resolver.calls == [("hooks.example.com", 443), ("hooks.example.com", 443)]
    assert exchange.call_count == 1


def test_request_is_signed_bounded_and_pinned(mocker: MockerFixture) -> None:
    exchange = mocker.patch(
        "markweave.webhooks.delivery.exchange",
        return_value=PinnedResponse(204, b""),
    )
    old = generate_secret()
    sender = _sender(Resolver(("93.184.216.34",)))
    outcome = sender.send(
        POLICY.parse("https://hooks.example.com/in?key=1"),
        (SECRET, old),
        "msg_signed",
        BODY,
    )
    assert outcome == AttemptOutcome(True, False, status=204)
    request, context = exchange.call_args.args
    assert isinstance(context, ssl.SSLContext)
    assert request.method == "POST"
    assert request.path == "/in?key=1"
    assert request.accepted_statuses is None
    assert request.discard_excess_response
    assert request.maximum_response_bytes == MAXIMUM_RESPONSE_BYTES
    assert 0 < request.timeout_seconds <= 10
    assert request.headers["User-Agent"] == USER_AGENT
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["webhook-timestamp"] == str(NOW)
    assert len(request.headers["webhook-signature"].split(" ")) == 2
    for secret in (SECRET, old):
        verify(secret, request.headers, BODY, now=NOW)


def test_plain_http_uses_no_tls_context_only_inside_http_networks(
    mocker: MockerFixture,
) -> None:
    exchange = mocker.patch(
        "markweave.webhooks.delivery.exchange",
        return_value=PinnedResponse(200, b""),
    )
    sender = _sender(Resolver(("10.20.30.4",)))
    assert _send(sender, "http://hooks.internal.example:8080/x").delivered
    request, context = exchange.call_args.args
    assert context is None
    assert request.address.plain_http


def test_plain_http_outside_http_networks_is_refused_by_the_transport() -> None:
    sender = _sender(Resolver(("10.20.40.4",)))
    outcome = _send(sender, "http://hooks.internal.example:8080/x")
    assert outcome.error is DeliveryError.DESTINATION_NOT_ALLOWED


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            EgressRedirectError("redirect"),
            AttemptOutcome(False, False, error=DeliveryError.REDIRECT),
        ),
        (
            EgressPolicyError("policy"),
            AttemptOutcome(False, False, error=DeliveryError.DESTINATION_NOT_ALLOWED),
        ),
        (
            EgressCapacityError("busy"),
            AttemptOutcome(False, True, error=DeliveryError.LOCAL_CAPACITY),
        ),
        (
            EgressUnavailableError("down"),
            AttemptOutcome(False, True, error=DeliveryError.DESTINATION_UNAVAILABLE),
        ),
        (
            EgressResponseError("large"),
            AttemptOutcome(False, True, error=DeliveryError.DESTINATION_UNAVAILABLE),
        ),
    ],
)
def test_transport_errors_map_to_content_free_outcomes(
    mocker: MockerFixture, error: Exception, expected: AttemptOutcome
) -> None:
    mocker.patch("markweave.webhooks.delivery.exchange", side_effect=error)
    sender = _sender(Resolver(("93.184.216.34",)))
    assert _send(sender, "https://hooks.example.com/x") == expected


def test_cancellation_is_raised_for_the_dispatcher_to_release(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "markweave.webhooks.delivery.exchange",
        side_effect=EgressCancelledError("cancelled"),
    )
    sender = _sender(Resolver(("93.184.216.34",)))
    with pytest.raises(DeliveryCancelledError):
        _send(sender, "https://hooks.example.com/x")
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(DeliveryCancelledError):
        sender.send(
            POLICY.parse("https://hooks.example.com/x"),
            (SECRET,),
            "msg_1",
            BODY,
            cancelled,
        )


def test_resolution_failure_and_exhausted_budget_are_retryable(
    mocker: MockerFixture,
) -> None:
    def failing(_host: str, _port: int) -> tuple[str, ...]:
        raise OSError("resolver detail")

    exchange = mocker.patch("markweave.webhooks.delivery.exchange")
    sender = WebhookSender(POLICY, tls_context(), resolver=failing)
    outcome = _send(sender, "https://hooks.example.com/x")
    assert outcome == AttemptOutcome(
        False, True, error=DeliveryError.DESTINATION_UNAVAILABLE
    )
    ticks = iter([0.0, 20.0])
    mocker.patch(
        "markweave.webhooks.delivery.monotonic", side_effect=lambda: next(ticks)
    )
    mocker.patch(
        "markweave.webhooks.delivery.resolve_pinned", return_value=mocker.sentinel.pin
    )
    outcome = _send(_sender(Resolver(("93.184.216.34",))), "https://h.example.com/")
    assert outcome.error is DeliveryError.DESTINATION_UNAVAILABLE
    exchange.assert_not_called()


@pytest.mark.parametrize(
    ("status", "delivered", "retryable"),
    [
        (200, True, False),
        (204, True, False),
        (299, True, False),
        (100, False, False),
        (400, False, False),
        (401, False, False),
        (404, False, False),
        (410, False, False),
        (408, False, True),
        (429, False, True),
        (500, False, True),
        (503, False, True),
        (599, False, True),
    ],
)
def test_status_classification_follows_d9(
    status: int, delivered: bool, retryable: bool
) -> None:
    outcome = classify_status(status)
    assert (outcome.delivered, outcome.retryable, outcome.status) == (
        delivered,
        retryable,
        status,
    )
    assert (outcome.error is None) is delivered


def test_sender_rejects_an_invalid_timeout() -> None:
    with pytest.raises(ValueError, match="timeout"):
        WebhookSender(POLICY, tls_context(), timeout_seconds=float("nan"))


@pytest.mark.parametrize("status", [0, 99, 600, 999])
def test_a_status_outside_http_is_unavailable_and_not_recorded(status: int) -> None:
    assert classify_status(status) == AttemptOutcome(
        False, True, error=DeliveryError.DESTINATION_UNAVAILABLE
    )
