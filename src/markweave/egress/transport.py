"""Destination-pinned, bounded outbound HTTP transport.

Every application-initiated outbound HTTP request goes through this module. A
caller first resolves the destination with :func:`resolve_pinned`, which refuses
any answer outside the caller's address policy and returns an opaque
:class:`PinnedAddress`, and then sends one request to that exact address with
:func:`exchange`. ``exchange`` accepts only an address issued by
``resolve_pinned`` for the same host and port, and only a verifying TLS context;
plain HTTP is possible only for an address pinned inside networks the caller
explicitly opened to it. The connection never resolves the host name again, so a
DNS answer that changes between resolution and connection cannot redirect it.
Redirect responses are refused, and time, cancellation, and response size are
bounded.

The default address policy is an allowlist of networks the caller supplies and
refuses nothing on its own. A feature that accepts user-supplied destinations
opts into ``refuse_special_purpose``: loopback, link-local, metadata,
multicast, reserved, unspecified, shared, benchmarking, documentation, and
IPv6 transition addresses (IPv4-mapped, IPv4-compatible, NAT64, 6to4, and
Teredo, whose embedded IPv4 address is also checked) are then always refused.
Its allowlist may only re-open private ranges (:data:`PRIVATE_NETWORKS`), and
``allow_global`` admits globally routable addresses.
"""

from __future__ import annotations

import http.client
import ipaddress
import math
import os
import queue
import re
import socket
import ssl
import threading
import time
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network

IPAddress = IPv4Address | IPv6Address
IPNetwork = IPv4Network | IPv6Network
Resolver = Callable[[str, int], Sequence[str]]

HOST_PATTERN = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z"
)
MAX_PORT = 65535
_REDIRECT_MIN = 300
_REDIRECT_MAX = 400
_CANCEL_POLL_SECONDS = 0.05


class EgressPolicyError(ValueError):
    """A connection endpoint is outside the operator policy."""


class EgressUnavailableError(Exception):
    """The destination could not complete a bounded call."""


class EgressCapacityError(Exception):
    """Local outbound call or resolver capacity is exhausted."""


class EgressResponseError(Exception):
    """The destination returned an invalid or disallowed response."""


class EgressRedirectError(EgressResponseError):
    """The destination answered with a redirect, which is never followed."""


class EgressCancelledError(Exception):
    """A trusted caller cancelled the outbound operation."""


def _networks(*values: str) -> tuple[IPNetwork, ...]:
    return tuple(ipaddress.ip_network(value) for value in values)


# Always refused under ``refuse_special_purpose``; no allowlist re-opens them.
SPECIAL_PURPOSE_NETWORKS: tuple[IPNetwork, ...] = _networks(
    "0.0.0.0/8",  # unspecified and "this network"
    "100.64.0.0/10",  # shared address space (CGNAT), including 100.100.100.200
    "127.0.0.0/8",  # loopback
    "169.254.0.0/16",  # link-local, including 169.254.169.254 metadata
    "192.0.0.0/24",  # IETF protocol assignments, including 192.0.0.192 metadata
    "192.0.2.0/24",  # documentation
    "192.88.99.0/24",  # deprecated 6to4 relay anycast
    "198.18.0.0/15",  # benchmarking
    "198.51.100.0/24",  # documentation
    "203.0.113.0/24",  # documentation
    "224.0.0.0/4",  # multicast
    "240.0.0.0/4",  # reserved, including the limited broadcast address
    "::/96",  # unspecified, loopback, and IPv4-compatible
    "::ffff:0:0/96",  # IPv4-mapped
    "64:ff9b::/96",  # NAT64 well-known prefix
    "64:ff9b:1::/48",  # NAT64 local-use prefix
    "100::/64",  # discard-only
    "2001::/32",  # Teredo
    "2001:2::/48",  # benchmarking
    "2001:10::/28",  # deprecated ORCHID
    "2001:20::/28",  # ORCHIDv2
    "2001:db8::/32",  # documentation
    "2002::/16",  # 6to4
    "3fff::/20",  # documentation
    "5f00::/16",  # segment routing SIDs
    "fe80::/10",  # link-local
    "fec0::/10",  # deprecated site-local
    "ff00::/8",  # multicast
)
# Cloud metadata and host agent services, refused even where they are public
# or a range around them is re-opened.
METADATA_ADDRESSES: frozenset[IPAddress] = frozenset(
    ipaddress.ip_address(value)
    for value in (
        "100.100.100.200",  # Alibaba Cloud metadata
        "168.63.129.16",  # Azure WireServer and host agent
        "fd00:ec2::254",  # AWS metadata over IPv6
    )
)
# Non-global ranges that an explicit allowlist may re-open under
# ``refuse_special_purpose``: RFC 1918 and unique local.
PRIVATE_NETWORKS: tuple[IPNetwork, ...] = _networks(
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"
)
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")
_NAT64 = _networks("64:ff9b::/96", "64:ff9b:1::/48")
_IPV4_BITS = 32


