"""The pinned forward engines preserve cross-reference text and native math."""

import os
from pathlib import Path

import pytest

from markweave.conversion.archive import prepare_archive
from markweave.conversion.pandoc import PandocConfig, PandocDocxConverter
from markweave.conversion.service import DocxConversionService
from markweave.presentations.pandoc import PandocPptxConverter
from tests.golden.cross_references import (
    UNRESOLVED_WARNING,
    assert_cross_reference_openxml,
    assert_cross_reference_pdf,
    cross_reference_archive,
)
from tests.integration.document_engines.test_archive_images import (
    IMAGE_LIMITS,
    INPUT_LIMITS,
)
from tests.integration.document_engines.test_libreoffice_pdf import (
    _converter,
    _reference_docx,
    _trace,
    _workspace,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_pandoc]


def _convert(
    workspace: Path, converter_type: type[PandocDocxConverter], reference: bytes | None
) -> bytes:
    converter = converter_type(PandocConfig("pandoc", 30, 2, workspace), os.environ)
    document = prepare_archive(cross_reference_archive(), INPUT_LIMITS, IMAGE_LIMITS)
    warnings: list[str] = []
    output = DocxConversionService(converter).convert_document(
        document, reference, warnings=warnings
    )
    assert warnings == [UNRESOLVED_WARNING]
    return output


@pytest.mark.parametrize(
    ("converter_type", "format"),
    [(PandocDocxConverter, "docx"), (PandocPptxConverter, "pptx")],
)
def test_openxml_cross_reference_golden(
    tmp_path: Path, converter_type: type[PandocDocxConverter], format: str
) -> None:
    assert_cross_reference_openxml(_convert(tmp_path, converter_type, None), format)


@pytest.mark.requires_libreoffice
def test_pdf_cross_reference_golden(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    reference = _reference_docx()
    docx = _convert(workspace, PandocDocxConverter, reference)
    result = _converter(workspace).convert(docx, _trace(reference))
    assert_cross_reference_pdf(result.pdf)


def test_literal_references_do_not_trigger_warnings(tmp_path: Path) -> None:
    converter = PandocDocxConverter(PandocConfig("pandoc", 30, 2, tmp_path), os.environ)
    warnings: list[str] = []
    output = DocxConversionService(converter).convert(
        "Literal `@fig:unknown` and user@tbl:example.\n\n```\n@eq:unknown\n```\n",
        None,
        warnings=warnings,
    )
    assert output.startswith(b"PK")
    assert warnings == []
