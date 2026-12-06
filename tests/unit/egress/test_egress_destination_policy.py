"""Opt-in special-purpose refusal, pin issuance, and TLS context checks."""

from __future__ import annotations

import ssl
import threading
from collections.abc import Callable, Sequence
from ipaddress import IPv4Address, ip_address, ip_network
from typing import Any

import pytest
from pytest_mock import MockerFixture

from markweave.egress.transport import (
    AddressPolicy,
    EgressCancelledError,
    EgressPolicyError,
    EgressRedirectError,
    EgressResponseError,
    IPNetwork,
    PinnedAddress,
    PinnedHTTPConnection,
    PinnedRequest,
    embedded_ipv4,
    exchange,
    is_private_network,
    is_special_purpose,
    network_within,
    pin_address,
    resolve_pinned,
    tls_context,
    verifies_destination,
)

pytestmark = pytest.mark.unit

PUBLIC_ONLY = AddressPolicy((), refuse_special_purpose=True, allow_global=True)
PRIVATE_REOPENED = AddressPolicy(
    (
        ip_network("10.0.0.0/8"),
        ip_network("fc00::/7"),
        ip_network("192.168.0.0/16"),
        ip_network("172.16.0.0/12"),
    ),
    refuse_special_purpose=True,
    allow_global=True,
)

SPECIAL_PURPOSE = [
    "127.0.0.1",
    "127.255.255.254",
    "::1",
    "169.254.1.1",
    "169.254.169.254",
    "fe80::1",
    "fd00:ec2::254",
    "100.100.100.200",
    "168.63.129.16",
    "192.0.0.192",
    "0.0.0.0",  # noqa: S104 - a refused answer, not a bind address
    "0.1.2.3",
    "::",
    "224.0.0.1",
    "239.255.255.250",
    "ff02::1",
    "240.0.0.1",
    "255.255.255.255",
    "198.18.0.1",
    "198.19.255.255",
    "2001:2::1",
    "192.0.2.1",
    "198.51.100.1",
    "203.0.113.1",
    "2001:db8::1",
    "3fff::1",
    "192.88.99.1",
    "64:ff9b::808:808",
    "64:ff9b:1::1",
    "2002:808:808::1",
    "2001:0:4136:e378:8000:63bf:3fff:fdd2",
    "::ffff:8.8.8.8",
    "::ffff:127.0.0.1",
    "::ffff:169.254.169.254",
    "::8.8.8.8",
    "::127.0.0.1",
    "100::1",
    "2001:10::1",
    "2001:20::1",
    "fec0::1",
    "5f00::1",
    "100.64.0.1",
    "100.127.255.254",
    "::ffff:100.64.0.1",
    "100:0:0:1::1",  # reserved but reported global by Python
    "4000::1",  # unallocated but reported global by Python
]


@pytest.mark.parametrize("address", SPECIAL_PURPOSE)
def test_special_purpose_addresses_are_never_admitted(address: str) -> None:
    parsed = ip_address(address)
    assert is_special_purpose(parsed)
    assert not PUBLIC_ONLY.admits(parsed)
    assert not PRIVATE_REOPENED.admits(parsed)
    with pytest.raises(EgressPolicyError, match="address is not allowed"):
        pin_address([parsed], PRIVATE_REOPENED)


@pytest.mark.parametrize(
    "address",
    ["10.0.0.1", "172.16.0.1", "192.168.1.1", "fd12:3456::1"],
)
def test_private_addresses_need_an_explicit_allowlist(address: str) -> None:
    parsed = ip_address(address)
    assert not is_special_purpose(parsed)
    assert not PUBLIC_ONLY.admits(parsed)
    assert PRIVATE_REOPENED.admits(parsed)


@pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"])
def test_global_addresses_are_admitted_only_with_allow_global(address: str) -> None:
    parsed = ip_address(address)
    assert PUBLIC_ONLY.admits(parsed)
    assert not AddressPolicy(
        (ip_network("10.0.0.0/8"),), refuse_special_purpose=True
    ).admits(parsed)
    assert pin_address([parsed], PUBLIC_ONLY) == parsed


