"""The isolated real engines convert both approved bibliography formats."""

import io
import json
import os
import zipfile
from dataclasses import replace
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
    CORPUS,
    DEFAULT_STYLE_WARNING,
    LINKS_WARNING,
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


def test_default_style_applies_when_only_bibliography_is_selected(
    tmp_path: Path,
) -> None:
    output, warnings = _convert(tmp_path, citation_archive(style=None))
    assert_citations_docx(output)
    assert warnings == [
        DEFAULT_STYLE_WARNING,
        MISSING_WARNING,
    ]


@pytest.mark.parametrize("kind", ["misc", "conference", "online"])
def test_common_bibtex_entry_types_render(tmp_path: Path, kind: str) -> None:
    bibliography = (
        f"@{kind}{{river, title={{Field Notes on Flow}}, author={{River, Sam}}, year={{2024}}}}"
    ).encode()
    output, warnings = _convert(
        tmp_path, citation_archive("references.bib", bibliography=bibliography)
    )
    text = docx_text(output)
    assert "Prior work (River, 2024, p. 12) measured flow." in text
    assert "field notes on flow" in text.casefold()
    assert warnings == [MISSING_WARNING]


@pytest.mark.parametrize(
    "url", ["ftp://example.test/ref", "mailto:author@example.test", "tel:+123456789"]
)
def test_unsafe_bibliography_links_warn_and_keep_the_reference(
    tmp_path: Path, url: str
) -> None:
    bibliography = json.dumps(
        [
            {
                "id": "river",
                "type": "article-journal",
                "title": "Field Notes on Flow",
                "DOI": "file://example.test/share/reference",
                "pmcId": "javascript://example.test",
                "URL": url,
            }
        ]
    ).encode()
    output, warnings = _convert(tmp_path, citation_archive(bibliography=bibliography))
    assert "Field Notes on Flow" in docx_text(output)
    assert warnings == [
        LINKS_WARNING,
        MISSING_WARNING,
    ]
    with zipfile.ZipFile(io.BytesIO(output)) as document:
        relationships = document.read("word/_rels/document.xml.rels")
        assert b"example.test" not in relationships
        assert url.encode() not in relationships


def test_unsafe_bibtex_link_is_removed_after_normalization(tmp_path: Path) -> None:
    source = citation_archive(
        "references.bib",
        bibliography=(
            b"@article{river, title={Field Notes on Flow}, doi={file://example.test/refs}}"
        ),
    )
    output, warnings = _convert(tmp_path, source)
    assert "field notes on flow" in docx_text(output).casefold()
    assert warnings == [
        LINKS_WARNING,
        MISSING_WARNING,
    ]


@pytest.mark.parametrize(
    ("filename", "note", "safe"),
    [
        ("references.json", "DOI: javascript://example.test/ref", False),
        ("references.json", "{:URL: file://example.test/ref}", False),
        ("references.bib", "DOI: javascript://example.test/ref", False),
        ("references.json", "DOI: 10.1234/river", True),
        ("references.bib", "DOI: 10.1234/river", True),
    ],
)
def test_citeproc_note_link_uses_link_policy(
    tmp_path: Path, filename: str, note: str, safe: bool
) -> None:
    if filename.endswith(".json"):
        records = json.loads((CORPUS / filename).read_bytes())
        records[0]["note"] = note
        bibliography = json.dumps(records).encode()
    else:
        bibliography = (
            f"@book{{river, title={{Field Notes on Flow}}, note={{{note}}}}}".encode()
        )
    output, warnings = _convert(
        tmp_path, citation_archive(filename, bibliography=bibliography)
    )
    assert "field notes on flow" in docx_text(output).casefold()
    assert warnings == ([MISSING_WARNING] if safe else [LINKS_WARNING, MISSING_WARNING])
    with zipfile.ZipFile(io.BytesIO(output)) as document:
        relationships = document.read("word/_rels/document.xml.rels")
        if safe:
            assert b"https://doi.org/10.1234/river" in relationships
        else:
            assert b"example.test" not in relationships
            assert "example.test/ref" in docx_text(output)


def test_bare_bibliography_url_renders_as_https(tmp_path: Path) -> None:
    references = json.loads((CORPUS / "references.json").read_bytes())
    references[0]["URL"] = "www.example.test/river"
    output, warnings = _convert(
        tmp_path, citation_archive(bibliography=json.dumps(references).encode())
    )
    assert warnings == [MISSING_WARNING]
    with zipfile.ZipFile(io.BytesIO(output)) as document:
        assert b"https://www.example.test/river" in document.read(
            "word/_rels/document.xml.rels"
        )


@pytest.mark.parametrize("identifier", ["refs", "chapter__refs"])
def test_bibliography_placeholder_preserves_its_markdown_link(
    tmp_path: Path, identifier: str
) -> None:
    references = json.loads((CORPUS / "references.json").read_bytes())
    references[0]["note"] = "{:URL: file://example.test/refs}"
    markdown = (CORPUS / "document.md").read_text(encoding="utf-8")
    markdown += (
        f"\n\n::: {{#{identifier}}}\n[Original](https://example.test/original)\n:::\n"
    )
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("document.md", markdown)
        archive.writestr("sources/references.json", json.dumps(references))
    output, warnings = _convert(tmp_path, data.getvalue())
    assert warnings == [LINKS_WARNING, MISSING_WARNING]
    text = docx_text(output)
    assert text.index("Original") < text.index("Field Notes on Flow")
    with zipfile.ZipFile(io.BytesIO(output)) as document:
        relationships = document.read("word/_rels/document.xml.rels")
        assert b"https://example.test/original" in relationships
        assert b"file://example.test/refs" not in relationships


def test_large_admitted_markdown_with_citations_renders(tmp_path: Path) -> None:
    limits = replace(
        INPUT_LIMITS,
        max_archive_bytes=2_000_000,
        max_member_uncompressed_bytes=2_000_000,
        max_total_uncompressed_bytes=2_000_000,
        max_markdown_bytes=2_000_000,
    )
    markdown = (CORPUS / "document.md").read_text(encoding="utf-8")
    markdown += "\n\n" + (("a few short words in a paragraph. " * 40) + "\n\n") * 900
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("document.md", markdown)
        package.write(CORPUS / "references.json", "sources/references.json")
    converter = PandocDocxConverter(
        PandocConfig(
            "pandoc", 45, 2, tmp_path, citation_ast_max_bytes=16 * 1024 * 1024
        ),
        os.environ,
    )
    output = DocxConversionService(converter).convert_document(
        prepare_archive(archive.getvalue(), limits, IMAGE_LIMITS), None
    )
    assert_citations_docx(output)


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
