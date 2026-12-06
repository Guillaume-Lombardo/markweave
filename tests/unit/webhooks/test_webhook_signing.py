"""Standard Webhooks signing vectors, rotation, and receiver verification."""

from __future__ import annotations

import base64

import pytest

from markweave.webhooks.signing import (
    DEFAULT_TOLERANCE_SECONDS,
    SECRET_BYTES,
    SECRET_PREFIX,
    WebhookVerificationError,
    generate_secret,
    secret_key,
    sign,
    signature_header,
    signed_headers,
    verify,
)

pytestmark = pytest.mark.unit

# Published Standard Webhooks reference vector.
VECTOR_SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"  # noqa: S105 - public vector
VECTOR_ID = "msg_p5jXN8AQM9LWM0D4loKWxJek"
VECTOR_TIMESTAMP = 1614265330
VECTOR_BODY = b'{"test": 2432232314}'
VECTOR_SIGNATURE = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


def test_signature_matches_the_standard_webhooks_reference_vector() -> None:
    assert sign(VECTOR_SECRET, VECTOR_ID, VECTOR_TIMESTAMP, VECTOR_BODY) == (
        VECTOR_SIGNATURE
    )
    headers = {
        "webhook-id": VECTOR_ID,
        "webhook-timestamp": str(VECTOR_TIMESTAMP),
        "webhook-signature": VECTOR_SIGNATURE,
    }
    verify(VECTOR_SECRET, headers, VECTOR_BODY, now=VECTOR_TIMESTAMP)


def test_generated_secrets_are_prefixed_random_32_byte_keys() -> None:
    first, second = generate_secret(), generate_secret()
    assert first != second
    assert first.startswith(SECRET_PREFIX)
    assert len(secret_key(first)) == SECRET_BYTES
    assert base64.b64decode(first.removeprefix(SECRET_PREFIX)) == secret_key(first)


@pytest.mark.parametrize(
    "secret", ["", "whsec_", "MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw", "whsec_!!!"]
)
def test_invalid_secrets_are_refused(secret: str) -> None:
    with pytest.raises(WebhookVerificationError, match="secret is invalid"):
        secret_key(secret)


def test_rotation_signs_with_every_active_secret_and_either_verifies() -> None:
    new, old = generate_secret(), generate_secret()
    headers = signed_headers((new, old), VECTOR_ID, VECTOR_TIMESTAMP, VECTOR_BODY)
    signatures = headers["webhook-signature"].split(" ")
    assert signatures == [
        sign(new, VECTOR_ID, VECTOR_TIMESTAMP, VECTOR_BODY),
        sign(old, VECTOR_ID, VECTOR_TIMESTAMP, VECTOR_BODY),
    ]
    assert headers["webhook-id"] == VECTOR_ID
    assert headers["webhook-timestamp"] == str(VECTOR_TIMESTAMP)
    for secret in (new, old):
        verify(secret, headers, VECTOR_BODY, now=VECTOR_TIMESTAMP)
    with pytest.raises(WebhookVerificationError, match="signature is invalid"):
        verify(generate_secret(), headers, VECTOR_BODY, now=VECTOR_TIMESTAMP)


def test_signature_header_requires_a_secret() -> None:
    with pytest.raises(WebhookVerificationError):
        signature_header((), VECTOR_ID, VECTOR_TIMESTAMP, VECTOR_BODY)


def _headers(**overrides: str) -> dict[str, str]:
    headers = {
        "Webhook-Id": VECTOR_ID,
        "Webhook-Timestamp": str(VECTOR_TIMESTAMP),
        "Webhook-Signature": VECTOR_SIGNATURE,
    }
    headers.update(overrides)
    return headers


@pytest.mark.parametrize(
    ("headers", "body", "now", "message"),
    [
        ({"Webhook-Id": VECTOR_ID}, VECTOR_BODY, VECTOR_TIMESTAMP, "missing"),
        (_headers(**{"Webhook-Timestamp": "1e9"}), VECTOR_BODY, 0, "timestamp"),
        (_headers(**{"Webhook-Timestamp": "9" * 13}), VECTOR_BODY, 0, "timestamp"),
        (
            _headers(),
            VECTOR_BODY,
            VECTOR_TIMESTAMP + DEFAULT_TOLERANCE_SECONDS + 1,
            "tolerance",
        ),
        (
            _headers(),
            VECTOR_BODY,
            VECTOR_TIMESTAMP - DEFAULT_TOLERANCE_SECONDS - 1,
            "tolerance",
        ),
        (_headers(), VECTOR_BODY + b" ", VECTOR_TIMESTAMP, "signature"),
        (
            _headers(**{"Webhook-Id": "msg_other"}),
            VECTOR_BODY,
            VECTOR_TIMESTAMP,
            "signature",
        ),
        (
            _headers(**{"Webhook-Signature": "v2," + VECTOR_SIGNATURE[3:]}),
            VECTOR_BODY,
            VECTOR_TIMESTAMP,
            "signature",
        ),
        (
            _headers(**{"Webhook-Signature": " ".join(["v1,x"] * 9)}),
            VECTOR_BODY,
            VECTOR_TIMESTAMP,
            "signature",
        ),
        (
            _headers(**{"Webhook-Signature": "v1,é"}),
            VECTOR_BODY,
            VECTOR_TIMESTAMP,
            "signature",
        ),
    ],
)
def test_verification_refuses_tampering_and_stale_messages(
    headers: dict[str, str], body: bytes, now: int, message: str
) -> None:
    with pytest.raises(WebhookVerificationError, match=message):
        verify(VECTOR_SECRET, headers, body, now=now)


def test_verification_accepts_a_matching_signature_among_others() -> None:
    headers = _headers(**{"Webhook-Signature": f"v1,AAAA {VECTOR_SIGNATURE}"})
    verify(VECTOR_SECRET, headers, VECTOR_BODY, now=VECTOR_TIMESTAMP + 10)
