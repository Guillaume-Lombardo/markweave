"""Authenticated encryption for operator-keyed secrets of outbound destinations.

A :class:`ScopedSecretCipher` seals each value with AES-GCM under a 32-byte key
supplied outside the database and image. The associated data binds every
ciphertext to its scope, record, and field, so a value copied to another record,
field, or feature does not open. The key fingerprint identifies the key for
restore validation without revealing it.
"""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_FORMAT = b"MWC1"
_NONCE_BYTES = 12
_TAG_BYTES = 16
_KEY_BYTES = 32
_HEX_KEY_BYTES = 64
_PRIVATE_KEY_FILE_MODE_MASK = 0o640


class SecretError(Exception):
    """A secret cannot be encrypted or opened safely."""


@dataclass(frozen=True, slots=True)
class SecretScope:
    """Domain separation and safe wording for one family of sealed secrets.

    ``domain`` prefixes the associated data, isolating ciphertexts under one key;
    changing it makes existing ciphertexts unreadable. ``key_identity_domain``
    separates key fingerprints; changing it invalidates stored key identities.
    Each feature uses its own ``domain``, or it could open another's ciphertexts.
    """

    label: str
    domain: bytes
    key_identity_domain: bytes
    fields: frozenset[str]
    unavailable_message: str

    def __post_init__(self) -> None:
        if (
            not self.label
            or not self.domain
            or not self.key_identity_domain
            or b"\0" in self.domain
            or b"\0" in self.key_identity_domain
            or not self.fields
            or any(not name.isascii() or not name for name in self.fields)
            or not self.unavailable_message
        ):
            raise ValueError("Secret scope is invalid")


def read_key_file(path: str | Path, label: str) -> bytes:
    """Load 32 key bytes as 64 hex characters from a 0400/0600/0440/0640 file."""

    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode):
                raise SecretError(f"{label} secret key file must be a regular file")
            if stat.S_IMODE(metadata.st_mode) & ~_PRIVATE_KEY_FILE_MODE_MASK:
                raise SecretError(f"{label} secret key file is not private")
            raw = os.read(descriptor, _HEX_KEY_BYTES + 2)
        finally:
            os.close(descriptor)
    except OSError:
        raise SecretError(f"{label} secret key file is unavailable") from None
    encoded = raw.removesuffix(b"\n")
    if len(encoded) != _HEX_KEY_BYTES:
        raise SecretError(f"{label} secret key file is invalid")
    try:
        key = bytes.fromhex(encoded.decode("ascii"))
    except UnicodeDecodeError, ValueError:
        raise SecretError(f"{label} secret key file is invalid") from None
    if len(key) != _KEY_BYTES:
        raise SecretError(f"{label} secret key file is invalid")
    return key


class ScopedSecretCipher:
    """AES-GCM envelope bound to one :class:`SecretScope`."""

    def __init__(self, key: bytes, scope: SecretScope) -> None:
        if len(key) != _KEY_BYTES:
            raise ValueError(f"{scope.label} secret key must be exactly 32 bytes")
        self._scope = scope
        self._aead = AESGCM(key)
        self._fingerprint = hashlib.sha256(
            scope.key_identity_domain + b"\0" + key
        ).hexdigest()

    @property
    def fingerprint(self) -> str:
        """Return a nonsecret key identity for restore validation."""

        return self._fingerprint

    @classmethod
    def from_key_file(cls, path: str | Path, scope: SecretScope) -> ScopedSecretCipher:
        return cls(read_key_file(path, scope.label), scope)

    def seal(self, record_id: UUID, field: str, plaintext: bytes) -> bytes:
        if not plaintext:
            raise SecretError("Credential value is empty")
        nonce = os.urandom(_NONCE_BYTES)
        return (
            _FORMAT
            + nonce
            + self._aead.encrypt(
                nonce, plaintext, self._associated_data(record_id, field)
            )
        )

    def open(self, record_id: UUID, field: str, ciphertext: bytes) -> bytes:
        if len(ciphertext) < len(
            _FORMAT
        ) + _NONCE_BYTES + _TAG_BYTES or not ciphertext.startswith(_FORMAT):
            raise SecretError(self._scope.unavailable_message)
        nonce_start = len(_FORMAT)
        nonce_end = nonce_start + _NONCE_BYTES
        try:
            return self._aead.decrypt(
                ciphertext[nonce_start:nonce_end],
                ciphertext[nonce_end:],
                self._associated_data(record_id, field),
            )
        except InvalidTag:
            raise SecretError(self._scope.unavailable_message) from None

    def _associated_data(self, record_id: UUID, field: str) -> bytes:
        if field not in self._scope.fields:
            raise SecretError("Credential field is invalid")
        return (
            self._scope.domain + b"\0" + record_id.bytes + b"\0" + field.encode("ascii")
        )
