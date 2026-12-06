"""Bounded CSL-JSON validation shared by archive admission and citeproc."""

from __future__ import annotations

import json
import re
from typing import Any

from markweave.conversion.errors import ConversionError, validation_error
from markweave.conversion.link_policy import is_safe_external_link

MAX_BIBLIOGRAPHY_BYTES = 2 * 1024 * 1024
_MAX_ENTRIES = 2000
_MAX_NODES = 50_000
_MAX_DEPTH = 10
_MAX_STRING = 8192
_MAX_FIELD_NAME = 128
_MAX_INTEGER_BITS = 53
CITATION_KEY = r"\w(?:[\w.:/+?#$%&~_-]{0,126}\w)?"
_KEY = re.compile(CITATION_KEY)
_TYPE = re.compile(r"[a-z][a-z-]{0,31}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")


def invalid_bibliography() -> ConversionError:
    return validation_error(
        "Use a bounded UTF-8 BibTeX or CSL-JSON bibliography with unique citation keys.",
        category="bibliography",
    )


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise invalid_bibliography()
    return record


def _invalid_constant(_: str) -> None:
    raise invalid_bibliography()


def read_bibliography(content: bytes) -> list[dict[str, Any]]:
    """Accept an array of CSL items with unique keys and bounded JSON values."""
    if len(content) > MAX_BIBLIOGRAPHY_BYTES:
        raise invalid_bibliography()
    try:
        records = json.loads(
            content.decode("utf-8-sig"),
            object_pairs_hook=_unique_pairs,
            parse_constant=_invalid_constant,
        )
    except ValueError, RecursionError:
        raise invalid_bibliography() from None
    if not isinstance(records, list) or len(records) > _MAX_ENTRIES:
        raise invalid_bibliography()

    keys: set[str] = set()
    for item in records:
        if not isinstance(item, dict):
            raise invalid_bibliography()
        key, kind = item.get("id"), item.get("type")
        if type(key) is int:
            key = str(key)
        if (
            not isinstance(key, str)
            or not _KEY.fullmatch(key)
            or key in keys
            or not isinstance(kind, str)
            or not _TYPE.fullmatch(kind)
        ):
            raise invalid_bibliography()
        keys.add(key)
        item["id"] = key
    _validate_values(records)
    return records


def _validate_values(records: list[dict[str, Any]]) -> None:
    pending: list[tuple[Any, int]] = [(records, 0)]
    visited = 0
    while pending:
        value, depth = pending.pop()
        visited += 1
        if visited > _MAX_NODES or depth > _MAX_DEPTH:
            raise invalid_bibliography()
        if isinstance(value, dict):
            for key, child in value.items():
                if not key or len(key) > _MAX_FIELD_NAME or _CONTROL.search(key):
                    raise invalid_bibliography()
                pending.append((child, depth + 1))
        elif isinstance(value, list):
            pending.extend((child, depth + 1) for child in value)
        elif isinstance(value, str):
            if len(value) > _MAX_STRING or _CONTROL.search(value):
                raise invalid_bibliography()
        elif type(value) is int:
            if value.bit_length() > _MAX_INTEGER_BITS:
                raise invalid_bibliography()
        elif value is not None and type(value) is not bool:
            raise invalid_bibliography()


def safe_csl_json(records: list[dict[str, Any]]) -> bytes:
    """Keep policy-approved URLs and CSL typography for the isolated AST stage."""
    for item in records:
        if "URL" in item:
            url = item["URL"]
            if not isinstance(url, str) or not is_safe_external_link(url):
                raise invalid_bibliography()
    result = json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    if len(result) > MAX_BIBLIOGRAPHY_BYTES:
        raise invalid_bibliography()
    return result