def embedded_ipv4(address: IPAddress) -> IPv4Address | None:
    """Return the IPv4 address that an IPv6 transition form carries, if any."""

    if isinstance(address, IPv4Address):
        return None
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address.sixtofour is not None:
        return address.sixtofour
    if address.teredo is not None:
        return address.teredo[1]
    if address in _IPV4_COMPATIBLE or any(address in prefix for prefix in _NAT64):
        return IPv4Address(int(address) & ((1 << _IPV4_BITS) - 1))
    return None


def is_special_purpose(address: IPAddress) -> bool:
    """Return whether ``address`` is never a valid user-supplied destination."""

    embedded = embedded_ipv4(address)
    if embedded is not None and embedded != address and is_special_purpose(embedded):
        return True
    # ``is_reserved`` also covers IPv6 space that IANA has not allocated, which
    # Python may still report as global.
    return (
        address.is_reserved
        or address in METADATA_ADDRESSES
        or any(address in network for network in SPECIAL_PURPOSE_NETWORKS)
    )


def network_within(inner: IPNetwork, outer: IPNetwork) -> bool:
    """Return whether ``inner`` lies entirely inside ``outer`` (same IP version)."""

    return (
        inner.version == outer.version
        and int(outer.network_address) <= int(inner.network_address)
        and int(inner.broadcast_address) <= int(outer.broadcast_address)
    )


def is_private_network(network: IPNetwork) -> bool:
    """Return whether ``network`` lies entirely inside :data:`PRIVATE_NETWORKS`."""

    return any(network_within(network, private) for private in PRIVATE_NETWORKS)


@dataclass(frozen=True, slots=True)
class AddressPolicy:
    """Which resolved addresses a caller accepts, and which may use plain HTTP.

    Without ``refuse_special_purpose`` the policy is the exact ``allowed_networks``
    allowlist, and an empty allowlist is closed. With it, special-purpose
    addresses are always refused, ``allowed_networks`` may only re-open private
    ranges, ``allow_global`` admits globally routable addresses, and
    ``plain_http_networks`` names allowed private networks that may use HTTP.
    """

    allowed_networks: tuple[IPNetwork, ...]
    refuse_special_purpose: bool = False
    allow_global: bool = False
    plain_http_networks: tuple[IPNetwork, ...] = ()

    def __post_init__(self) -> None:
        networks = (*self.allowed_networks, *self.plain_http_networks)
        if any(not isinstance(value, (IPv4Network, IPv6Network)) for value in networks):
            raise ValueError("Address policy networks are invalid")
        if not self.refuse_special_purpose:
            if self.allow_global or self.plain_http_networks:
                raise ValueError(
                    "Global and plain HTTP destinations require special-purpose refusal"
                )
            return
        if any(not is_private_network(network) for network in networks):
            raise ValueError("Address policy may re-open only private networks")
        if any(
            not any(
                network_within(network, allowed) for allowed in self.allowed_networks
            )
            for network in self.plain_http_networks
        ):
            raise ValueError("Plain HTTP networks must be allowed networks")

    def admits(self, address: IPAddress) -> bool:
        if self.refuse_special_purpose and is_special_purpose(address):
            return False
        if any(address in network for network in self.allowed_networks):
            return True
        return (
            self.allow_global
            and address.is_global
            and not any(address in network for network in PRIVATE_NETWORKS)
        )

    def permits_plain_http(self, address: IPAddress) -> bool:
        return self.admits(address) and any(
            address in network for network in self.plain_http_networks
        )