@pytest.mark.parametrize(
    ("address", "embedded"),
    [
        ("::ffff:127.0.0.1", "127.0.0.1"),
        ("2002:7f00:1::1", "127.0.0.1"),
        ("2001:0:4136:e378:8000:63bf:80ff:fffe", "127.0.0.1"),
        ("64:ff9b::a9fe:a9fe", "169.254.169.254"),
        ("64:ff9b:1::a9fe:a9fe", "169.254.169.254"),
        ("::7f00:1", "127.0.0.1"),
        ("2606:4700:4700::1111", None),
        ("8.8.8.8", None),
    ],
)
def test_embedded_ipv4_is_extracted_from_transition_forms(
    address: str, embedded: str | None
) -> None:
    expected = None if embedded is None else IPv4Address(embedded)
    assert embedded_ipv4(ip_address(address)) == expected


def test_embedded_special_purpose_ipv4_is_refused_even_outside_listed_ranges(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "markweave.egress.transport.SPECIAL_PURPOSE_NETWORKS",
        (ip_network("127.0.0.0/8"),),
    )
    assert is_special_purpose(ip_address("::ffff:127.0.0.1"))
    assert not is_special_purpose(ip_address("::ffff:8.8.8.8"))


@pytest.mark.parametrize(
    "networks",
    [
        ("0.0.0.0/0",),
        ("8.8.8.0/24",),
        ("169.254.0.0/16",),
        ("127.0.0.0/8",),
        ("::/0",),
        ("fe80::/10",),
        ("10.0.0.0/7",),
        ("100.64.0.0/10",),
    ],
)
def test_allowlist_may_reopen_only_private_networks(networks: Sequence[str]) -> None:
    with pytest.raises(ValueError, match="only private networks"):
        AddressPolicy(
            tuple(ip_network(value) for value in networks),
            refuse_special_purpose=True,
        )


def test_policy_shape_is_validated() -> None:
    with pytest.raises(ValueError, match="special-purpose refusal"):
        AddressPolicy((), allow_global=True)
    with pytest.raises(ValueError, match="special-purpose refusal"):
        AddressPolicy(
            (ip_network("10.0.0.0/8"),),
            plain_http_networks=(ip_network("10.0.0.0/8"),),
        )
    with pytest.raises(ValueError, match="Plain HTTP networks must be allowed"):
        AddressPolicy(
            (ip_network("10.1.0.0/16"),),
            refuse_special_purpose=True,
            plain_http_networks=(ip_network("10.2.0.0/16"),),
        )
    with pytest.raises(ValueError, match="networks are invalid"):
        AddressPolicy(
            ("10.0.0.0/8",),  # ty: ignore[invalid-argument-type]
            refuse_special_purpose=True,
        )


def test_network_helpers_respect_versions() -> None:
    assert network_within(ip_network("10.1.0.0/16"), ip_network("10.0.0.0/8"))
    assert not network_within(ip_network("10.0.0.0/7"), ip_network("10.0.0.0/8"))
    assert not network_within(ip_network("::/96"), ip_network("10.0.0.0/8"))
    assert is_private_network(ip_network("fd00::/8"))
    assert not is_private_network(ip_network("2001:db8::/32"))


def test_empty_policy_without_global_is_closed() -> None:
    closed = AddressPolicy((), refuse_special_purpose=True)
    with pytest.raises(EgressPolicyError):
        pin_address([ip_address("8.8.8.8")], closed)


def _pin(
    names: Sequence[str],
    policy: AddressPolicy | Sequence[IPNetwork],
    host: str = "hooks.example",
    port: int = 443,
) -> PinnedAddress:
    return resolve_pinned(
        host,
        port,
        resolver=lambda _host, _port: names,
        slots=threading.BoundedSemaphore(1),
        allowed_networks=policy,
        timeout=2,
    )


def _request(address: object, **changes: object) -> PinnedRequest:
    values: dict[str, Any] = {
        "host": "hooks.example",
        "port": 443,
        "address": address,
        "method": "POST",
        "path": "/hook?token=private",
        "body": b"{}",
        "headers": {},
        "maximum_response_bytes": 16,
        "timeout_seconds": 2,
        "accepted_statuses": None,
    }
    values.update(changes)
    return PinnedRequest(**values)


def test_resolve_pinned_marks_plain_http_only_inside_opened_networks() -> None:
    policy = AddressPolicy(
        (ip_network("10.0.0.0/8"),),
        refuse_special_purpose=True,
        allow_global=True,
        plain_http_networks=(ip_network("10.1.0.0/16"),),
    )
    assert _pin(["10.1.2.3"], policy).plain_http
    assert not _pin(["10.2.0.1"], policy).plain_http
    assert not _pin(["8.8.8.8"], policy).plain_http
    with pytest.raises(EgressPolicyError):
        _pin(["8.8.8.8", "10.1.2.3", "127.0.0.1"], policy)


