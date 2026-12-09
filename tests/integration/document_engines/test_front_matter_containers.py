"""Real Pandoc tests for front matter lookalikes in a first container (T233)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from markweave.conversion import pandoc as pandoc_module
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.pandoc import MIB, PandocConfig, PandocDocxConverter
from markweave.conversion.service import DocxConversionService
from markweave.conversion.validation import PANDOC_READER, validate_markdown
from tests.front_matter_corpus import CONTAINER_LEAD_DOCUMENTS
from tests.golden.limits import ArchiveLimits
from tests.golden.openxml import inspect_docx

pytestmark = [pytest.mark.integration, pytest.mark.requires_pandoc]
DOCX_LIMITS = ArchiveLimits(200, 5_000_000, 20_000_000, 200.0)
# Every Pandoc process in this module runs below this heap.
SAFE_HEAP = 200 * MIB


def _service(tmp_path: Path) -> DocxConversionService:
    return DocxConversionService(
        PandocDocxConverter(
            PandocConfig(
                "pandoc",
                30.0,
                2.0,
                tmp_path,
                writer_heap_bytes=SAFE_HEAP,
                reader_heap_bytes=SAFE_HEAP,
            ),
            os.environ,
        )
    )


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


@pytest.mark.parametrize(
    ("markdown", "block", "text"),
    CONTAINER_LEAD_DOCUMENTS.values(),
    ids=list(CONTAINER_LEAD_DOCUMENTS),
)
def test_first_container_converts_as_pandoc_reads_it(
    tmp_path: Path, markdown: str, block: str, text: str
) -> None:
    original = _read_pandoc_ast(markdown)
    assert original["meta"] == {}
    assert original["blocks"][0]["t"] == block
    assert _read_pandoc_ast(validate_markdown(markdown).text) == original
    snapshot = inspect_docx(_service(tmp_path).convert(markdown, None), DOCX_LIMITS)
    assert any(text in line for line in snapshot.document_text)


def test_document_start_front_matter_is_still_checked(tmp_path: Path) -> None:
    with pytest.raises(ConversionError) as captured:
        _service(tmp_path).convert("---\na: &x 1\nb: *x\n---\n- a--b item\n", None)
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert "anchors or aliases" in str(captured.value)
