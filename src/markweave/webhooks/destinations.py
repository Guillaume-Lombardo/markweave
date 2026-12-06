"""D9 webhook destination policy and endpoint URL validation.

Public HTTPS destinations on operator-allowed ports are the default. Private
destinations open only through operator CIDRs, and plain HTTP only for listed
private CIDRs. Special-purpose addresses stay closed in every configuration; the
shared egress transport enforces that on each resolved address, while this module
rejects URL shapes that could hide a destination before resolution.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urlsplit

from markweave.egress.transport import (
    HOST_PATTERN,
    MAX_PORT,
    AddressPolicy,
    IPNetwork,
    is_private_network,
    network_within,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

MAX_URL_LENGTH = 2048
_HTTPS_PORT = 443
_HTTP_PORT = 80
_VISIBLE_ASCII = frozenset(chr(code) for code in range(0x21, 0x7F))


class WebhookUrlError(ValueError):
    """An endpoint URL is outside the destination policy; the message is safe."""


class _PolicySettings(Protocol):
    @property
    def webhook_allowed_ports(self) -> tuple[int, ...]: ...

    @property
    def webhook_allowed_hosts(self) -> tuple[str, ...]: ...

    @property
    def webhook_private_networks(self) -> tuple[str, ...]: ...

    @property
    def webhook_http_networks(self) -> tuple[str, ...]: ...


@dataclass(frozen=True, slots=True)
class WebhookUrl:
    """A validated endpoint URL; only :meth:`origin` is safe to display."""

    scheme: str
    host: str = field(repr=False)
    port: int = field(repr=False)
    target: str = field(repr=False)

    @property
    def secure(self) -> bool:
        return self.scheme == "https"

    def origin(self) -> str:
        default = _HTTPS_PORT if self.secure else _HTTP_PORT
        suffix = "" if self.port == default else f":{self.port}"
        return f"{self.scheme}://{self.host}{suffix}"

    def __str__(self) -> str:
        return f"{self.origin()}{self.target}"


@dataclass(frozen=True, slots=True)
class WebhookDestinationPolicy:
    """Operator ceiling for endpoint URLs and the addresses they resolve to."""

    allowed_ports: frozenset[int] = frozenset({_HTTPS_PORT})
    allowed_hosts: tuple[str, ...] = ()
    private_networks: tuple[IPNetwork, ...] = ()
    http_networks: tuple[IPNetwork, ...] = ()
    address_policy: AddressPolicy = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.allowed_ports or any(
            type(port) is not int or not 1 <= port <= MAX_PORT
            for port in self.allowed_ports
        ):
            raise ValueError("Webhook allowed ports are invalid")
        for entry in self.allowed_hosts:
            name = entry.removeprefix("*.")
            if (
                entry != entry.lower()
                or not HOST_PATTERN.fullmatch(name)
                or "." not in name
                or _numeric_host(name)
            ):
                raise ValueError("Webhook allowed host is invalid")
        if any(not is_private_network(network) for network in self.private_networks):
            raise ValueError("Webhook private networks must be private ranges")
        if any(
            not any(network_within(network, outer) for outer in self.private_networks)
            for network in self.http_networks
        ):
            raise ValueError("Webhook HTTP networks must be listed private networks")
        object.__setattr__(
            self,
            "address_policy",
            AddressPolicy(
                self.private_networks,
                refuse_special_purpose=True,
                allow_global=True,
                plain_http_networks=self.http_networks,
            ),
        )

    @classmethod
    def from_settings(cls, settings: _PolicySettings) -> WebhookDestinationPolicy:
        return cls(
            allowed_ports=frozenset(settings.webhook_allowed_ports),
            allowed_hosts=tuple(settings.webhook_allowed_hosts),
            private_networks=_parse_networks(settings.webhook_private_networks),
            http_networks=_parse_networks(settings.webhook_http_networks),
        )

    @property
    def allows_plain_http(self) -> bool:
        return bool(self.http_networks)

    def host_allowed(self, host: str) -> bool:
        if not self.allowed_hosts:
            return True
        for entry in self.allowed_hosts:
            if entry.startswith("*."):
                if host.endswith(entry[1:]) and host != entry[2:]:
                    return True
            elif host == entry:
                return True
        return False

    def parse(self, value: str) -> WebhookUrl:
        """Validate one endpoint URL against the policy before any resolution."""

        if (
            not value
            or len(value) > MAX_URL_LENGTH
            or any(character not in _VISIBLE_ASCII for character in value)
            or "\\" in value
            or "#" in value
        ):
            raise WebhookUrlError("Webhook URL is invalid")
        try:
            parts = urlsplit(value)
            port = parts.port
        except ValueError:
            raise WebhookUrlError("Webhook URL is invalid") from None
        scheme = parts.scheme.lower()
        if scheme not in {"https", "http"}:
            raise WebhookUrlError("Webhook URL must use HTTPS")
        if scheme == "http" and not self.allows_plain_http:
            raise WebhookUrlError("Webhook URL must use HTTPS")
        if "@" in parts.netloc or "[" in parts.netloc:
            raise WebhookUrlError("Webhook URL host is not allowed")
        host = (parts.hostname or "").lower()
        if not HOST_PATTERN.fullmatch(host) or (
            _numeric_host(host)
            and (
                not _dotted_ipv4(host)
                or not self.address_policy.admits(ipaddress.IPv4Address(host))
            )
        ):
            raise WebhookUrlError("Webhook URL host is not allowed")
        resolved_port = (
            port if port is not None else _HTTPS_PORT if scheme == "https" else 80
        )
        if resolved_port not in self.allowed_ports:
            raise WebhookUrlError("Webhook URL port is not allowed")
        if not self.host_allowed(host):
            raise WebhookUrlError("Webhook URL host is not allowed")
        path = parts.path or "/"
        if not path.startswith("/"):
            raise WebhookUrlError("Webhook URL is invalid")
        target = f"{path}?{parts.query}" if parts.query else path
        return WebhookUrl(scheme, host, resolved_port, target)


def _parse_networks(values: Iterable[str]) -> tuple[IPNetwork, ...]:
    try:
        return tuple(ipaddress.ip_network(value, strict=True) for value in values)
    except TypeError, ValueError:
        raise ValueError("Webhook network is invalid") from None


def _numeric_host(host: str) -> bool:
    """Return whether the last label could make a resolver read an IP literal."""

    last = host.rsplit(".", 1)[-1]
    return last.isdigit() or last.startswith("0x")


def _dotted_ipv4(host: str) -> bool:
    """Accept only canonical four-part decimal IPv4 literals."""

    try:
        return str(ipaddress.IPv4Address(host)) == host
    except ValueError:
        return False