_ISSUED: weakref.WeakSet[PinnedAddress] = weakref.WeakSet()
_ISSUER = object()


class PinnedAddress:
    """Opaque proof that ``resolve_pinned`` admitted one address for one authority.

    Only ``resolve_pinned`` issues instances; :func:`exchange` refuses anything
    else, including an address pinned for a different host or port. ``repr``
    names no host or address.
    """

    __slots__ = ("__weakref__", "_address", "_host", "_plain_http", "_port")

    def __init__(
        self,
        issuer: object,
        host: str,
        port: int,
        address: IPAddress,
        *,
        plain_http: bool,
    ) -> None:
        if issuer is not _ISSUER:
            raise TypeError("Pinned addresses are issued only by resolve_pinned")
        self._host = host
        self._port = port
        self._address = address
        self._plain_http = plain_http
        _ISSUED.add(self)

    @property
    def address(self) -> IPAddress:
        return self._address

    @property
    def plain_http(self) -> bool:
        """Whether the caller's policy opened this address to plain HTTP."""

        return self._plain_http

    def pins(self, host: str, port: int) -> bool:
        return self in _ISSUED and self._host == host and self._port == port

    def __setattr__(self, name: str, value: object) -> None:
        if hasattr(self, "_plain_http"):
            raise AttributeError("Pinned addresses are immutable")
        object.__setattr__(self, name, value)

    def __str__(self) -> str:
        return str(self._address)

    def __repr__(self) -> str:
        return "PinnedAddress(<pinned>)"


@dataclass(frozen=True, slots=True)
class EgressMessages:
    """Safe, content-free error messages a caller raises through this transport."""

    cancelled: str = "Outbound operation was cancelled"
    resolution_timed_out: str = "Destination resolution timed out"
    resolution_busy: str = "Destination resolution is busy"
    resolution_failed: str = "Destination resolution failed"
    unresolved: str = "Destination could not be resolved"
    address_not_allowed: str = "Destination address is not allowed"
    redirect: str = "Redirect is not allowed"
    unavailable: str = "Destination is unavailable"
    response_too_large: str = "Response exceeds its configured limit"
    timed_out: str = "Destination timed out"


DEFAULT_MESSAGES = EgressMessages()


@dataclass(frozen=True, slots=True)
class AllowedDestination:
    """One exact lowercase host name and port an operator allows."""

    host: str
    port: int

    def __post_init__(self) -> None:
        if self.host != self.host.lower() or not HOST_PATTERN.fullmatch(self.host):
            raise ValueError("Allowed destination host is invalid")
        if type(self.port) is not int or not 1 <= self.port <= MAX_PORT:
            raise ValueError("Allowed destination port is invalid")


@dataclass(frozen=True, slots=True)
class PinnedRequest:
    """One bounded request to a destination already pinned to ``address``.

    ``accepted_statuses`` set to ``None`` returns any non-redirect status with its
    bounded body; otherwise any other status raises ``EgressUnavailableError``
    before the body is read. ``discard_excess_response`` returns at most
    ``maximum_response_bytes`` of the body and leaves the rest unread instead of
    refusing a larger response.
    """

    host: str = field(repr=False)
    port: int
    address: PinnedAddress = field(repr=False)
    method: str
    path: str = field(repr=False)
    body: bytes = field(repr=False)
    headers: Mapping[str, str] = field(repr=False)
    maximum_response_bytes: int
    timeout_seconds: float
    accepted_statuses: frozenset[int] | None
    cancel_event: threading.Event | None = None
    messages: EgressMessages = DEFAULT_MESSAGES
    discard_excess_response: bool = False

    def __post_init__(self) -> None:
        if (
            not HOST_PATTERN.fullmatch(self.host)
            or type(self.port) is not int
            or not 1 <= self.port <= MAX_PORT
            or not self.path.startswith("/")
            or type(self.maximum_response_bytes) is not int
            or self.maximum_response_bytes <= 0
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("Outbound request bounds are invalid")


@dataclass(frozen=True, slots=True)
class PinnedResponse:
    status: int
    body: bytes = field(repr=False)


def raise_if_cancelled(
    cancel_event: threading.Event | None,
    messages: EgressMessages = DEFAULT_MESSAGES,
) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise EgressCancelledError(messages.cancelled)


def system_resolver(host: str, port: int) -> tuple[str, ...]:
    """Return the sorted IPv4 and IPv6 addresses the system resolver reports."""

    addresses: set[str] = set()
    for family, _, _, _, sockaddr in socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    ):
        if family in (socket.AF_INET, socket.AF_INET6):
            addresses.add(str(sockaddr[0]))
    return tuple(sorted(addresses))


