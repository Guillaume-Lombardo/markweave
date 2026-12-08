"""Pandoc agreement of the linear footnote reference rule (T225)."""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest

from markweave.conversion import pandoc as pandoc_module
from markweave.conversion.image_references import MARKDOWN
from markweave.conversion.pandoc import MIB
from markweave.conversion.validation import PANDOC_READER, validate_markdown
from tests.footnote_corpus import (
    BRACKET_LABEL_NOTES,
    HIDDEN_LINK_LABELS,
    REFERENCE_RUN_UNITS,
    reference_run,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_pandoc]
# Every Pandoc process in this module runs below this heap.
SAFE_HEAP = 200 * MIB


def _read_pandoc_ast(source: str) -> dict[str, Any]:
    completed = subprocess.run(
        [
            "pandoc",
            *pandoc_module.pandoc_heap_arguments(SAFE_HEAP),
            f"--from={PANDOC_READER}",
            "--to=json",
        ],
        input=source,
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    return json.loads(completed.stdout)


def _notes(node: object) -> int:
    if isinstance(node, dict):
        return (node.get("t") == "Note") + sum(map(_notes, node.values()))
    if isinstance(node, list):
        return sum(map(_notes, node))
    return 0


def _markdown_it_notes(source: str) -> int:
    return sum(
        child.type == "footnote_ref"
        for token in MARKDOWN.parse(source)
        for child in token.children or []
    )


@pytest.mark.parametrize(
    "name", list(BRACKET_LABEL_NOTES), ids=list(BRACKET_LABEL_NOTES)
)
def test_service_parser_reads_bracket_labels_like_pandoc(name: str) -> None:
    source, notes = BRACKET_LABEL_NOTES[name]
    ast = _read_pandoc_ast(source)
    assert _notes(ast["blocks"]) == notes
    assert _markdown_it_notes(source) == notes
    # Validation keeps every reference that Pandoc reads as live.
    assert _read_pandoc_ast(validate_markdown(source, strict=True).text) == ast


@pytest.mark.parametrize(
    "unit", REFERENCE_RUN_UNITS.values(), ids=list(REFERENCE_RUN_UNITS)
)
def test_validation_keeps_how_pandoc_reads_a_reference_run(unit: str) -> None:
    source = reference_run(unit, 2_000)
    approved = validate_markdown(source)
    assert _read_pandoc_ast(approved.text) == _read_pandoc_ast(source)


def _elements(node: object, kind: str) -> list[dict[str, Any]]:
    if isinstance(node, dict):
        found = [node] if node.get("t") == kind else []
        return found + [
            item for value in node.values() for item in _elements(value, kind)
        ]
    if isinstance(node, list):
        return [item for value in node for item in _elements(value, kind)]
    return []


@pytest.mark.parametrize("name", list(HIDDEN_LINK_LABELS), ids=list(HIDDEN_LINK_LABELS))
def test_pandoc_renders_the_link_a_bracketed_label_once_hid(name: str) -> None:
    # tests/security/test_footnote_label_link_bypass.py checks that validation
    # applies the link and image policy to each of these destinations.
    source, kind, target = HIDDEN_LINK_LABELS[name]
    blocks = _read_pandoc_ast(source)["blocks"]
    assert _notes(blocks) == 0
    assert [element["c"][-1][0] for element in _elements(blocks, kind)] == [target]
