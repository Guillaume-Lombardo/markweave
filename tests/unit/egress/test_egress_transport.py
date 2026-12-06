"""Shared pinned transport: address policy, DNS pinning, bounds, and safe errors."""

from __future__ import annotations

import os
import socket
import ssl
import threading
import time
from collections.abc import Sequence
from dataclasses import replace
from ipaddress import ip_address, ip_network
from typing import Any

import pytest
from pytest_mock import MockerFixture

from markweave.egress.transport import (
    AllowedDestination,
    EgressCancelledError,
    EgressCapacityError,
    EgressMessages,
    EgressPolicyError,
    EgressUnavailableError,
    IPNetwork,
    PinnedAddress,
    PinnedHTTPSConnection,
    PinnedRequest,
    PinnedResponse,
    content_length_exceeds,
    exchange,
    pin_address,
    raise_if_cancelled,
    resolve_pinned,
    system_resolver,
    tls_context,
)

pytestmark = pytest.mark.unit

PUBLIC = (ip_network("203.0.113.0/24"), ip_network("2001:db8::/32"))


def _resolve(  # noqa: PLR0913 - mirrors resolve_pinned keywords
    names: Sequence[str],
    *,
    networks: Sequence[IPNetwork] = PUBLIC,
    slots: threading.BoundedSemaphore | None = None,
    timeout: float = 2,
    cancel_event: threading.Event | None = None,
    messages: EgressMessages | None = None,
) -> PinnedAddress:
    return resolve_pinned(
        "service.example",
        443,
        resolver=lambda _host, _port: names,
        slots=slots or threading.BoundedSemaphore(1),
        allowed_networks=networks,
        timeout=timeout,
        cancel_event=cancel_event,
        **({} if messages is None else {"messages": messages}),
    )


def _pinned(
    address: str, host: str = "service.example", port: int = 443
) -> PinnedAddress:
    return resolve_pinned(
        host,
        port,
        resolver=lambda _host, _port: (address,),
        slots=threading.BoundedSemaphore(1),
        allowed_networks=PUBLIC,
        timeout=2,
    )


BASE_REQUEST = PinnedRequest(
    host="service.example",
    port=443,
    address=_pinned("203.0.113.7"),
    method="POST",
    path="/hook?token=private",
    body=b"private body",
    headers={"Authorization": "private header"},
    maximum_response_bytes=16,
    timeout_seconds=2,
    accepted_statuses=None,
)


def _request(**changes: Any) -> PinnedRequest:
    return replace(BASE_REQUEST, **changes)


@pytest.mark.parametrize(
    ("host", "port"),
    [
        ("UPPER.example", 443),
        ("bad_host", 443),
        ("-leading.example", 443),
        ("service.example", 0),
        ("service.example", 65536),
        ("service.example", True),
    ],
)
def test_allowed_destination_rejects_invalid_authority(host: str, port: int) -> None:
    with pytest.raises(ValueError, match="Allowed destination"):
        AllowedDestination(host, port)


def test_allowed_destination_accepts_exact_lowercase_host() -> None:
    assert AllowedDestination("hooks.service.example", 8443).port == 8443


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "::1",
        "169.254.1.1",
        "fe80::1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "fc00::1",
        "169.254.169.254",
        "fd00:ec2::254",
        "100.100.100.200",
        "0.0.0.0",  # noqa: S104 - a refused answer, not a bind address
        "::",
        "224.0.0.1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "::ffff:203.0.113.5",
    ],
    ids=[
        "loopback-v4",
        "loopback-v6",
        "link-local-v4",
        "link-local-v6",
        "private-10",
        "private-172",
        "private-192",
        "unique-local-v6",
        "cloud-metadata-v4",
        "cloud-metadata-v6",
        "alibaba-metadata",
        "unspecified-v4",
        "unspecified-v6",
        "multicast",
        "mapped-loopback",
        "mapped-metadata",
        "mapped-allowed-v4",
    ],
)
def test_address_outside_allowed_networks_is_refused(address: str) -> None:
    with pytest.raises(EgressPolicyError, match="address is not allowed"):
        pin_address([ip_address(address)], PUBLIC)


