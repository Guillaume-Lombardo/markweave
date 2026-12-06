"""Destination-pinned, bounded outbound HTTPS transport.

Every application-initiated outbound HTTP request goes through this module. A
caller first resolves the destination with :func:`resolve_pinned`, which refuses
any answer outside the operator's address networks, and then sends one request
to that exact address with :func:`exchange`. The connection never resolves the
host name again, so a DNS answer that changes between resolution and connection
cannot redirect it. Redirect responses are refused, and time, cancellation, and
response size are bounded.

The address policy is an allowlist of networks the caller supplies. It refuses
nothing on its own, so a feature that accepts user-supplied destinations must
also refuse special-purpose addresses (loopback, link-local, metadata,
multicast, reserved, unspecified, and IPv4 embedded in IPv6) before pinning.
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
from collections.abc import Callable, Mapping, Sequence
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


class EgressCancelledError(Exception):
    """A trusted caller cancelled the outbound operation."""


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
    before the body is read.
    """

    host: str
    port: int
    address: IPAddress
    method: str
    path: str = field(repr=False)
    body: bytes = field(repr=False)
    headers: Mapping[str, str] = field(repr=False)
    maximum_response_bytes: int
    timeout_seconds: float
    accepted_statuses: frozenset[int] | None
    cancel_event: threading.Event | None = None
    messages: EgressMessages = DEFAULT_MESSAGES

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
    allowed_networks: Sequence[IPNetwork],
    messages: EgressMessages = DEFAULT_MESSAGES,
) -> IPAddress:
    """Require every resolved address inside an allowed network; pick one.

    An empty answer or an empty allowlist is closed. Membership is exact per IP
    version, so an IPv4-mapped IPv6 address never matches an IPv4 network.
    """

    if not addresses or not allowed_networks:
        raise EgressPolicyError(messages.address_not_allowed)
    if any(
        not any(address in network for network in allowed_networks)
        for address in addresses
    ):
        raise EgressPolicyError(messages.address_not_allowed)
    return sorted(addresses, key=lambda address: (address.version, int(address)))[0]


def resolve_pinned(  # noqa: PLR0913 - explicit resolution budget and policy
    host: str,
    port: int,
    *,
    resolver: Resolver,
    slots: threading.BoundedSemaphore,
    allowed_networks: Sequence[IPNetwork],
    timeout: float,
    cancel_event: threading.Event | None = None,
    messages: EgressMessages = DEFAULT_MESSAGES,
) -> IPAddress:
    """Resolve once within ``timeout`` and one resolver slot, then pin an address.

    The resolver runs on a daemon thread that owns the slot until it returns, so
    a hung resolver keeps consuming capacity instead of being hidden.
    """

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
    address = pin_address(addresses, allowed_networks, messages)
    raise_if_cancelled(cancel_event, messages)
    return address


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to one fixed address while verifying the certificate for ``host``."""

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
            self.sock = plain
            raise_if_cancelled(self._cancel_event, self._messages)
            secured = self._tls_context.wrap_socket(
                plain, server_hostname=self.host, do_handshake_on_connect=False
            )
            self.sock = secured
            secured.do_handshake()
            raise_if_cancelled(self._cancel_event, self._messages)
        except Exception:
            plain.close()
            raise


def exchange(request: PinnedRequest, context: ssl.SSLContext) -> PinnedResponse:
    """Send one request to the pinned address and read a bounded response.

    Raises only the ``Egress*`` errors of this module: transport failures become
    ``EgressUnavailableError`` without their private detail.
    """

    messages = request.messages
    headers = dict(request.headers)
    headers["Connection"] = "close"
    connection = PinnedHTTPSConnection(
        request.host,
        request.port,
        request.address,
        context,
        request.timeout_seconds,
        cancel_event=request.cancel_event,
        messages=messages,
    )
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
            raise EgressResponseError(messages.redirect)
        if (
            request.accepted_statuses is not None
            and response.status not in request.accepted_statuses
        ):
            raise EgressUnavailableError(messages.unavailable)
        length = response.getheader("Content-Length")
        if length is not None and content_length_exceeds(
            length, request.maximum_response_bytes
        ):
            raise EgressResponseError(messages.response_too_large)
        raw = response.read(request.maximum_response_bytes + 1)
        raise_if_cancelled(request.cancel_event, messages)
        if time.monotonic() > deadline:
            raise EgressUnavailableError(messages.timed_out)
        if len(raw) > request.maximum_response_bytes:
            raise EgressResponseError(messages.response_too_large)
        return PinnedResponse(response.status, raw)
    except OSError, http.client.HTTPException, RuntimeError, ValueError:
        if request.cancel_event is not None and request.cancel_event.is_set():
            raise EgressCancelledError(messages.cancelled) from None
        raise EgressUnavailableError(messages.unavailable) from None
    finally:
        completed.set()
        timer.cancel()
        connection.close()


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


def _abort_connection(connection: PinnedHTTPSConnection) -> None:
    if connection.sock is not None:
        with suppress(OSError):
            connection.sock.shutdown(socket.SHUT_RDWR)
    connection.close()
