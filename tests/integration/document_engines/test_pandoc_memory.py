"""Real Pandoc tests for nested footnotes and the GHC heap cap (T210)."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from markweave.conversion import pandoc as pandoc_module
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorCode,
    ConversionErrorDetail,
)
from markweave.conversion.markdown_footnotes import footnote_expansion_limit
from markweave.conversion.pandoc import MIB, PandocConfig, PandocDocxConverter
from markweave.conversion.service import DocxConversionService
from markweave.conversion.validation import ApprovedMarkdown, validate_markdown
from tests.footnote_corpus import (
    E2E_FOOTNOTE_EXPANSION_MAX_BYTES,
    repeated_long_note,
)
from tests.golden.limits import ArchiveLimits
from tests.golden.openxml import inspect_docx

pytestmark = [pytest.mark.integration, pytest.mark.requires_pandoc]
DOCX_LIMITS = ArchiveLimits(200, 5_000_000, 20_000_000, 200.0)
CYCLE = "Body text[^1].\n\n[^1]: Note text[^1].\n"
# Every Pandoc process in this module runs below this heap, so a scanner
# regression cannot exhaust the shared machine's memory.
SAFE_HEAP = 200 * MIB


def _converter(tmp_path: Path, *, heap: int = SAFE_HEAP) -> PandocDocxConverter:
    return PandocDocxConverter(
        PandocConfig(
            "pandoc",
            30.0,
            2.0,
            tmp_path,
            writer_heap_bytes=heap,
            reader_heap_bytes=heap,
        ),
        os.environ,
    )


def test_capped_cycle_converts_with_a_located_warning(tmp_path: Path) -> None:
    approved = validate_markdown(CYCLE)
    assert approved.warnings == (
        "[footnote_nested at 3:16] A footnote reference inside a footnote was kept "
        "as text.",
    )
    started = time.monotonic()
    docx = _converter(tmp_path).convert(approved, None)
    assert time.monotonic() - started < 30
    snapshot = inspect_docx(docx, DOCX_LIMITS)
    footnotes = snapshot.xml_parts["word/footnotes.xml"]
    assert "Note text[^1]." in footnotes
    assert snapshot.document_text[0].startswith("Body text")


def test_note_bomb_is_refused_before_pandoc_runs(tmp_path: Path, mocker) -> None:
    note = "Repeated note text. " * 500
    bomb = "Body" + "[^1]" * 20_000 + f"\n\n[^1]: {note}\n"
    popen = mocker.spy(pandoc_module.subprocess, "Popen")
    with pytest.raises(ConversionError) as raised:
        DocxConversionService(_converter(tmp_path)).convert(bomb, None)
    assert raised.value.category == "footnote_expansion"
    assert "Repeated note" not in str(raised.value)
    popen.assert_not_called()


def test_heap_overflow_is_a_terminal_memory_limit(tmp_path: Path) -> None:
    markdown = Path("tests/corpus/markdown-structures/document.md").read_text(
        encoding="utf-8"
    )
    with pytest.raises(ConversionError) as raised:
        DocxConversionService(_converter(tmp_path, heap=2 * MIB)).convert(
            markdown, None
        )
    assert raised.value.code is ConversionErrorCode.PANDOC_FAILURE
    assert raised.value.detail is ConversionErrorDetail.MEMORY_LIMIT
    assert not list(tmp_path.iterdir())


def test_admitted_note_copies_stop_at_the_heap_cap(tmp_path: Path) -> None:
    # The final-image E2E input: validation admits it, Pandoc stops at its cap.
    with footnote_expansion_limit(E2E_FOOTNOTE_EXPANSION_MAX_BYTES):
        approved = validate_markdown(repeated_long_note())
    started = time.monotonic()
    with pytest.raises(ConversionError) as raised:
        _converter(tmp_path).convert(approved, None)
    assert time.monotonic() - started < 30
    assert raised.value.code is ConversionErrorCode.PANDOC_FAILURE
    assert raised.value.detail is ConversionErrorDetail.MEMORY_LIMIT


def test_heap_cap_stops_a_cycle_the_scanner_missed(tmp_path: Path, mocker) -> None:
    # Simulate a scanner miss: Pandoc reads the raw cycle and must stop at its
    # heap cap instead of growing for minutes.
    mocker.patch.object(
        pandoc_module,
        "validate_document",
        side_effect=lambda document, **_options: ApprovedMarkdown(
            document.markdown, entrypoint=document.entrypoint
        ),
    )
    started = time.monotonic()
    with pytest.raises(ConversionError) as raised:
        _converter(tmp_path, heap=64 * MIB).convert(ApprovedMarkdown(CYCLE), None)
    assert time.monotonic() - started < 30
    assert raised.value.detail is ConversionErrorDetail.MEMORY_LIMIT


def test_pinned_pandoc_reports_heap_exhaustion_with_status_251(tmp_path: Path) -> None:
    source = tmp_path / "cycle.md"
    source.write_text(CYCLE, encoding="utf-8")
    completed = subprocess.run(
        [
            "pandoc",
            *pandoc_module.pandoc_heap_arguments(64 * MIB),
            "--from=commonmark_x+footnotes",
            "--to=json",
            str(source),
        ],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=60,
    )
    assert completed.returncode in pandoc_module.GHC_HEAP_EXHAUSTED_STATUSES
