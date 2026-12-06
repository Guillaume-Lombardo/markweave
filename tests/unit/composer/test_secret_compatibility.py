"""Composer secrets sealed before the shared cipher extraction stay readable."""

from __future__ import annotations

from uuid import UUID

import pytest

from markweave.composer.secrets import SecretCipher, SecretError

pytestmark = pytest.mark.unit

KEY = bytes(range(32))
CONNECTION = UUID("00000000-0000-4000-8000-000000000001")
# Sealed by the Composer cipher before T173 moved it into markweave.egress.secrets.
LEGACY_API_KEY = bytes.fromhex(
    "4d57433121e946f6d33b564fa8b8163b084eb1160ceff15c65d7bb314e4f94e8"
    "f930a5effcd6efc4ce96ab7661"
)


def test_legacy_ciphertext_and_key_identity_are_unchanged() -> None:
    cipher = SecretCipher(KEY)
    assert cipher.fingerprint == (
        "2f02fb233ef8daece977a7081e90ed3e3db4cff0e5a67915b8563ad878834317"
    )
    assert cipher.open(CONNECTION, "api_key", LEGACY_API_KEY) == b"legacy-secret"
    with pytest.raises(SecretError, match=r"^Connection credential is unavailable$"):
        cipher.open(CONNECTION, "ca_bundle", LEGACY_API_KEY)


def test_composer_key_errors_keep_their_wording(tmp_path) -> None:
    with pytest.raises(ValueError, match=r"^Composer secret key must be exactly 32"):
        SecretCipher(b"short")
    with pytest.raises(SecretError, match=r"^Composer secret key file is unavailable$"):
        SecretCipher.from_key_file(tmp_path / "missing")
    short_key = tmp_path / "short-key"
    short_key.write_text(KEY.hex()[:62] + "  ", encoding="ascii")
    short_key.chmod(0o600)
    with pytest.raises(SecretError, match=r"^Composer secret key file is invalid$"):
        SecretCipher.from_key_file(short_key)
