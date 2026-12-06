"""Destination-pinned, bounded OpenAI-compatible HTTPS egress.

The connection, DNS pinning, redirect refusal, and response bounds come from the
shared transport in ``markweave.egress.transport``; this module adds Composer's
endpoint rules, credentials, limits, and OpenAI-compatible request shapes.
"""

from __future__ import annotations

import http.client
import json
import math
import re
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import IPv4Network, IPv6Network
from typing import Any
from urllib.parse import SplitResult, urlsplit

from markweave.composer.secrets import PlainCredentials
from markweave.egress.transport import (
    HOST_PATTERN,
    MAX_PORT,
    AllowedDestination,
    EgressCancelledError,
    EgressCapacityError,
    EgressMessages,
    EgressPolicyError,
    EgressResponseError,
    EgressUnavailableError,
    IPNetwork,
    PinnedAddress,
    PinnedRequest,
    Resolver,
    exchange,
    raise_if_cancelled,
    resolve_pinned,
    tls_context,
)
from markweave.egress.transport import system_resolver as _system_resolver

_PATH_RE = re.compile(r"/[A-Za-z0-9._~/-]*\Z")
_MIN_VISIBLE_ASCII = 33
_MAX_VISIBLE_ASCII = 126
_ACCEPTED_STATUSES = frozenset({200})
_MESSAGES = EgressMessages(
    cancelled="Model operation was cancelled",
    resolution_timed_out="Model destination resolution timed out",
    resolution_busy="Model destination resolution is busy",
    resolution_failed="Model destination resolution failed",
    unresolved="Model destination could not be resolved",
    address_not_allowed="Model destination address is not allowed",
    redirect="Provider redirect is not allowed",
    unavailable="Model provider is unavailable",
    response_too_large="Provider response exceeds its configured limit",
    timed_out="Model provider timed out",
)


@dataclass(frozen=True, slots=True)
class ConnectionPolicy:
    """Explicit operator limits; an empty allowlist is closed."""

    destinations: frozenset[AllowedDestination]
    allowed_networks: tuple[IPNetwork, ...]
    maximum_request_bytes: int
    maximum_response_bytes: int
    maximum_models: int
    maximum_model_name_length: int
    maximum_credential_bytes: int
    maximum_output_tokens: int
    maximum_concurrent_calls: int
    maximum_allowed_users: int
    timeout_seconds: float

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, AllowedDestination) for value in self.destinations
        ):
            raise ValueError("Composer destinations are invalid")
        if any(
            not isinstance(value, (IPv4Network, IPv6Network))
            for value in self.allowed_networks
        ):
            raise ValueError("Composer address networks are invalid")
        limits = (
            self.maximum_request_bytes,
            self.maximum_response_bytes,
            self.maximum_models,
            self.maximum_model_name_length,
            self.maximum_credential_bytes,
            self.maximum_output_tokens,
            self.maximum_concurrent_calls,
            self.maximum_allowed_users,
        )
        if any(type(value) is not int or value <= 0 for value in limits):
            raise ValueError("Composer limits must be positive integers")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("Composer timeout must be positive and finite")


@dataclass(frozen=True, slots=True)
class ValidatedEndpoint:
    host: str
    port: int
    base_path: str


@dataclass(frozen=True, slots=True)
class _ExchangePayload:
    credentials: PlainCredentials
    method: str
    suffix: str
    encoded: bytes
    policy: ConnectionPolicy
    timeout_seconds: float
    cancel_event: threading.Event | None


def validate_endpoint(url: str, policy: ConnectionPolicy) -> ValidatedEndpoint:
    """Require exact scheme, authority, path, host, and port policy."""

    if not url or url.strip() != url or any(ord(c) < _MIN_VISIBLE_ASCII for c in url):
        raise EgressPolicyError("Connection endpoint is invalid")
    try:
        parsed: SplitResult = urlsplit(url)
        port = 443 if parsed.port is None else parsed.port
    except ValueError:
        raise EgressPolicyError("Connection endpoint is invalid") from None
    host = parsed.hostname
    if (
        parsed.scheme != "https"
        or host is None
        or host != host.lower()
        or not HOST_PATTERN.fullmatch(host)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not parsed.netloc
        or parsed.netloc.endswith(":")
        or not 1 <= port <= MAX_PORT
        or AllowedDestination(host, port) not in policy.destinations
    ):
        raise EgressPolicyError("Connection endpoint is not allowed")
    path = parsed.path.rstrip("/")
    if path and (
        not _PATH_RE.fullmatch(path)
        or any(part in {".", ".."} for part in path.split("/"))
        or "//" in path
    ):
        raise EgressPolicyError("Connection endpoint path is invalid")
    return ValidatedEndpoint(host, port, path)


