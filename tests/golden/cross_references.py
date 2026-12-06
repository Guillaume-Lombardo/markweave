"""Shared text and OpenXML expectations for the cross-reference corpus."""

import io
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from pypdf import PdfReader

CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "cross-references"
UNRESOLVED_WARNING = "Some cross-references could not be resolved."

_NUMBERED_TEXT = (
    "See Figure 1, (Table 1), and Equation 1. Then see “Equation 2”.",
    "Unknown \u2018@fig:absent\u2019. Code @fig:sample.",
    "Figure 1: Sample image",
    "Table 1: Measured values",
)


def cross_reference_archive() -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name in ("document.md", "figure.png"):
            archive.writestr(name, (CORPUS / name).read_bytes())
    return output.getvalue()


def assert_cross_reference_openxml(content: bytes, format: str) -> None:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        parts = (
            ["word/document.xml"]
            if format == "docx"
            else sorted(
                name
                for name in archive.namelist()
                if re.fullmatch(r"ppt/slides/slide[0-9]+\.xml", name)
            )
        )
        roots = [
            ElementTree.fromstring(archive.read(part))  # noqa: S314 - generated fixture
            for part in parts
        ]
    paragraphs = [
        "".join(node.text or "" for node in paragraph.findall(".//{*}t"))
        for root in roots
        for paragraph in root.findall(".//{*}p")
    ]
    text = " ".join(paragraphs)
    for expected in _NUMBERED_TEXT:
        assert expected in text
    assert [line for line in paragraphs if line.startswith("Equation ")] == [
        "Equation 1",
        "Equation 2",
    ]
    assert sum(len(root.findall(".//{*}oMath")) for root in roots) == 2


def assert_cross_reference_pdf(content: bytes) -> None:
    reader = PdfReader(io.BytesIO(content))
    text = " ".join(" ".join(page.extract_text() for page in reader.pages).split())
    for expected in _NUMBERED_TEXT:
        assert expected in text
    assert re.search(r"Equation 1 .*Equation 2", text[text.index("Equations") :])
