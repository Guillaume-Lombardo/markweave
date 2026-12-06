"""Standard Webhooks signing and verification.

Secrets use the ``whsec_`` prefix followed by base64 of 32 random bytes. Each
signature is ``v1,`` plus base64 HMAC-SHA256 over ``{id}.{timestamp}.{body}``
keyed by the decoded secret. During rotation the header carries one signature
per active secret, separated by spaces.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
from collections.abc import Mapping, Sequence

SECRET_PREFIX = "whsec_"  # noqa: S105 - public format prefix, not a secret
SECRET_BYTES = 32
SIGNATURE_VERSION = "v1"
DEFAULT_TOLERANCE_SECONDS = 5 * 60
_MAX_SIGNATURES = 8
_MAX_TIMESTAMP_DIGITS = 12


class WebhookVerificationError(Exception):
    """A webhook signature, timestamp, or secret is invalid."""


def generate_secret() -> str:
    return SECRET_PREFIX + base64.b64encode(secrets.token_bytes(SECRET_BYTES)).decode(
        "ascii"
    )


def secret_key(secret: str) -> bytes:
    """Decode a ``whsec_`` secret into its HMAC key."""

    if not secret.startswith(SECRET_PREFIX):
        raise WebhookVerificationError("Webhook secret is invalid")
    try:
        key = base64.b64decode(secret.removeprefix(SECRET_PREFIX), validate=True)
    except binascii.Error, ValueError:
        raise WebhookVerificationError("Webhook secret is invalid") from None
    if not key:
        raise WebhookVerificationError("Webhook secret is invalid")
    return key


def sign(secret: str, message_id: str, timestamp: int, body: bytes) -> str:
    """Return one ``v1,<base64>`` signature for the message."""

    content = f"{message_id}.{timestamp}.".encode("ascii") + body
    digest = hmac.new(secret_key(secret), content, hashlib.sha256).digest()
    return f"{SIGNATURE_VERSION},{base64.b64encode(digest).decode('ascii')}"


def signature_header(
    secrets_in_use: Sequence[str], message_id: str, timestamp: int, body: bytes
) -> str:
    """Sign with every active secret, newest first, for dual-secret rotation."""

    if not secrets_in_use:
        raise WebhookVerificationError("Webhook secret is invalid")
    return " ".join(
        sign(secret, message_id, timestamp, body) for secret in secrets_in_use
    )


def signed_headers(
    secrets_in_use: Sequence[str], message_id: str, timestamp: int, body: bytes
) -> dict[str, str]:
    return {
        "webhook-id": message_id,
        "webhook-timestamp": str(timestamp),
        "webhook-signature": signature_header(
            secrets_in_use, message_id, timestamp, body
        ),
    }


def verify(
    secret: str,
    headers: Mapping[str, str],
    body: bytes,
    *,
    now: int,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
) -> None:
    """Verify one delivery as a receiver would; raise on any mismatch."""

    lowered = {name.lower(): value for name, value in headers.items()}
    message_id = lowered.get("webhook-id")
    timestamp_value = lowered.get("webhook-timestamp")
    signatures = lowered.get("webhook-signature")
    if not message_id or not timestamp_value or not signatures:
        raise WebhookVerificationError("Webhook headers are missing")
    if not timestamp_value.isdecimal() or len(timestamp_value) > _MAX_TIMESTAMP_DIGITS:
        raise WebhookVerificationError("Webhook timestamp is invalid")
    timestamp = int(timestamp_value)
    if abs(now - timestamp) > tolerance_seconds:
        raise WebhookVerificationError("Webhook timestamp is outside tolerance")
    expected = sign(secret, message_id, timestamp, body).split(",", 1)[1]
    candidates = signatures.split(" ")
    if len(candidates) > _MAX_SIGNATURES:
        raise WebhookVerificationError("Webhook signature is invalid")
    for candidate in candidates:
        version, _, value = candidate.partition(",")
        if version == SIGNATURE_VERSION and hmac.compare_digest(
            value.encode("ascii", "replace"), expected.encode("ascii")
        ):
            return
    raise WebhookVerificationError("Webhook signature is invalid")
