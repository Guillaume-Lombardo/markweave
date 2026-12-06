"""D9 destination policy: URL shapes, operator ceilings, and the SSRF matrix."""

from __future__ import annotations

from ipaddress import ip_network

import pytest

from markweave.webhooks.destinations import (
    MAX_URL_LENGTH,
    WebhookDestinationPolicy,
    WebhookUrlError,
)

pytestmark = pytest.mark.unit

PUBLIC = WebhookDestinationPolicy()
PRIVATE = WebhookDestinationPolicy(
    allowed_ports=frozenset({443, 8080}),
    private_networks=(ip_network("10.20.0.0/16"), ip_network("fd12:3456::/32")),
    http_networks=(ip_network("10.20.30.0/24"),),
)


def test_public_https_url_keeps_its_query_and_shows_only_the_origin() -> None:
    url = PUBLIC.parse("HTTPS://Hooks.Example.com/receive?token=abc&x=1")
    assert url.scheme == "https"
    assert url.host == "hooks.example.com"
    assert url.port == 443
    assert url.target == "/receive?token=abc&x=1"
    assert url.origin() == "https://hooks.example.com"
    assert str(url) == "https://hooks.example.com/receive?token=abc&x=1"
    assert "hooks.example.com" not in repr(url)
    assert "token" not in repr(url)
    assert PUBLIC.parse("https://hooks.example.com").target == "/"


def test_non_default_ports_appear_in_the_origin() -> None:
    url = PRIVATE.parse("https://hooks.internal.example:8080/x")
    assert url.origin() == "https://hooks.internal.example:8080"
    plain = PRIVATE.parse("http://10.20.30.4:8080/x")
    assert not plain.secure
    assert plain.origin() == "http://10.20.30.4:8080"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("", "invalid"),
        ("https://hooks.example.com/" + "a" * MAX_URL_LENGTH, "invalid"),
        ("https://hooks.example.com/a b", "invalid"),
        ("https://hooks.example.com/é", "invalid"),
        ("https://hooks.example.com/\\x", "invalid"),
        ("https://hooks.example.com/#fragment", "invalid"),
        ("https://hooks.example.com:99999/", "invalid"),
        ("https://hooks.example.com:abc/", "invalid"),
        ("ftp://hooks.example.com/", "HTTPS"),
        ("http://hooks.example.com/", "HTTPS"),
        ("file:///etc/passwd", "HTTPS"),
        ("https://user:pass@hooks.example.com/", "host"),
        ("https://hooks.example.com@127.0.0.1/", "host"),
        ("https://[::1]/", "host"),
        ("https://[::ffff:127.0.0.1]/", "host"),
        ("https:///path", "host"),
        ("https://exa_mple.com/", "host"),
        ("https://2130706433/", "host"),
        ("https://0x7f000001/", "host"),
        ("https://127.1/", "host"),
        ("https://0177.0.0.1/", "host"),
        ("https://hooks.example.com:8443/", "port"),
        ("https:hooks.example.com", "host"),
    ],
)
def test_public_policy_refuses_unsafe_or_ambiguous_urls(
    value: str, message: str
) -> None:
    with pytest.raises(WebhookUrlError, match=message):
        PUBLIC.parse(value)


def test_canonical_ipv4_literals_are_checked_against_the_address_policy() -> None:
    assert PUBLIC.parse("https://93.184.216.34/").host == "93.184.216.34"
    assert PRIVATE.parse("https://10.20.1.2/").host == "10.20.1.2"
    for refused in (
        "https://127.0.0.1/",
        "https://169.254.169.254/latest",
        "https://100.100.100.200/",
        "https://203.0.113.9/",
        "https://10.1.2.3/",
        "https://0.0.0.0/",
    ):
        with pytest.raises(WebhookUrlError, match="host"):
            PUBLIC.parse(refused)


def test_plain_http_requires_configured_http_networks() -> None:
    assert PRIVATE.allows_plain_http
    assert not PUBLIC.allows_plain_http
    assert PRIVATE.parse("http://hooks.internal.example:8080/").scheme == "http"


def test_host_allowlist_accepts_exact_names_and_strict_subdomains() -> None:
    policy = WebhookDestinationPolicy(
        allowed_hosts=("hooks.example.com", "*.example.org")
    )
    assert policy.parse("https://hooks.example.com/").host == "hooks.example.com"
    assert policy.parse("https://a.b.example.org/").host == "a.b.example.org"
    for refused in (
        "https://example.org/",
        "https://evilexample.org/",
        "https://other.example.com/",
        "https://93.184.216.34/",
    ):
        with pytest.raises(WebhookUrlError, match="host"):
            policy.parse(refused)


@pytest.mark.parametrize(
    "settings",
    [
        {"allowed_ports": frozenset()},
        {"allowed_ports": frozenset({0})},
        {"allowed_ports": frozenset({70000})},
        {"allowed_hosts": ("Hooks.example.com",)},
        {"allowed_hosts": ("localhost",)},
        {"allowed_hosts": ("*.com.",)},
        {"allowed_hosts": ("10.0.0.1",)},
        {"allowed_hosts": ("**.example.com",)},
        {"private_networks": (ip_network("203.0.113.0/24"),)},
        {"private_networks": (ip_network("127.0.0.0/8"),)},
        {"private_networks": (ip_network("169.254.0.0/16"),)},
        {"private_networks": (ip_network("0.0.0.0/0"),)},
        {"http_networks": (ip_network("10.0.0.0/8"),)},
        {
            "private_networks": (ip_network("10.1.0.0/16"),),
            "http_networks": (ip_network("10.0.0.0/8"),),
        },
    ],
)
def test_operator_policy_refuses_unsafe_ceilings(settings: dict) -> None:
    with pytest.raises(ValueError, match="Webhook"):
        WebhookDestinationPolicy(**settings)


class _Settings:
    webhook_allowed_ports = (443, 8443)
    webhook_allowed_hosts = ("*.example.com",)
    webhook_private_networks = ("10.20.0.0/16",)
    webhook_http_networks = ("10.20.30.0/24",)


def test_policy_is_built_from_settings_and_rejects_malformed_networks() -> None:
    policy = WebhookDestinationPolicy.from_settings(_Settings())
    assert policy.allowed_ports == frozenset({443, 8443})
    assert policy.private_networks == (ip_network("10.20.0.0/16"),)
    assert policy.address_policy.refuse_special_purpose
    assert policy.address_policy.allow_global

    class Malformed(_Settings):
        webhook_private_networks = ("10.20.0.1/16",)

    with pytest.raises(ValueError, match="network is invalid"):
        WebhookDestinationPolicy.from_settings(Malformed())
