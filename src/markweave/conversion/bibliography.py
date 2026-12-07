"""Bounded CSL-JSON validation shared by archive admission and citeproc."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from markweave.conversion.errors import ConversionError, validation_error
from markweave.conversion.link_policy import is_safe_external_link

MAX_BIBLIOGRAPHY_BYTES = 2 * 1024 * 1024
MAX_NORMALIZED_BIBLIOGRAPHY_BYTES = 3 * MAX_BIBLIOGRAPHY_BYTES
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
_LINK_PREFIXES = {
    "url": "",
    "doi": "https://doi.org/",
    "isbn": None,
    "pmid": "https://www.ncbi.nlm.nih.gov/pubmed/",
    "pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/",
}


@dataclass(frozen=True)
class Bibliography:
    """Validated references and whether link policy removed any fields."""

    records: list[dict[str, Any]]
    removed_links: bool

    def csl_json(self) -> bytes:
        result = json.dumps(
            self.records, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        if len(result) > MAX_NORMALIZED_BIBLIOGRAPHY_BYTES:
            raise invalid_bibliography()
        return result


def invalid_bibliography() -> ConversionError:
    return validation_error(
        "Use a bounded UTF-8 BibTeX or CSL-JSON bibliography with unique citation keys.",
        category="bibliography",
    )


def bibliography_normalization_limit() -> ConversionError:
    return validation_error(
        "The normalized BibTeX bibliography exceeds the size or nesting limit.",
        category="bibliography",
    )


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise invalid_bibliography()
    return record


def _invalid_constant(_: str) -> None:
    raise invalid_bibliography()


def read_bibliography(content: bytes, *, from_bibtex: bool = False) -> Bibliography:
    """Read bounded CSL-JSON, including Pandoc's normalized BibTeX output."""
    limit = MAX_NORMALIZED_BIBLIOGRAPHY_BYTES if from_bibtex else MAX_BIBLIOGRAPHY_BYTES
    if len(content) > limit:
        if from_bibtex:
            raise bibliography_normalization_limit()
        raise invalid_bibliography()
    try:
        records = json.loads(
            content.decode("utf-8-sig"),
            object_pairs_hook=_unique_pairs,
            parse_constant=_invalid_constant,
        )
    except ValueError, RecursionError:
        raise invalid_bibliography() from None
    if (
        not isinstance(records, list)
        or len(records) > _MAX_ENTRIES
        or (from_bibtex and not records)
    ):
        raise invalid_bibliography()

    keys: set[str] = set()
    removed_links = False
    for item in records:
        if not isinstance(item, dict):
            raise invalid_bibliography()
        key, kind = item.get("id"), item.get("type")
        if from_bibtex and kind == "":
            kind = "document"
            item["type"] = kind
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
        removed_links = _clean_fields(item) or removed_links
    _validate_values(records)
    return Bibliography(records, removed_links)


def _clean_fields(item: dict[str, Any]) -> bool:
    removed_links = False
    for field in tuple(item):
        name, value = field.casefold(), item[field]
        if name == "abstract" and isinstance(value, str) and len(value) > _MAX_STRING:
            del item[field]
        elif name in _LINK_PREFIXES and not _safe_link_field(
            value, _LINK_PREFIXES[name]
        ):
            del item[field]
            removed_links = True
    return removed_links


def _safe_link_field(value: object, prefix: str | None) -> bool:
    if not isinstance(value, str) or len(value) > _MAX_STRING or _CONTROL.search(value):
        return False
    # Citeproc preserves destinations containing ://. Other URL values can
    # acquire an https:// prefix, including mailto: and tel: addresses.
    if "://" in value:
        return is_safe_external_link(value)
    if prefix is None:  # Bare ISBNs render as text.
        return True
    return bool(prefix) and is_safe_external_link(prefix + value)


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
