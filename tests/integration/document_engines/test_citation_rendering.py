"""The isolated real engines convert both approved bibliography formats."""

import io
import os
import zipfile
from pathlib import Path

import pytest

from markweave.conversion.archive import prepare_archive
from markweave.conversion.errors import ConversionError
from markweave.conversion.pandoc import PandocConfig, PandocDocxConverter
from markweave.conversion.service import DocxConversionService
from markweave.templates.engines import (
    TemplateActivationContext,
    TemplateEngineConfig,
    validate_csl_for_activation,
)
from markweave.templates.errors import TemplateValidationError
from markweave.templates.validation import APPROVED_FONT_POLICY
from tests.golden.citations import (
    MISSING_WARNING,
    STYLES,
    assert_citations_docx,
    assert_citations_pdf,
    citation_archive,
    docx_text,
)
from tests.integration.document_engines.test_archive_images import (
    IMAGE_LIMITS,
    INPUT_LIMITS,
)
from tests.integration.document_engines.test_libreoffice_pdf import (
    _converter,
    _reference_docx,
    _trace,
)
from tests.integration.document_engines.test_template_activation import (
    LIMITS as TEMPLATE_LIMITS,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_pandoc,
    pytest.mark.requires_linux,
]


def _convert(
    workspace: Path, source: bytes, reference: bytes | None = None
) -> tuple[bytes, list[str]]:
    converter = PandocDocxConverter(
        PandocConfig("pandoc", 30, 2, workspace), os.environ
    )
    document = prepare_archive(source, INPUT_LIMITS, IMAGE_LIMITS)
    warnings: list[str] = []
    output = DocxConversionService(converter).convert_document(
        document, reference, warnings=warnings, strict=True
    )
    return output, warnings


@pytest.mark.parametrize("filename", ["references.json", "references.bib"])
def test_citations_match_docx_golden(tmp_path: Path, filename: str) -> None:
    output, warnings = _convert(tmp_path, citation_archive(filename))
    assert_citations_docx(output)
    assert warnings == [MISSING_WARNING]


@pytest.mark.requires_libreoffice
def test_citations_match_pdf_golden(tmp_path: Path) -> None:
    reference = _reference_docx()
    docx, warnings = _convert(tmp_path, citation_archive(), reference)
    assert warnings == [MISSING_WARNING]
    assert_citations_pdf(_converter(tmp_path).convert(docx, _trace(reference)).pdf)


def test_user_metadata_cannot_override_local_citeproc_inputs(tmp_path: Path) -> None:
    source = citation_archive(
        additional_metadata=(
            "\ncitation-abbreviations: http://127.0.0.1/abbreviations"
            "\nreferences: [{id: absent, type: book, title: Unapproved reference}]"
            "\nsuppress-bibliography: true"
        ),
    )
    output, warnings = _convert(tmp_path, source)
    assert_citations_docx(output)
    assert "Unapproved reference" not in docx_text(output)
    assert warnings == [MISSING_WARNING]


def test_bibliography_markup_is_rendered_as_text_without_relationships(
    tmp_path: Path,
) -> None:
    source = citation_archive(
        bibliography=b'[{"id":"river","type":"book","title":"<img src=\\"https://example.org/a.png\\"/>"}]'
    )
    output, warnings = _convert(tmp_path, source)
    assert warnings == [MISSING_WARNING]
    with zipfile.ZipFile(io.BytesIO(output)) as document:
        assert b"example.org" not in document.read("word/_rels/document.xml.rels")


@pytest.mark.parametrize(
    "bibliography",
    [
        b"Invalid bibliography",
        b"@book{river,title={A}}\n@book{river,title={B}}",
        b"\xff",
        b"@book{broken, title={",
    ],
)
def test_invalid_bibtex_fails_with_safe_validation(
    tmp_path: Path, bibliography: bytes
) -> None:
    with pytest.raises(ConversionError, match="UTF-8 BibTeX or CSL-JSON"):
        _convert(
            tmp_path, citation_archive("references.bib", bibliography=bibliography)
        )


@pytest.mark.parametrize(
    ("filename", "bibliography"),
    [
        ("references.json", b'[{"id":"river","type":"book","title":"<i>Flow</i>"}]'),
        ("references.bib", rb"@book{river,title={\emph{Flow}}}"),
    ],
)
def test_reference_typography_is_rendered(
    tmp_path: Path, filename: str, bibliography: bytes
) -> None:
    output, _ = _convert(
        tmp_path, citation_archive(filename, bibliography=bibliography)
    )
    assert "Flow" in docx_text(output)
    assert "&lt;i&gt;" not in docx_text(output)


def test_csl_activation_requires_real_citeproc_validation(tmp_path: Path) -> None:
    context = TemplateActivationContext(
        TEMPLATE_LIMITS,
        APPROVED_FONT_POLICY,
        TemplateEngineConfig("pandoc", "soffice", 30, 2, tmp_path),
        os.environ,
    )
    style = (STYLES / "harvard-cite-them-right-1.csl").read_bytes()
    assert validate_csl_for_activation(style, context).kind == "csl"
    bad_style = (
        b'<style xmlns="http://purl.org/net/xbiblio/csl" version="1.0" class="in-text">'
        b"<citation><layout><unknown/></layout></citation>"
        b'<bibliography><layout><text variable="title"/></layout></bibliography></style>'
    )
    with pytest.raises(TemplateValidationError, match="could not process the CSL"):
        validate_csl_for_activation(bad_style, context)


@pytest.mark.parametrize(
    ("citation", "bibliography", "has_content"),
    [
        ("<group/>", "<group/>", False),
        ('<text variable="title"/>', '<text variable="title"/>', True),
        ('<text value="†"/>', '<text variable="title"/>', True),
    ],
)
def test_note_style_activation_checks_rendered_content_instead_of_note_markers(
    tmp_path: Path, citation: str, bibliography: str, has_content: bool
) -> None:
    context = TemplateActivationContext(
        TEMPLATE_LIMITS,
        APPROVED_FONT_POLICY,
        TemplateEngineConfig("pandoc", "soffice", 30, 2, tmp_path),
        os.environ,
    )
    style = (
        '<style xmlns="http://purl.org/net/xbiblio/csl" version="1.0" class="note">'
        f"<citation><layout>{citation}</layout></citation>"
        f"<bibliography><layout>{bibliography}</layout></bibliography></style>"
    ).encode()
    if has_content:
        assert validate_csl_for_activation(style, context).kind == "csl"
    else:
        with pytest.raises(
            TemplateValidationError, match="render a citation and bibliography"
        ):
            validate_csl_for_activation(style, context)
