"""Shared secret cipher: round trips, binding, tampering, keys, and key files."""

from __future__ import annotations

import os
import stat
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pytest_mock import MockerFixture

from markweave.egress.secrets import (
    ScopedSecretCipher,
    SecretError,
    SecretScope,
    read_key_file,
)

pytestmark = pytest.mark.unit

KEY = bytes(range(32))
SCOPE = SecretScope(
    label="Webhook",
    domain=b"markweave-webhook",
    key_identity_domain=b"markweave-webhook-key-v1",
    fields=frozenset({"url", "signing_secret"}),
    unavailable_message="Webhook secret is unavailable",
)


def test_round_trip_is_randomized_and_bound_to_record_and_field() -> None:
    cipher = ScopedSecretCipher(KEY, SCOPE)
    record = uuid4()
    first = cipher.seal(record, "url", b"https://hooks.example/private")
    second = cipher.seal(record, "url", b"https://hooks.example/private")
    assert first != second
    assert b"private" not in first
    assert cipher.open(record, "url", first) == b"https://hooks.example/private"
    assert cipher.open(record, "url", second) == b"https://hooks.example/private"
    with pytest.raises(SecretError, match=r"^Webhook secret is unavailable$"):
        cipher.open(uuid4(), "url", first)
    with pytest.raises(SecretError, match="unavailable"):
        cipher.open(record, "signing_secret", first)


@pytest.mark.parametrize("position", [0, 4, 15, 16, -1])
def test_any_tampered_byte_is_rejected(position: int) -> None:
    cipher = ScopedSecretCipher(KEY, SCOPE)
    record = uuid4()
    sealed = bytearray(cipher.seal(record, "url", b"value"))
    sealed[position] ^= 1
    with pytest.raises(SecretError, match="unavailable"):
        cipher.open(record, "url", bytes(sealed))


def test_truncated_and_foreign_ciphertexts_are_rejected() -> None:
    cipher = ScopedSecretCipher(KEY, SCOPE)
    record = uuid4()
    sealed = cipher.seal(record, "url", b"value")
    for value in (b"", b"MWC1", sealed[:31], b"XXXX" + sealed[4:]):
        with pytest.raises(SecretError, match="unavailable"):
            cipher.open(record, "url", value)


def test_wrong_key_and_other_scope_cannot_open() -> None:
    record = uuid4()
    sealed = ScopedSecretCipher(KEY, SCOPE).seal(record, "url", b"value")
    with pytest.raises(SecretError):
        ScopedSecretCipher(bytes(32), SCOPE).open(record, "url", sealed)
    other = replace(SCOPE, domain=b"markweave-other")
    with pytest.raises(SecretError):
        ScopedSecretCipher(KEY, other).open(record, "url", sealed)


def test_fields_outside_scope_and_empty_values_are_refused() -> None:
    cipher = ScopedSecretCipher(KEY, SCOPE)
    with pytest.raises(SecretError, match="field is invalid"):
        cipher.seal(uuid4(), "api_key", b"value")
    with pytest.raises(SecretError, match="field is invalid"):
        cipher.open(uuid4(), "api_key", cipher.seal(uuid4(), "url", b"value"))
    with pytest.raises(SecretError, match="value is empty"):
        cipher.seal(uuid4(), "url", b"")


@pytest.mark.parametrize("key", [b"", b"x" * 31, b"x" * 33])
def test_key_must_be_exactly_32_bytes(key: bytes) -> None:
    with pytest.raises(ValueError, match=r"^Webhook secret key must be exactly 32"):
        ScopedSecretCipher(key, SCOPE)


def test_fingerprint_identifies_key_and_scope_without_revealing_key() -> None:
    first = ScopedSecretCipher(KEY, SCOPE).fingerprint
    assert first == ScopedSecretCipher(KEY, SCOPE).fingerprint
    assert len(first) == 64
    assert KEY.hex() not in first
    assert first != ScopedSecretCipher(bytes(32), SCOPE).fingerprint
    assert (
        first
        != ScopedSecretCipher(
            KEY, replace(SCOPE, key_identity_domain=b"markweave-other-key-v1")
        ).fingerprint
    )


