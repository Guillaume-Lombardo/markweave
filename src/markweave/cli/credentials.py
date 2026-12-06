"""Resolve remote credentials through the documented token precedence."""

from __future__ import annotations

import os
import stat
from dataclasses import replace
from typing import TYPE_CHECKING

from markweave.api_token_format import API_TOKEN_RE
from markweave.cli.errors import CliError

if TYPE_CHECKING:
    from pathlib import Path

    from markweave.cli.types import ConnectionProfile

_MAX_TOKEN_FILE_BYTES = 256


def validate_api_token(token: str) -> str:
    if API_TOKEN_RE.fullmatch(token) is None:
        raise CliError("api_token_invalid", "The API token has an invalid format.")
    return token


def resolve_credentials(
    profile: ConnectionProfile, token_file: Path | None
) -> ConnectionProfile:
    token = os.environ.get("MARKWEAVE_API_TOKEN")
    if token is None:
        token = (
            _read_token_file(token_file)
            if token_file is not None
            else profile.api_token
        )
    if token is None:
        return profile
    return replace(
        profile,
        session_state=None,
        csrf_state=None,
        api_token=validate_api_token(token),
    )


def credential_headers(profile: ConnectionProfile, *, csrf: bool) -> dict[str, str]:
    if profile.api_token is not None:
        return {"Authorization": f"Bearer {validate_api_token(profile.api_token)}"}
    headers = {"Cookie": profile.session_state or ""}
    if csrf:
        headers["X-CSRF-Token"] = profile.csrf_state or ""
    return headers


def _read_token_file(path: Path) -> str:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as token_file:
            metadata = os.fstat(token_file.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise OSError
            if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
                raise CliError(
                    "api_token_file_unsafe",
                    "The API token file must be owned by the current user and inaccessible to group and others.",
                )
            content = token_file.read(_MAX_TOKEN_FILE_BYTES + 1)
        if len(content) > _MAX_TOKEN_FILE_BYTES:
            raise OSError
        return content.decode("ascii").strip()
    except OSError, UnicodeError:
        raise CliError(
            "api_token_file_invalid", "The API token file could not be read."
        ) from None
