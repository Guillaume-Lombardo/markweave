"""Shared hyperlink policy for Markdown and output documents."""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from markweave.conversion.image_references import (
    decoded_destination_variants,
    is_remote_destination,
)

_HTTP = frozenset({"http", "https"})
_DOMAIN_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOSTNAME = re.compile(
    rf"{_DOMAIN_LABEL}(?:\.{_DOMAIN_LABEL})*\.?", re.IGNORECASE | re.ASCII
)
_EMAIL_LOCAL = r"[a-z0-9_+!$&'*=~-]+"
_EMAIL = re.compile(
    rf"{_EMAIL_LOCAL}(?:\.{_EMAIL_LOCAL})*@{_DOMAIN_LABEL}(?:\.{_DOMAIN_LABEL})*",
    re.IGNORECASE | re.ASCII,
)
_PHONE = re.compile(r"\+?[0-9](?:[0-9.-]|\([0-9]+\))*")
_BAD_ESCAPE = re.compile(r"%(?![0-9a-f]{2})", re.IGNORECASE)
_UNSAFE_CHARACTER = re.compile(r"[\x00-\x1f\x7f-\x9f\\]")
_FILE_SHARE = re.compile(r"^file://(?:[^/]|//)", re.IGNORECASE)
_SLASH_EQUIVALENTS = str.maketrans("\uff0f\uff3c", "/\\")


def is_http_url(value: str) -> bool:
    """Identify an explicit HTTP(S) scheme, even if the URL is invalid."""

    return value.partition(":")[0].casefold() in _HTTP and ":" in value


def is_safe_external_link(value: str) -> bool:
    """Allow absolute web URLs, a single email address, or a telephone number."""

    variants = decoded_destination_variants(value)
    if (
        any(character.isspace() for character in value)
        or _BAD_ESCAPE.search(value)
        or any(_UNSAFE_CHARACTER.search(variant) for variant in variants)
    ):
        return False
    scheme, _, target = value.partition(":")
    scheme = scheme.casefold()
    if scheme == "mailto":
        return bool(_EMAIL.fullmatch(target))
    if scheme == "tel":
        return bool(_PHONE.fullmatch(target))
    if scheme not in _HTTP:
        return False
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return False
    return (
        hostname is not None
        and (
            bool(_HOSTNAME.fullmatch(hostname))
            or (":" in hostname and "%" not in hostname)
        )
        and parsed.username is None
        and parsed.password is None
        and (port is None or port >= 0)
    )


def link_action(value: str) -> Literal["keep", "plain", "reject"]:
    """Keep approved links and turn file paths into non-clickable text."""

    if is_safe_external_link(value):
        return "keep"
    variants = decoded_destination_variants(value)
    if value.startswith("#") and not any(_UNSAFE_CHARACTER.search(v) for v in variants):
        return "keep"
    normalized = tuple(variant.translate(_SLASH_EQUIVALENTS) for variant in variants)
    if any(variant.startswith("//") for variant in normalized):
        return "reject"
    paths = (variant.replace("\\", "/") for variant in normalized)
    if any(path.startswith("//") or _FILE_SHARE.match(path) for path in paths):
        return "plain"
    if is_remote_destination(value):
        return "reject"
    return "plain"