def test_one_disallowed_answer_refuses_the_whole_resolution() -> None:
    with pytest.raises(EgressPolicyError):
        pin_address([ip_address("203.0.113.9"), ip_address("10.0.0.1")], PUBLIC)


def test_empty_answer_and_empty_allowlist_are_closed() -> None:
    with pytest.raises(EgressPolicyError):
        pin_address([], PUBLIC)
    with pytest.raises(EgressPolicyError):
        pin_address([ip_address("203.0.113.9")], ())


def test_pin_address_picks_lowest_ipv4_first_with_custom_message() -> None:
    answers = [
        ip_address("2001:db8::1"),
        ip_address("203.0.113.9"),
        ip_address("203.0.113.2"),
    ]
    assert pin_address(answers, PUBLIC) == ip_address("203.0.113.2")
    with pytest.raises(EgressPolicyError, match=r"^Webhook address refused$"):
        pin_address(
            [ip_address("10.0.0.1")],
            PUBLIC,
            EgressMessages(address_not_allowed="Webhook address refused"),
        )


def test_system_resolver_keeps_only_ip_addresses(mocker: MockerFixture) -> None:
    mocker.patch(
        "markweave.egress.transport.socket.getaddrinfo",
        return_value=[
            (socket.AF_INET, 0, 0, "", ("203.0.113.2", 443)),
            (socket.AF_INET6, 0, 0, "", ("2001:db8::1", 443, 0, 0)),
            (socket.AF_INET, 0, 0, "", ("203.0.113.2", 443)),
            (socket.AF_UNIX, 0, 0, "", "ignored"),
        ],
    )
    assert system_resolver("service.example", 443) == ("2001:db8::1", "203.0.113.2")


def test_resolve_pinned_returns_allowed_address_and_releases_slot() -> None:
    slots = threading.BoundedSemaphore(1)
    assert _resolve(["203.0.113.4"], slots=slots).address == ip_address("203.0.113.4")
    deadline = time.monotonic() + 2
    while not slots.acquire(blocking=False):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    slots.release()


@pytest.mark.parametrize("names", [["10.0.0.1"], ["127.0.0.1"], []])
def test_resolve_pinned_refuses_disallowed_answers(names: list[str]) -> None:
    with pytest.raises(EgressPolicyError, match="Destination address is not allowed"):
        _resolve(names)


def test_resolver_failure_and_malformed_answer_hide_detail() -> None:
    def fail(_host: str, _port: int) -> Sequence[str]:
        raise OSError("private resolver detail")

    with pytest.raises(EgressUnavailableError) as error:
        resolve_pinned(
            "service.example",
            443,
            resolver=fail,
            slots=threading.BoundedSemaphore(1),
            allowed_networks=PUBLIC,
            timeout=2,
        )
    assert str(error.value) == "Destination could not be resolved"
    with pytest.raises(EgressUnavailableError, match="could not be resolved"):
        _resolve(["not-an-address"])


def test_resolution_budget_busy_slot_and_thread_failure(mocker: MockerFixture) -> None:
    with pytest.raises(EgressUnavailableError, match="resolution timed out"):
        _resolve(["203.0.113.4"], timeout=0)
    slots = threading.BoundedSemaphore(1)
    assert slots.acquire(blocking=False)
    with pytest.raises(EgressCapacityError, match="resolution is busy"):
        _resolve(["203.0.113.4"], slots=slots)
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(EgressCancelledError):
        _resolve(["203.0.113.4"], slots=slots, cancel_event=cancelled)
    slots.release()
    mocker.patch(
        "markweave.egress.transport.threading.Thread.start",
        side_effect=RuntimeError("cannot start"),
    )
    with pytest.raises(EgressUnavailableError, match="resolution failed"):
        _resolve(["203.0.113.4"], slots=slots)
    assert slots.acquire(blocking=False)