@pytest.mark.parametrize(
    "change",
    [
        {"label": ""},
        {"domain": b""},
        {"domain": b"a\0b"},
        {"key_identity_domain": b""},
        {"key_identity_domain": b"a\0b"},
        {"fields": frozenset()},
        {"fields": frozenset({""})},
        {"fields": frozenset({"é"})},
        {"unavailable_message": ""},
    ],
)
def test_scope_rejects_ambiguous_domain_separation(change: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="Secret scope is invalid"):
        replace(SCOPE, **change)  # type: ignore[arg-type]


def _key_file(path: Path, content: str, mode: int) -> Path:
    path.write_text(content, encoding="ascii")
    path.chmod(mode)
    return path


@pytest.mark.parametrize("mode", [0o400, 0o440, 0o600, 0o640])
def test_private_key_file_loads_with_or_without_newline(
    tmp_path: Path, mode: int
) -> None:
    assert read_key_file(_key_file(tmp_path / "a", KEY.hex(), mode), "Webhook") == KEY
    path = _key_file(tmp_path / "b", KEY.hex() + "\n", mode)
    cipher = ScopedSecretCipher.from_key_file(path, SCOPE)
    assert cipher.fingerprint == ScopedSecretCipher(KEY, SCOPE).fingerprint


@pytest.mark.parametrize("mode", [0o604, 0o644, 0o660, 0o700, 0o750])
def test_shared_or_executable_key_file_is_refused(tmp_path: Path, mode: int) -> None:
    path = _key_file(tmp_path / "key", KEY.hex(), mode)
    with pytest.raises(SecretError, match=r"^Webhook secret key file is not private$"):
        read_key_file(path, "Webhook")


def test_fifo_key_file_is_opened_without_blocking_and_rejected_before_read(
    mocker: MockerFixture,
) -> None:
    path = Path("key.fifo")
    file_os = mocker.patch("markweave.egress.secrets.os")
    file_os.O_RDONLY = os.O_RDONLY
    file_os.O_NOFOLLOW = os.O_NOFOLLOW
    file_os.O_NONBLOCK = os.O_NONBLOCK
    file_os.open.return_value = 42
    file_os.fstat.return_value = SimpleNamespace(st_mode=stat.S_IFIFO | 0o600)

    with pytest.raises(
        SecretError, match=r"^Webhook secret key file must be a regular file$"
    ):
        read_key_file(path, "Webhook")

    file_os.open.assert_called_once_with(
        path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    )
    file_os.fstat.assert_called_once_with(42)
    file_os.read.assert_not_called()
    file_os.close.assert_called_once_with(42)


def test_missing_linked_directory_and_malformed_key_files(tmp_path: Path) -> None:
    with pytest.raises(SecretError, match="file is unavailable"):
        read_key_file(tmp_path / "missing", "Webhook")
    target = _key_file(tmp_path / "key", KEY.hex(), 0o600)
    (tmp_path / "link").symlink_to(target)
    with pytest.raises(SecretError, match="file is unavailable"):
        read_key_file(tmp_path / "link", "Webhook")
    directory = tmp_path / "directory"
    directory.mkdir(mode=0o700)
    with pytest.raises(SecretError, match="must be a regular file"):
        read_key_file(directory, "Webhook")
    for content in (
        "short",
        "g" * 64,
        KEY.hex() + "\n\n",
        KEY.hex() + "00",
        KEY.hex()[:62] + "  ",
        " " + KEY.hex()[:62] + " ",
    ):
        path = _key_file(tmp_path / "bad", content, 0o600)
        with pytest.raises(SecretError, match="file is invalid"):
            read_key_file(path, "Webhook")
    (tmp_path / "bad").write_bytes(b"\xff" * 64)
    with pytest.raises(SecretError, match="file is invalid"):
        read_key_file(tmp_path / "bad", "Webhook")
