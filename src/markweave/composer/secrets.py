"""Authenticated encryption for operator-keyed Composer connection secrets."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from markweave.egress.secrets import (
    ScopedSecretCipher,
    SecretError,
    SecretScope,
    read_key_file,
)

_SCOPE = SecretScope(
    label="Composer",
    domain=b"markweave-composer",
    key_identity_domain=b"markweave-composer-key-v1",
    fields=frozenset(
        {"api_key", "client_certificate", "client_private_key", "ca_bundle"}
    ),
    unavailable_message="Connection credential is unavailable",
)


@dataclass(frozen=True, slots=True)
class PlainCredentials:
    """Write-only credential input; never serialize this value in a read response."""

    api_key: bytes | None = field(default=None, repr=False)
    client_certificate: bytes | None = field(default=None, repr=False)
    client_private_key: bytes | None = field(default=None, repr=False)
    ca_bundle: bytes | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if (self.client_certificate is None) != (self.client_private_key is None):
            raise ValueError(
                "Client certificate and private key must be supplied together"
            )
        for value in (
            self.api_key,
            self.client_certificate,
            self.client_private_key,
            self.ca_bundle,
        ):
            if value is not None and not value:
                raise ValueError("Credential values cannot be empty")


@dataclass(frozen=True, slots=True)
class EncryptedCredentials:
    """Opaque encrypted fields stored by connection repositories."""

    api_key: bytes | None = field(default=None, repr=False)
    client_certificate: bytes | None = field(default=None, repr=False)
    client_private_key: bytes | None = field(default=None, repr=False)
    ca_bundle: bytes | None = field(default=None, repr=False)


class SecretCipher:
    """AES-GCM envelope using a key supplied outside the database and image."""

    def __init__(self, key: bytes) -> None:
        self._cipher = ScopedSecretCipher(key, _SCOPE)

    @property
    def fingerprint(self) -> str:
        """Return a nonsecret key identity for restore validation."""

        return self._cipher.fingerprint

    @classmethod
    def from_key_file(cls, path: str | Path) -> SecretCipher:
        """Load 32 key bytes as 64 hex characters from a 0400/0600/0440/0640 file."""

        return cls(read_key_file(path, _SCOPE.label))

    def seal(self, connection_id: UUID, field: str, plaintext: bytes) -> bytes:
        return self._cipher.seal(connection_id, field, plaintext)

    def open(self, connection_id: UUID, field: str, ciphertext: bytes) -> bytes:
        return self._cipher.open(connection_id, field, ciphertext)

    def seal_credentials(
        self, connection_id: UUID, credentials: PlainCredentials
    ) -> EncryptedCredentials:
        return EncryptedCredentials(
            **{
                field: self.seal(connection_id, field, value)
                if value is not None
                else None
                for field, value in (
                    ("api_key", credentials.api_key),
                    ("client_certificate", credentials.client_certificate),
                    ("client_private_key", credentials.client_private_key),
                    ("ca_bundle", credentials.ca_bundle),
                )
            }
        )

    def open_credentials(
        self, connection_id: UUID, credentials: EncryptedCredentials
    ) -> PlainCredentials:
        try:
            return PlainCredentials(
                **{
                    field: self.open(connection_id, field, value)
                    if value is not None
                    else None
                    for field, value in (
                        ("api_key", credentials.api_key),
                        ("client_certificate", credentials.client_certificate),
                        ("client_private_key", credentials.client_private_key),
                        ("ca_bundle", credentials.ca_bundle),
                    )
                }
            )
        except ValueError:
            raise SecretError("Connection credential is unavailable") from None


__all__ = ["EncryptedCredentials", "PlainCredentials", "SecretCipher", "SecretError"]
