"""Convert a macOS README package through real Pandoc and LibreOffice."""

import os
import socket
from pathlib import Path

import pytest

from markweave.conversion.archive import prepare_archive
from markweave.conversion.pandoc import PandocConfig, PandocDocxConverter
from markweave.conversion.service import DocxConversionService
from markweave.presentations.models import PresentationOptions
from markweave.presentations.pandoc import PandocPptxConverter
from markweave.presentations.preparation import plan_presentation
from tests.golden.readme_inputs import (
    assert_readme_docx,
    assert_readme_pdf,
    assert_readme_pptx,
    assert_readme_warnings,
    readme_package,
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


def _service(workspace: Path) -> DocxConversionService:
    return DocxConversionService(
        PandocDocxConverter(PandocConfig("pandoc", 30.0, 2.0, workspace), os.environ)
    )


def test_mac_readme_docx_golden(tmp_path: Path) -> None:
    warnings: list[str] = []
    content = _service(_workspace(tmp_path)).convert_archive(
        readme_package(), None, INPUT_LIMITS, IMAGE_LIMITS, warnings=warnings
    )
    assert_readme_docx(content)
    assert_readme_warnings(warnings)


@pytest.mark.requires_libreoffice
def test_mac_readme_pdf_golden(tmp_path: Path) -> None:
    reference = _reference_docx()
    workspace = _workspace(tmp_path)
    docx = _service(workspace).convert_archive(
        readme_package(), reference, INPUT_LIMITS, IMAGE_LIMITS
    )
    artifact = _converter(workspace).convert(docx, _trace(reference))
    assert_readme_pdf(artifact.pdf)


def test_remote_badge_never_opens_a_connection(tmp_path: Path) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.setblocking(False)
        port = listener.getsockname()[1]
        warnings: list[str] = []
        docx = _service(_workspace(tmp_path)).convert(
            f"![Badge](http://127.0.0.1:{port}/badge.png)", None, warnings=warnings
        )
        assert docx and warnings[0].startswith("remote_image_omitted")
        with pytest.raises(BlockingIOError):
            listener.accept()


def test_mac_readme_pptx_golden(tmp_path: Path) -> None:
    document = prepare_archive(readme_package(), INPUT_LIMITS, IMAGE_LIMITS)
    plan = plan_presentation(document, PresentationOptions())
    converter = PandocPptxConverter(
        PandocConfig("pandoc", 30.0, 2.0, _workspace(tmp_path)), os.environ
    )
    assert_readme_pptx(
        DocxConversionService(converter).convert_document(plan.document, None)
    )
    assert_readme_warnings(list(plan.warnings))