def test_slow_resolver_times_out_and_keeps_its_slot() -> None:
    release = threading.Event()
    slots = threading.BoundedSemaphore(1)

    def slow(_host: str, _port: int) -> Sequence[str]:
        release.wait(timeout=2)
        return ["203.0.113.4"]

    try:
        with pytest.raises(EgressUnavailableError, match="could not be resolved"):
            resolve_pinned(
                "service.example",
                443,
                resolver=slow,
                slots=slots,
                allowed_networks=PUBLIC,
                timeout=0.05,
            )
        assert not slots.acquire(blocking=False)
    finally:
        release.set()


def test_cancellation_between_slot_and_start_releases_slot() -> None:
    class CancelOnAcquire(threading.Event):
        def __init__(self) -> None:
            super().__init__()
            self.checks = 0

        def is_set(self) -> bool:
            self.checks += 1
            return self.checks > 1

    slots = threading.BoundedSemaphore(1)
    with pytest.raises(EgressCancelledError, match=r"^Hook cancelled$"):
        _resolve(
            ["203.0.113.4"],
            slots=slots,
            cancel_event=CancelOnAcquire(),
            messages=EgressMessages(cancelled="Hook cancelled"),
        )
    assert slots.acquire(blocking=False)


def test_cancellation_during_resolution_is_prompt() -> None:
    started = threading.Event()
    release = threading.Event()
    cancelled = threading.Event()

    def slow(_host: str, _port: int) -> Sequence[str]:
        started.set()
        release.wait(timeout=2)
        return ["203.0.113.4"]

    outcome: list[BaseException] = []

    def call() -> None:
        try:
            resolve_pinned(
                "service.example",
                443,
                resolver=slow,
                slots=threading.BoundedSemaphore(1),
                allowed_networks=PUBLIC,
                timeout=2,
                cancel_event=cancelled,
            )
        except BaseException as error:
            outcome.append(error)

    worker = threading.Thread(target=call)
    worker.start()
    try:
        assert started.wait(timeout=1)
        cancelled.set()
        worker.join(timeout=1)
        assert not worker.is_alive()
        assert isinstance(outcome[0], EgressCancelledError)
    finally:
        release.set()
        worker.join(timeout=2)


def test_connection_uses_pinned_address_and_never_resolves_again(
    mocker: MockerFixture,
) -> None:
    answers = iter([["203.0.113.4"], ["10.0.0.1"]])
    calls = 0

    def rebinding(_host: str, _port: int) -> Sequence[str]:
        nonlocal calls
        calls += 1
        return next(answers)

    address = resolve_pinned(
        "service.example",
        443,
        resolver=rebinding,
        slots=threading.BoundedSemaphore(1),
        allowed_networks=PUBLIC,
        timeout=2,
    )
    lookup = mocker.patch("markweave.egress.transport.socket.getaddrinfo")
    connect = mocker.patch(
        "markweave.egress.transport.socket.create_connection",
        side_effect=ConnectionRefusedError("private socket detail"),
    )
    with pytest.raises(EgressUnavailableError) as error:
        exchange(_request(address=address), ssl.create_default_context())
    assert str(error.value) == "Destination is unavailable"
    assert connect.call_args.args[0] == ("203.0.113.4", 443)
    lookup.assert_not_called()
    assert calls == 1


def test_connection_sends_sni_for_host_and_closes_socket_on_tls_failure(
    mocker: MockerFixture,
) -> None:
    plain = mocker.Mock()
    mocker.patch(
        "markweave.egress.transport.socket.create_connection", return_value=plain
    )
    context = mocker.Mock()
    context.wrap_socket.return_value.do_handshake.side_effect = ssl.SSLError("bad")
    connection = PinnedHTTPSConnection(
        "service.example", 443, ip_address("203.0.113.4"), context, 1
    )
    with pytest.raises(ssl.SSLError):
        connection.connect()
    assert context.wrap_socket.call_args.kwargs["server_hostname"] == "service.example"
    plain.close.assert_called_once()