class ConnectionEgress:
    """One backend-only egress gate with independent DNS checks per request."""

    def __init__(
        self,
        policy: ConnectionPolicy,
        resolver: Resolver | None = None,
        *,
        policy_provider: Callable[[], ConnectionPolicy] | None = None,
    ) -> None:
        self._base_policy = policy
        self._policy_provider = policy_provider
        self._resolver = resolver or _system_resolver
        self._slots = threading.BoundedSemaphore(policy.maximum_concurrent_calls)
        self._resolver_slots = threading.BoundedSemaphore(
            policy.maximum_concurrent_calls
        )

    @property
    def policy(self) -> ConnectionPolicy:
        return self._policy_provider() if self._policy_provider else self._base_policy

    def discover_models(
        self,
        endpoint_url: str,
        credentials: PlainCredentials,
        *,
        cancel_event: threading.Event | None = None,
    ) -> tuple[str, ...]:
        payload = self._request(
            endpoint_url,
            credentials,
            "GET",
            "/models",
            None,
            cancel_event=cancel_event,
        )
        entries = payload.get("data")
        if not isinstance(entries, list) or len(entries) > self.policy.maximum_models:
            raise EgressResponseError("Provider model list is invalid")
        models: list[str] = []
        for entry in entries:
            if not isinstance(entry, dict) or not _valid_model(
                entry.get("id"), self.policy.maximum_model_name_length
            ):
                raise EgressResponseError("Provider model list is invalid")
            models.append(entry["id"])
        _raise_if_cancelled(cancel_event)
        return tuple(dict.fromkeys(models))

    def chat(  # noqa: PLR0913 - cancellation is an explicit call contract
        self,
        endpoint_url: str,
        credentials: PlainCredentials,
        *,
        model: str,
        messages: list[dict[str, str]],
        max_output_tokens: int,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        _raise_if_cancelled(cancel_event)
        if not _valid_model(model, self.policy.maximum_model_name_length):
            raise EgressPolicyError("Selected model is invalid")
        if (
            type(max_output_tokens) is not int
            or not 1 <= max_output_tokens <= self.policy.maximum_output_tokens
        ):
            raise EgressPolicyError("Output token limit is invalid")
        if not messages or any(
            not isinstance(item, dict)
            or set(item) != {"role", "content"}
            or item["role"] not in {"system", "user", "assistant"}
            or not isinstance(item["content"], str)
            for item in messages
        ):
            raise EgressPolicyError("Model messages are invalid")
        body = {
            "model": model,
            "messages": messages,
            "max_tokens": max_output_tokens,
            "stream": False,
        }
        response = self._request(
            endpoint_url,
            credentials,
            "POST",
            "/chat/completions",
            body,
            cancel_event=cancel_event,
        )
        choices = response.get("choices")
        if (
            not isinstance(choices, list)
            or len(choices) != 1
            or not isinstance(choices[0], dict)
            or not isinstance(choices[0].get("message"), dict)
            or not isinstance(choices[0]["message"].get("content"), str)
        ):
            raise EgressResponseError("Provider completion is invalid")
        _raise_if_cancelled(cancel_event)
        return response

    def _request(  # noqa: PLR0913 - bounded request and cancellation parameters
        self,
        endpoint_url: str,
        credentials: PlainCredentials,
        method: str,
        suffix: str,
        body: dict[str, Any] | None,
        *,
        cancel_event: threading.Event | None,
    ) -> dict[str, Any]:
        _raise_if_cancelled(cancel_event)
        policy = self.policy
        endpoint = validate_endpoint(endpoint_url, policy)
        try:
            encoded = (
                json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode(
                    "utf-8"
                )
                if body is not None
                else b""
            )
        except UnicodeEncodeError:
            raise EgressPolicyError("Model request is invalid") from None
        if len(encoded) > policy.maximum_request_bytes:
            raise EgressPolicyError("Model request exceeds its configured limit")
        _validate_credential_sizes(credentials, policy.maximum_credential_bytes)
        deadline = time.monotonic() + policy.timeout_seconds
        _raise_if_cancelled(cancel_event)
        if not self._slots.acquire(blocking=False):
            _raise_if_cancelled(cancel_event)
            raise EgressCapacityError("Model connection is busy")
        try:
            _raise_if_cancelled(cancel_event)
            address = self._resolve(
                endpoint,
                timeout=deadline - time.monotonic(),
                cancel_event=cancel_event,
                policy=policy,
            )
            _raise_if_cancelled(cancel_event)
            context = _tls_context(credentials)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise EgressUnavailableError("Model provider timed out")
            raw = _exchange(
                endpoint,
                address,
                context,
                _ExchangePayload(
                    credentials,
                    method,
                    suffix,
                    encoded,
                    policy,
                    remaining,
                    cancel_event,
                ),
            )
        except OSError, ssl.SSLError, http.client.HTTPException:
            _raise_if_cancelled(cancel_event)
            raise EgressUnavailableError("Model provider is unavailable") from None
        except ValueError as error:
            _raise_if_cancelled(cancel_event)
            if isinstance(error, EgressPolicyError):
                raise
            raise EgressUnavailableError("Model provider is unavailable") from None
        finally:
            self._slots.release()
        _raise_if_cancelled(cancel_event)
        try:
            parsed = json.loads(raw)
        except UnicodeDecodeError, json.JSONDecodeError:
            raise EgressResponseError("Provider response is invalid") from None
        if not isinstance(parsed, dict):
            raise EgressResponseError("Provider response is invalid")
        _raise_if_cancelled(cancel_event)
        return parsed

    def _resolve(
        self,
        endpoint: ValidatedEndpoint,
        *,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
        policy: ConnectionPolicy | None = None,
    ) -> PinnedAddress:
        effective_policy = policy or self.policy
        return resolve_pinned(
            endpoint.host,
            endpoint.port,
            resolver=self._resolver,
            slots=self._resolver_slots,
            allowed_networks=effective_policy.allowed_networks,
            timeout=effective_policy.timeout_seconds if timeout is None else timeout,
            cancel_event=cancel_event,
            messages=_MESSAGES,
        )


def _exchange(
    endpoint: ValidatedEndpoint,
    address: PinnedAddress,
    context: ssl.SSLContext,
    payload: _ExchangePayload,
) -> bytes:
    headers = {"Accept": "application/json", "Connection": "close"}
    if payload.credentials.api_key is not None:
        try:
            key = payload.credentials.api_key.decode("ascii")
        except UnicodeDecodeError:
            raise EgressPolicyError("API credential is invalid") from None
        if any(
            ord(char) < _MIN_VISIBLE_ASCII or ord(char) > _MAX_VISIBLE_ASCII
            for char in key
        ):
            raise EgressPolicyError("API credential is invalid")
        headers["Authorization"] = f"Bearer {key}"
    if payload.method == "POST":
        headers["Content-Type"] = "application/json"
    return exchange(
        PinnedRequest(
            host=endpoint.host,
            port=endpoint.port,
            address=address,
            method=payload.method,
            path=endpoint.base_path + payload.suffix,
            body=payload.encoded,
            headers=headers,
            maximum_response_bytes=payload.policy.maximum_response_bytes,
            timeout_seconds=payload.timeout_seconds,
            accepted_statuses=_ACCEPTED_STATUSES,
            cancel_event=payload.cancel_event,
            messages=_MESSAGES,
        ),
        context,
    ).body


def _raise_if_cancelled(cancel_event: threading.Event | None) -> None:
    raise_if_cancelled(cancel_event, _MESSAGES)


def _valid_model(value: object, maximum_length: int) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= maximum_length
        and value.strip() == value
        and all(_MIN_VISIBLE_ASCII <= ord(char) <= _MAX_VISIBLE_ASCII for char in value)
    )


def _validate_credential_sizes(credentials: PlainCredentials, limit: int) -> None:
    if any(
        value is not None and len(value) > limit
        for value in (
            credentials.api_key,
            credentials.client_certificate,
            credentials.client_private_key,
            credentials.ca_bundle,
        )
    ):
        raise EgressPolicyError("Connection credential exceeds its configured limit")


def _tls_context(credentials: PlainCredentials) -> ssl.SSLContext:
    return tls_context(
        ca_bundle=credentials.ca_bundle,
        client_certificate=credentials.client_certificate,
        client_private_key=credentials.client_private_key,
    )


__all__ = [
    "AllowedDestination",
    "ConnectionEgress",
    "ConnectionPolicy",
    "EgressCancelledError",
    "EgressCapacityError",
    "EgressPolicyError",
    "EgressResponseError",
    "EgressUnavailableError",
    "ValidatedEndpoint",
    "validate_endpoint",
]