@pytest.mark.parametrize(
    ("host", "port"), [("Bad_Host", 443), ("hooks.example", 0), ("a" * 300, 443)]
)
def test_resolve_pinned_refuses_an_invalid_authority(host: str, port: int) -> None:
    with pytest.raises(EgressPolicyError):
        _pin(["8.8.8.8"], PUBLIC_ONLY, host=host, port=port)


def test_pinned_address_is_opaque_and_bound_to_its_authority() -> None:
    pinned = _pin(["8.8.8.8"], PUBLIC_ONLY)
    assert str(pinned) == "8.8.8.8"
    assert pinned.address == ip_address("8.8.8.8")
    assert repr(pinned) == "PinnedAddress(<pinned>)"
    assert pinned.pins("hooks.example", 443)
    assert not pinned.pins("other.example", 443)
    assert not pinned.pins("hooks.example", 8443)
    with pytest.raises(AttributeError, match="immutable"):
        pinned._host = "other.example"  # type: ignore[misc]
    with pytest.raises(TypeError, match="issued only by resolve_pinned"):
        PinnedAddress(
            object(), "hooks.example", 443, ip_address("8.8.8.8"), plain_http=True
        )


def test_exchange_refuses_any_address_not_issued_for_the_request(
    mocker: MockerFixture,
) -> None:
    connect = mocker.patch("markweave.egress.transport.socket.create_connection")
    context = tls_context()
    forged = object.__new__(PinnedAddress)
    for address in (
        ip_address("8.8.8.8"),
        forged,
        _pin(["8.8.8.8"], PUBLIC_ONLY, host="other.example"),
        _pin(["8.8.8.8"], PUBLIC_ONLY, port=8443),
    ):
        with pytest.raises(EgressPolicyError, match="address is not allowed"):
            exchange(_request(address), context)
    connect.assert_not_called()


def test_exchange_refuses_plain_http_unless_the_pin_permits_it(
    mocker: MockerFixture,
) -> None:
    connect = mocker.patch("markweave.egress.transport.socket.create_connection")
    with pytest.raises(EgressPolicyError, match="address is not allowed"):
        exchange(_request(_pin(["8.8.8.8"], PUBLIC_ONLY)), None)
    connect.assert_not_called()


def _unverified() -> ssl.SSLContext:
    return ssl._create_unverified_context()  # noqa: S323 - asserted refusal


def _no_hostname() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.check_hostname = False
    return context


def _legacy_tls() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_1
    return context


@pytest.mark.parametrize("factory", [_unverified, _no_hostname, _legacy_tls])
def test_exchange_refuses_a_context_that_does_not_verify(
    factory: Callable[[], ssl.SSLContext], mocker: MockerFixture
) -> None:
    connect = mocker.patch("markweave.egress.transport.socket.create_connection")
    context = factory()
    assert not verifies_destination(context)
    with pytest.raises(EgressPolicyError, match="does not verify"):
        exchange(_request(_pin(["8.8.8.8"], PUBLIC_ONLY)), context)
    connect.assert_not_called()


def test_private_ca_context_still_verifies() -> None:
    assert verifies_destination(tls_context())


def test_request_repr_hides_destination_and_redirect_error_is_a_response_error() -> (
    None
):
    request = _request(_pin(["8.8.8.8"], PUBLIC_ONLY))
    assert "hooks.example" not in repr(request)
    assert "8.8.8.8" not in repr(request)
    assert "private" not in repr(request)
    assert issubclass(EgressRedirectError, EgressResponseError)


def test_plain_http_connection_closes_its_socket_when_cancelled(
    mocker: MockerFixture,
) -> None:
    plain = mocker.Mock()
    mocker.patch(
        "markweave.egress.transport.socket.create_connection", return_value=plain
    )

    class CancelOnSecondCheck(threading.Event):
        def __init__(self) -> None:
            super().__init__()
            self.checks = 0

        def is_set(self) -> bool:
            self.checks += 1
            return self.checks > 1

    connection = PinnedHTTPConnection(
        "hooks.example",
        80,
        ip_address("10.0.0.1"),
        1,
        cancel_event=CancelOnSecondCheck(),
    )
    with pytest.raises(EgressCancelledError):
        connection.connect()
    plain.close.assert_called_once()