def test_cancelled_exchange_never_connects(mocker: MockerFixture) -> None:
    connect = mocker.patch("markweave.egress.transport.socket.create_connection")
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(EgressCancelledError):
        exchange(_request(cancel_event=cancelled), ssl.create_default_context())
    connect.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"host": "Service.example"},
        {"host": "203.0.113.7:443"},
        {"port": 0},
        {"port": 65536},
        {"port": True},
        {"path": "hook"},
        {"path": ""},
        {"maximum_response_bytes": 0},
        {"maximum_response_bytes": 1.5},
        {"timeout_seconds": 0},
        {"timeout_seconds": -1},
        {"timeout_seconds": float("inf")},
        {"timeout_seconds": float("nan")},
    ],
)
def test_request_requires_finite_positive_bounds(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="Outbound request bounds are invalid"):
        _request(**change)


@pytest.mark.parametrize("timeout", [float("inf"), float("nan")])
def test_resolution_requires_a_finite_budget(timeout: float) -> None:
    with pytest.raises(ValueError, match="must be finite"):
        _resolve(["203.0.113.4"], timeout=timeout)


def test_cancellation_during_transport_failure_hides_the_socket_error(
    mocker: MockerFixture,
) -> None:
    cancelled = threading.Event()

    def refuse(*_args: object, **_kwargs: object) -> object:
        cancelled.set()
        raise ConnectionRefusedError("private socket detail")

    mocker.patch(
        "markweave.egress.transport.socket.create_connection", side_effect=refuse
    )
    with pytest.raises(EgressCancelledError) as error:
        exchange(_request(cancel_event=cancelled), ssl.create_default_context())
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__


def test_request_and_response_repr_hide_content() -> None:
    request = _request()
    response = PinnedResponse(200, b"private response")
    assert "private" not in repr(request)
    assert "private" not in repr(response)


@pytest.mark.parametrize(
    ("value", "exceeds"),
    [
        ("16", False),
        ("0016", False),
        ("0", False),
        ("17", True),
        ("99", True),
        ("9" * 5000, True),
        ("-1", True),
        ("1e3", True),
        ("", True),
    ],
)
def test_content_length_comparison_is_bounded(value: str, exceeds: bool) -> None:
    assert content_length_exceeds(value, 16) is exceeds


def test_raise_if_cancelled_uses_caller_message() -> None:
    raise_if_cancelled(None)
    event = threading.Event()
    raise_if_cancelled(event)
    event.set()
    with pytest.raises(EgressCancelledError, match=r"^Outbound operation was"):
        raise_if_cancelled(event)
    with pytest.raises(EgressCancelledError, match=r"^Stopped$"):
        raise_if_cancelled(event, EgressMessages(cancelled="Stopped"))


def test_tls_context_verifies_and_rejects_invalid_material(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    with pytest.raises(EgressPolicyError, match="Trusted CA"):
        tls_context(ca_bundle=b"not a CA")
    with pytest.raises(EgressPolicyError, match="Trusted CA"):
        tls_context(ca_bundle=b"\xff")
    with pytest.raises(EgressPolicyError, match="private key is missing"):
        tls_context(client_certificate=b"cert")
    monkeypatch.delattr(os, "memfd_create", raising=False)
    with pytest.raises(EgressPolicyError, match="In-memory"):
        tls_context(client_certificate=b"cert", client_private_key=b"key")


@pytest.mark.requires_linux
def test_tls_context_rejects_invalid_client_certificate() -> None:
    with pytest.raises(EgressPolicyError, match="Client certificate is invalid"):
        tls_context(client_certificate=b"not a cert", client_private_key=b"not a key")
