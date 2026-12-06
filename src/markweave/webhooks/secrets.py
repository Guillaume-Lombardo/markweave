"""Operator-keyed encryption of webhook endpoint URLs and signing secrets."""

from __future__ import annotations

from pathlib import Path

from markweave.egress.secrets import ScopedSecretCipher, SecretError, SecretScope

URL_FIELD = "url"
SECRET_FIELD = "secret"  # noqa: S105 - associated-data field name
PREVIOUS_SECRET_FIELD = "previous_secret"  # noqa: S105 - field name

WEBHOOK_SECRET_SCOPE = SecretScope(
    label="Webhook",
    domain=b"markweave-webhooks",
    key_identity_domain=b"markweave-webhook-key-v1",
    fields=frozenset({URL_FIELD, SECRET_FIELD, PREVIOUS_SECRET_FIELD}),
    unavailable_message="Webhook endpoint secret is unavailable",
)

__all__ = [
    "PREVIOUS_SECRET_FIELD",
    "SECRET_FIELD",
    "URL_FIELD",
    "WEBHOOK_SECRET_SCOPE",
    "SecretError",
    "webhook_cipher",
]


def webhook_cipher(path: str | Path) -> ScopedSecretCipher:
    """Load the webhook key file into a cipher bound to the webhook scope."""

    return ScopedSecretCipher.from_key_file(path, WEBHOOK_SECRET_SCOPE)
