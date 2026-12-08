"""Semantic goldens for the approved HTML subset."""

import io
import re
import zipfile
from pathlib import Path

from defusedxml.ElementTree import fromstring
from PIL import Image
from pypdf import PdfReader

HTML_POLICY_SOURCE = "tests/corpus/html-policy/document.md"
UNFINISHED_ACTIVE_TEXT = ("<script", "<?xml", "<![CDATA[", "<!DOCTYPE")

_WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"
_PRESENTATION = "http://schemas.openxmlformats.org/presentationml/2006/main"
_RELATIONSHIPS = "http://schemas.openxmlformats.org/package/2006/relationships"
_EXPECTED_TEXT = (
    "Before break",
    "After break",
    "Welcome to the stack.",
    "Deployment details",
    "stacks/<stack>/settings",
    "Option<T>",
    "a <b and c > d",
    "Bold A",
    "Bold B",
    "Italic A",
    "Italic B",
    "Underline A",
    "Underline B",
    "Strike A",
    "Strike B",
    "Strike C",
    "Subscript",
    "Superscript",
    "Key text",
    "Code text",
    "Highlighted text",
    "Nested mark",
    "Open the guide",
    "Quoted bold",
    "quoted link",
    "<b onclick=sample tag stays text",
    "no-break title",
    "After rule.",
    *UNFINISHED_ACTIVE_TEXT,
)


def _assert_text(text: str) -> None:
    for phrase in _EXPECTED_TEXT:
        assert phrase in text, phrase
    assert "Editorial note" not in text
    assert "markweave-html-" not in text
    # A tag continued on a blockquote line keeps no attribute text.
    assert "Quoted guide" not in text
    assert "title=" not in text


def html_source_package(root: Path) -> bytes:
    image = io.BytesIO()
    Image.new("RGB", (4, 3), "blue").save(image, format="PNG")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("document.md", (root / HTML_POLICY_SOURCE).read_bytes())
        archive.writestr("figure.png", image.getvalue())
    return output.getvalue()


def assert_html_docx(content: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = fromstring(archive.read("word/document.xml"))
        relationships = fromstring(archive.read("word/_rels/document.xml.rels"))
    w = f"{{{_WORD}}}"
    _assert_text("".join(node.text or "" for node in root.iter(w + "t")))
    runs = {run.findtext(w + "t"): run.find(w + "rPr") for run in root.iter(w + "r")}
    for phrases, style in (
        (("Deployment details", "Bold A", "Bold B", "Quoted bold"), "b"),
        (("Italic A", "Italic B"), "i"),
        (("Underline A", "Underline B"), "u"),
        (("Strike A", "Strike B", "Strike C"), "strike"),
        (("Key text", "Code text"), "rStyle"),
    ):
        for phrase in phrases:
            properties = runs[phrase]
            assert properties is not None and properties.find(w + style) is not None
    for phrase, style, value in (
        ("Subscript", "vertAlign", "subscript"),
        ("Superscript", "vertAlign", "superscript"),
        ("Highlighted text", "highlight", "yellow"),
    ):
        properties = runs[phrase]
        assert properties is not None
        element = properties.find(w + style)
        assert element is not None and element.attrib[w + "val"] == value
    assert root.find(f".//{w}tc//{w}br") is not None
    assert root.find(f".//{w}pict") is not None
    assert root.find(f".//{w}drawing") is not None
    assert {"new-anchor", "old-anchor"} <= {
        node.attrib[w + "name"] for node in root.iter(w + "bookmarkStart")
    }
    assert {
        "https://example.com/guide",
        "https://example.com/quoted",
        "https://example.com/no-break",
    } <= {
        node.attrib.get("Target")
        for node in relationships.iter(f"{{{_RELATIONSHIPS}}}Relationship")
    }


def assert_html_pptx(content: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        slides = [
            name
            for name in archive.namelist()
            if re.fullmatch(r"ppt/slides/slide[0-9]+\.xml", name)
        ]
        # A title, the formatting examples, and the figure, with the rule on slide 2.
        assert len(slides) == 3
        root = fromstring(archive.read("ppt/slides/slide2.xml"))
        figure = fromstring(archive.read("ppt/slides/slide3.xml"))
        assert figure.find(f".//{{{_PRESENTATION}}}pic") is not None
    a = f"{{{_DRAWING}}}"
    text = "".join(node.text or "" for node in root.iter(a + "t"))
    _assert_text(text)
    assert "──────────" in text
    assert root.find(f".//{a}tc//{a}br") is not None
    runs = {run.findtext(a + "t"): run.find(a + "rPr") for run in root.iter(a + "r")}
    for phrases, style, value in (
        (("Deployment details", "Bold A", "Bold B"), "b", "1"),
        (("Italic A", "Italic B"), "i", "1"),
        (("Underline A", "Underline B"), "u", "sng"),
        (("Strike A", "Strike B", "Strike C"), "strike", "sngStrike"),
        (("Subscript",), "baseline", "-25000"),
        (("Superscript",), "baseline", "30000"),
    ):
        for phrase in phrases:
            properties = runs[phrase]
            assert properties is not None and properties.get(style) == value
    assert root.find(f".//{a}hlinkClick") is not None
    for phrase in ("Highlighted text", "Nested mark"):
        properties = runs[phrase]
        assert properties is not None
        marker = properties.find(f"{a}highlight/{a}srgbClr")
        assert marker is not None and marker.attrib["val"] == "FFFF00"
    assert runs["Nested mark"].get("b") == "1"


def assert_html_pdf(content: bytes) -> None:
    reader = PdfReader(io.BytesIO(content))
    assert any(page.images for page in reader.pages)
    text = " ".join(" ".join(page.extract_text() for page in reader.pages).split())
    _assert_text(text)
