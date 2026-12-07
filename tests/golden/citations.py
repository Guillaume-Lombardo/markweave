"""Shared citation corpus and structural DOCX/PDF golden assertions."""

import io
import re
import zipfile
from pathlib import Path

from defusedxml import ElementTree
from pypdf import PdfReader

from tests.golden.openxml import WORD_NAMESPACE

CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "citations"
STYLES = Path(__file__).resolve().parents[2] / "src/markweave/conversion/csl"
MISSING_WARNING = (
    "[citations_missing] Some citation keys were absent from the bibliography."
)
DEFAULT_STYLE_WARNING = (
    "[citation_style_default] The bundled Harvard citation style was used."
)
LINKS_WARNING = "[bibliography_links] Some bibliography links were removed."
GOLDEN = (
    "Prior work (River, 2024, p. 12) measured flow.",
    "Literal code [@literal] and an escaped citation [@escaped].",
    "River, S. (2024) Field Notes on Flow. Example Press.",
)


def citation_archive(
    filename: str = "references.json",
    *,
    style: str | None = "harvard-cite-them-right@1",
    bibliography: bytes | None = None,
    additional_metadata: str = "",
    bibliography_selector: str | None = None,
) -> bytes:
    markdown = (CORPUS / "document.md").read_text(encoding="utf-8")
    style_line = f"csl: {style}\n" if style is not None else ""
    extra_lines = f"{additional_metadata.strip()}\n" if additional_metadata else ""
    markdown = markdown.replace("references.json", bibliography_selector or filename)
    markdown = markdown.replace(
        "csl: harvard-cite-them-right@1\n", style_line + extra_lines
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("document.md", markdown)
        archive.writestr(
            f"sources/{filename}",
            (CORPUS / filename).read_bytes() if bibliography is None else bibliography,
        )
    return output.getvalue()


def docx_text(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        document = ElementTree.fromstring(archive.read("word/document.xml"))
    namespace = f"{{{WORD_NAMESPACE}}}"
    return "\n".join(
        "".join(node.text or "" for node in paragraph.iter(f"{namespace}t"))
        for paragraph in document.iter(f"{namespace}p")
    )


def assert_citations_docx(content: bytes) -> None:
    text = docx_text(content)
    assert all(value in text for value in GOLDEN), text
    assert "absent?" in text


def assert_citations_pdf(content: bytes) -> None:
    pages = PdfReader(io.BytesIO(content)).pages
    assert len(pages) == 1
    text = re.sub(r"\s+", " ", pages[0].extract_text())
    assert all(value in text for value in GOLDEN), text
    assert "absent?" in text