def pin_address(
    addresses: Sequence[IPAddress],
    allowed_networks: Sequence[IPNetwork] | AddressPolicy,
    messages: EgressMessages = DEFAULT_MESSAGES,
) -> IPAddress:
    """Require every resolved address inside the policy; pick one.

    An empty answer, or an empty allowlist without ``allow_global``, is closed.
    Membership is exact per IP version, so an IPv4-mapped IPv6 address never
    matches an IPv4 network.
    """

    policy = _policy(allowed_networks)
    if not addresses or (not policy.allowed_networks and not policy.allow_global):
        raise EgressPolicyError(messages.address_not_allowed)
    if any(not policy.admits(address) for address in addresses):
        raise EgressPolicyError(messages.address_not_allowed)
    return sorted(addresses, key=lambda address: (address.version, int(address)))[0]


def _require_authority(host: str, port: int, messages: EgressMessages) -> None:
    if (
        not HOST_PATTERN.fullmatch(host)
        or type(port) is not int
        or not 1 <= port <= MAX_PORT
    ):
        raise EgressPolicyError(messages.address_not_allowed)


def _policy(value: Iterable[IPNetwork] | AddressPolicy) -> AddressPolicy:
    return value if isinstance(value, AddressPolicy) else AddressPolicy(tuple(value))


