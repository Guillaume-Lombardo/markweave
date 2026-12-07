"""D9 special-purpose destination blocklist: one check per range and per form.

D9 always blocks loopback, link-local, metadata, multicast, reserved, and
unspecified addresses, including their IPv4-mapped IPv6 representations. Each
blocklisted range is refused under a policy that re-opens every private range,
in every IPv6 transition form, as a URL literal, and as a DNS answer that
rebinds between attempts.
"""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network, IPv6Address, ip_address, ip_network

import pytest
from pytest_mock import MockerFixture

from markweave.egress.transport import (
    METADATA_ADDRESSES,
    PRIVATE_NETWORKS,
    SPECIAL_PURPOSE_NETWORKS,
    IPAddress,
    IPNetwork,
    PinnedResponse,
    tls_context,
)
from markweave.webhooks.delivery import AttemptOutcome, DeliveryError, WebhookSender
from markweave.webhooks.destinations import WebhookDestinationPolicy, WebhookUrlError
from markweave.webhooks.signing import generate_secret

pytestmark = pytest.mark.unit

PUBLIC = WebhookDestinationPolicy()
# The widest operator policy: every private range open, plain HTTP included.
OPEN = WebhookDestinationPolicy(
    allowed_ports=frozenset({443, 80}),
    private_networks=PRIVATE_NETWORKS,
    http_networks=PRIVATE_NETWORKS,
)
IPV4_SPECIAL = tuple(
    network for network in SPECIAL_PURPOSE_NETWORKS if isinstance(network, IPv4Network)
)
# D9 categories and the ranges each one requires on the blocklist.
D9_REQUIRED: dict[str, tuple[str, ...]] = {
    "loopback": ("127.0.0.0/8", "::/96"),
    "link-local": ("169.254.0.0/16", "fe80::/10"),
    "metadata": ("169.254.0.0/16", "100.64.0.0/10", "192.0.0.0/24"),
    "multicast": ("224.0.0.0/4", "ff00::/8"),
    "reserved": ("240.0.0.0/4", "fec0::/10"),
    "unspecified": ("0.0.0.0/8", "::/96"),
    "ipv4-mapped": ("::ffff:0:0/96",),
}
SECRET = generate_secret()
D9_METADATA = ("169.254.169.254", "100.100.100.200", "168.63.129.16", "fd00:ec2::254")


def _samples(network: IPNetwork) -> tuple[IPAddress, ...]:
    """First, middle, and last address of a range."""

    middle = network.network_address + network.num_addresses // 2
    return network.network_address, middle, network.broadcast_address


def _identifier(value: object) -> str:
    return str(value)


@pytest.mark.parametrize(("category", "ranges"), D9_REQUIRED.items())
def test_every_d9_category_is_on_the_blocklist(
    category: str, ranges: tuple[str, ...]
) -> None:
    for value in ranges:
        assert ip_network(value) in SPECIAL_PURPOSE_NETWORKS, category


def test_d9_metadata_addresses_are_listed() -> None:
    for value in D9_METADATA:
        address = ip_address(value)
        assert address in METADATA_ADDRESSES or any(
            address in network for network in SPECIAL_PURPOSE_NETWORKS
        )


@pytest.mark.parametrize("network", SPECIAL_PURPOSE_NETWORKS, ids=_identifier)
def test_each_blocklisted_range_is_refused_even_with_private_ranges_open(
    network: IPNetwork,
) -> None:
    for address in _samples(network):
        assert not OPEN.address_policy.admits(address), address
        assert not OPEN.address_policy.permits_plain_http(address), address
        assert not PUBLIC.address_policy.admits(address), address


@pytest.mark.parametrize("address", sorted(METADATA_ADDRESSES, key=str), ids=str)
def test_each_metadata_address_is_refused_even_inside_an_open_range(
    address: IPAddress,
) -> None:
    assert not OPEN.address_policy.admits(address)
    assert not PUBLIC.address_policy.admits(address)


@pytest.mark.parametrize(
    "address", ["4000::1", "8000::1", "c000::1", "f000::1"], ids=str
)
def test_unallocated_ipv6_space_is_reserved_and_refused(address: str) -> None:
    assert not OPEN.address_policy.admits(ip_address(address))


def _transition_forms(address: IPAddress) -> dict[str, IPv6Address]:
    assert isinstance(address, IPv4Address)
    value = int(address)
    teredo_server = int(IPv4Address("65.54.227.120"))
    return {
        "mapped": IPv6Address((0xFFFF << 32) | value),
        "compatible": IPv6Address(value),
        "nat64": IPv6Address(int(IPv6Address("64:ff9b::")) | value),
        "nat64-local": IPv6Address(int(IPv6Address("64:ff9b:1::")) | value),
        "6to4": IPv6Address((0x2002 << 112) | (value << 80)),
        "teredo": IPv6Address(
            (0x20010000 << 96)
            | (teredo_server << 64)
            | (0xFFFF << 16 << 32)
            | (value ^ 0xFFFFFFFF)
        ),
    }


@pytest.mark.parametrize("network", IPV4_SPECIAL, ids=_identifier)
def test_each_ipv4_range_is_refused_in_every_ipv6_transition_form(
    network: IPv4Network,
) -> None:
    for address in _samples(network):
        for form, embedded in _transition_forms(address).items():
            assert not OPEN.address_policy.admits(embedded), (form, embedded)


def test_transition_forms_of_a_public_address_stay_refused_but_detectable() -> None:
    public = IPv4Address("93.184.216.34")
    assert PUBLIC.address_policy.admits(public)
    for form, embedded in _transition_forms(public).items():
        assert not PUBLIC.address_policy.admits(embedded), form


@pytest.mark.parametrize("network", IPV4_SPECIAL, ids=_identifier)
def test_each_ipv4_range_is_refused_as_a_url_literal(network: IPv4Network) -> None:
    for address in _samples(network):
        with pytest.raises(WebhookUrlError, match="host"):
            OPEN.parse(f"https://{address}/hook")


def test_public_destinations_remain_admitted() -> None:
    for value in ("93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"):
        assert PUBLIC.address_policy.admits(ip_address(value))
    assert PUBLIC.parse("https://93.184.216.34/hook").host == "93.184.216.34"


class _Rebinding:
    """Answers a public address first, then the rebound special address."""

    def __init__(self, rebound: IPAddress) -> None:
        self.answers = ["93.184.216.34", str(rebound)]

    def __call__(self, _host: str, _port: int) -> tuple[str, ...]:
        return (self.answers.pop(0),)


@pytest.mark.parametrize("network", SPECIAL_PURPOSE_NETWORKS, ids=_identifier)
def test_each_range_is_refused_when_dns_rebinds_to_it(
    mocker: MockerFixture, network: IPNetwork
) -> None:
    exchange = mocker.patch(
        "markweave.webhooks.delivery.exchange", return_value=PinnedResponse(204, b"")
    )
    _, middle, _ = _samples(network)
    sender = WebhookSender(OPEN, tls_context(), resolver=_Rebinding(middle))
    url = OPEN.parse("https://hooks.example.com/hook")
    first = sender.send(url, (SECRET,), "msg_1", b"{}")
    assert first.delivered
    second = sender.send(url, (SECRET,), "msg_1", b"{}")
    assert second == AttemptOutcome(
        False, False, error=DeliveryError.DESTINATION_NOT_ALLOWED
    )
    assert exchange.call_count == 1