def resolve_pinned(  # noqa: PLR0913 - explicit resolution budget and policy
    host: str,
    port: int,
    *,
    resolver: Resolver,
    slots: threading.BoundedSemaphore,
    allowed_networks: Sequence[IPNetwork] | AddressPolicy,
    timeout: float,
    cancel_event: threading.Event | None = None,
    messages: EgressMessages = DEFAULT_MESSAGES,
) -> PinnedAddress:
    """Resolve once within ``timeout`` and one resolver slot, then pin an address.

    The resolver runs on a daemon thread that owns the slot until it returns, so
    a hung resolver keeps consuming capacity instead of being hidden.
    ``allowed_networks`` is either an exact allowlist or an :class:`AddressPolicy`.
    """

    policy = _policy(allowed_networks)
    _require_authority(host, port, messages)
    if not math.isfinite(timeout):
        raise ValueError("Resolution timeout must be finite")
    deadline = time.monotonic() + timeout
    if timeout <= 0:
        raise EgressUnavailableError(messages.resolution_timed_out)
    raise_if_cancelled(cancel_event, messages)
    if not slots.acquire(blocking=False):
        raise_if_cancelled(cancel_event, messages)
        raise EgressCapacityError(messages.resolution_busy)
    if cancel_event is not None and cancel_event.is_set():
        slots.release()
        raise EgressCancelledError(messages.cancelled)
    result: queue.Queue[Sequence[str] | Exception] = queue.Queue(maxsize=1)

    def work() -> None:
        try:
            result.put(resolver(host, port))
        except Exception as error:
            result.put(error)
        finally:
            slots.release()

    try:
        threading.Thread(target=work, daemon=True).start()
    except RuntimeError:
        slots.release()
        raise EgressUnavailableError(messages.resolution_failed) from None
    try:
        while True:
            raise_if_cancelled(cancel_event, messages)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise queue.Empty
            try:
                names = result.get(timeout=min(remaining, _CANCEL_POLL_SECONDS))
                break
            except queue.Empty:
                continue
        if isinstance(names, Exception):
            raise names
        addresses = tuple(ipaddress.ip_address(value) for value in names)
    except EgressCancelledError:
        raise
    except Exception:
        raise EgressUnavailableError(messages.unresolved) from None
    address = pin_address(addresses, policy, messages)
    raise_if_cancelled(cancel_event, messages)
    return PinnedAddress(
        _ISSUER, host, port, address, plain_http=policy.permits_plain_http(address)
    )


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to one fixed address while verifying the certificate for ``host``."""

    # ``http.client`` drops ``sock`` before reading a closing response's body;
    # this reference lets the deadline still interrupt that read.
    live_socket: socket.socket | None = None

    def __init__(  # noqa: PLR0913 - pinned destination and its bounds
        self,
        host: str,
        port: int,
        address: IPAddress,
        context: ssl.SSLContext,
        timeout: float,
        *,
        cancel_event: threading.Event | None = None,
        messages: EgressMessages = DEFAULT_MESSAGES,
    ) -> None:
        super().__init__(host, port, context=context, timeout=timeout)
        self._address = address
        self._tls_context = context
        self._cancel_event = cancel_event
        self._messages = messages

    def connect(self) -> None:
        raise_if_cancelled(self._cancel_event, self._messages)
        plain = socket.create_connection(
            (str(self._address), self.port), timeout=self.timeout
        )
        try:
            self.sock = self.live_socket = plain
            raise_if_cancelled(self._cancel_event, self._messages)
            secured = self._tls_context.wrap_socket(
                plain, server_hostname=self.host, do_handshake_on_connect=False
            )
            self.sock = self.live_socket = secured
            secured.do_handshake()
            raise_if_cancelled(self._cancel_event, self._messages)
        except Exception:
            plain.close()
            raise


class PinnedHTTPConnection(http.client.HTTPConnection):
    """Plain HTTP to one fixed address, for explicitly opened private networks."""

    live_socket: socket.socket | None = None

    def __init__(  # noqa: PLR0913 - pinned destination and its bounds
        self,
        host: str,
        port: int,
        address: IPAddress,
        timeout: float,
        *,
        cancel_event: threading.Event | None = None,
        messages: EgressMessages = DEFAULT_MESSAGES,
    ) -> None:
        super().__init__(host, port, timeout=timeout)
        self._address = address
        self._cancel_event = cancel_event
        self._messages = messages

    def connect(self) -> None:
        raise_if_cancelled(self._cancel_event, self._messages)
        plain = socket.create_connection(
            (str(self._address), self.port), timeout=self.timeout
        )
        self.sock = self.live_socket = plain
        try:
            raise_if_cancelled(self._cancel_event, self._messages)
        except EgressCancelledError:
            plain.close()
            raise


def verifies_destination(context: ssl.SSLContext) -> bool:
    """Return whether ``context`` verifies the certificate chain and host name."""

    return (
        context.verify_mode == ssl.CERT_REQUIRED
        and context.check_hostname
        and context.minimum_version >= ssl.TLSVersion.TLSv1_2
    )


def exchange(request: PinnedRequest, context: ssl.SSLContext | None) -> PinnedResponse:
    """Send one request to the pinned address and read a bounded response.

    The address must come from :func:`resolve_pinned` for this host and port.
    ``context`` must verify the certificate and host name; ``None`` sends plain
    HTTP and is accepted only for an address the caller's policy opened to it.
    Raises only the ``Egress*`` errors of this module: transport failures become
    ``EgressUnavailableError`` without their private detail.
    """

    messages = request.messages
    connection = _pinned_connection(request, context)
    headers = dict(request.headers)
    headers["Connection"] = "close"
    deadline = time.monotonic() + request.timeout_seconds
    timer = threading.Timer(request.timeout_seconds, _abort_connection, (connection,))
    timer.daemon = True
    completed = threading.Event()
    try:
        if request.cancel_event is not None:
            cancel_event = request.cancel_event

            def abort_on_cancel() -> None:
                while not completed.is_set():
                    if cancel_event.wait(_CANCEL_POLL_SECONDS):
                        _abort_connection(connection)
                        return

            threading.Thread(target=abort_on_cancel, daemon=True).start()
        timer.start()
        raise_if_cancelled(request.cancel_event, messages)
        connection.request(request.method, request.path, request.body, headers)
        response = connection.getresponse()
        if _REDIRECT_MIN <= response.status < _REDIRECT_MAX:
            raise EgressRedirectError(messages.redirect)
        if (
            request.accepted_statuses is not None
            and response.status not in request.accepted_statuses
        ):
            raise EgressUnavailableError(messages.unavailable)
        return PinnedResponse(
            response.status, _bounded_body(request, response, deadline)
        )
    except OSError, http.client.HTTPException, RuntimeError, ValueError:
        if request.cancel_event is not None and request.cancel_event.is_set():
            raise EgressCancelledError(messages.cancelled) from None
        raise EgressUnavailableError(messages.unavailable) from None
    finally:
        completed.set()
        timer.cancel()
        connection.close()


def _pinned_connection(
    request: PinnedRequest, context: ssl.SSLContext | None
) -> PinnedHTTPSConnection | PinnedHTTPConnection:
    messages = request.messages
    pinned = request.address
    if not isinstance(pinned, PinnedAddress) or not pinned.pins(
        request.host, request.port
    ):
        raise EgressPolicyError(messages.address_not_allowed)
    if context is None:
        if not pinned.plain_http:
            raise EgressPolicyError(messages.address_not_allowed)
        return PinnedHTTPConnection(
            request.host,
            request.port,
            pinned.address,
            request.timeout_seconds,
            cancel_event=request.cancel_event,
            messages=messages,
        )
    if not verifies_destination(context):
        raise EgressPolicyError("TLS context does not verify the destination")
    return PinnedHTTPSConnection(
        request.host,
        request.port,
        pinned.address,
        context,
        request.timeout_seconds,
        cancel_event=request.cancel_event,
        messages=messages,
    )


def _bounded_body(
    request: PinnedRequest, response: http.client.HTTPResponse, deadline: float
) -> bytes:
    messages = request.messages
    length = response.getheader("Content-Length")
    if (
        not request.discard_excess_response
        and length is not None
        and content_length_exceeds(length, request.maximum_response_bytes)
    ):
        raise EgressResponseError(messages.response_too_large)
    raw = response.read(request.maximum_response_bytes + 1)
    raise_if_cancelled(request.cancel_event, messages)
    if time.monotonic() > deadline:
        raise EgressUnavailableError(messages.timed_out)
    if len(raw) > request.maximum_response_bytes:
        if not request.discard_excess_response:
            raise EgressResponseError(messages.response_too_large)
        raw = raw[: request.maximum_response_bytes]
    return raw


def tls_context(
    *,
    ca_bundle: bytes | None = None,
    client_certificate: bytes | None = None,
    client_private_key: bytes | None = None,
) -> ssl.SSLContext:
    """Build a verifying TLS 1.2+ context; client keys never touch disk."""

    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if ca_bundle is not None:
        try:
            context.load_verify_locations(cadata=ca_bundle.decode("ascii"))
        except UnicodeDecodeError, ssl.SSLError:
            raise EgressPolicyError("Trusted CA bundle is invalid") from None
    if client_certificate is not None:
        if client_private_key is None:
            raise EgressPolicyError("Client private key is missing")
        if not hasattr(os, "memfd_create"):
            raise EgressPolicyError(
                "In-memory client certificate loading is unavailable"
            )
        cert_fd = os.memfd_create("egress-cert", os.MFD_CLOEXEC)
        key_fd = os.memfd_create("egress-key", os.MFD_CLOEXEC)
        try:
            os.write(cert_fd, client_certificate)
            os.write(key_fd, client_private_key)
            try:
                context.load_cert_chain(
                    f"/proc/self/fd/{cert_fd}", f"/proc/self/fd/{key_fd}"
                )
            except OSError, ssl.SSLError:
                raise EgressPolicyError("Client certificate is invalid") from None
        finally:
            os.close(cert_fd)
            os.close(key_fd)
    return context


def content_length_exceeds(value: str, limit: int) -> bool:
    """Compare a ``Content-Length`` header to ``limit`` without parsing huge ints."""

    if not value.isdecimal():
        return True
    normalized = value.lstrip("0") or "0"
    maximum = str(limit)
    return len(normalized) > len(maximum) or (
        len(normalized) == len(maximum) and normalized > maximum
    )


def _abort_connection(
    connection: PinnedHTTPSConnection | PinnedHTTPConnection,
) -> None:
    live = connection.live_socket or connection.sock
    if live is not None:
        with suppress(OSError):
            live.shutdown(socket.SHUT_RDWR)
    connection.close()
