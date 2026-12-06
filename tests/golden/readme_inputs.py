"""Golden README package and semantic DOCX/PDF checks for D18 and D19."""

import io
import zipfile
from pathlib import Path

from defusedxml.ElementTree import fromstring
from PIL import Image
from pypdf import PdfReader

_README = Path("tests/corpus/readme-inputs/README.md")
_EXPECTED_LINKS = {
    "https://example.test/badges/build.svg",
    "https://example.test/coverage",
    "mailto:maintainers@example.test",
    "mailto:docs@example.test",
    "tel:+15550101010",
}
_EXPECTED_LABELS = (
    "Build passing",
    "Coverage",
    "Local guide",
    "Shared guide",
    "Windows guide",
    "Reference guide",
)
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _animation(kind: str) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (4, 3), "red").save(
        output,
        kind,
        save_all=True,
        append_images=[Image.new("RGB", (4, 3), "blue")],
        duration=100,
        lossless=True,
    )
    return output.getvalue()


def readme_package() -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "./README.md", _README.read_text(encoding="utf-8").encode("utf-16")
        )
        archive.writestr("__MACOSX/._README.md", b"macOS resource fork")
        archive.writestr("assets/.DS_Store", b"macOS directory metadata")
        archive.writestr("assets/logo.gif", _animation("GIF"))
        archive.writestr("assets/icon.webp", _animation("WEBP"))
        archive.writestr(
            "assets/diagram.svg",
            '<!DOCTYPE svg SYSTEM "https://example.test/vector.dtd">'
            '<svg xmlns="http://www.w3.org/2000/svg" width="72pt" height="100%" '
            'viewBox="0 0 96 48"><rect width="100%" height="100%" fill="green"/></svg>',
        )
        archive.writestr("assets/unused.png", b"intentionally not an image")
        archive.writestr("notes.txt", b"Unrelated notes")
    return output.getvalue()


def assert_readme_warnings(warnings: list[str]) -> None:
    for phrase in (
        "remote_image_omitted",
        "file_link_removed",
        "image_suffix_removed",
        "archive_unused_images",
        "archive_extra_members",
        "assets/logo.gif",
        "assets/icon.webp",
    ):
        assert any(phrase in warning for warning in warnings), (phrase, warnings)
    assert all(
        "__MACOSX" not in warning and ".DS_Store" not in warning for warning in warnings
    )


def assert_readme_docx(content: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        document = fromstring(archive.read("word/document.xml"))
        relationships = fromstring(archive.read("word/_rels/document.xml.rels"))
        types = fromstring(archive.read("[Content_Types].xml"))
        links = {
            node.attrib["Target"]
            for node in relationships
            if node.attrib.get("TargetMode") == "External"
        }
        assert links == _EXPECTED_LINKS
        text = " ".join(node.text or "" for node in document.iter(_WORD + "t"))
        for label in _EXPECTED_LABELS:
            assert label in text
        media = [
            entry for entry in archive.namelist() if entry.startswith("word/media/")
        ]
        assert len(media) == 3
        image_types = {
            node.attrib.get("PartName"): node.attrib.get("ContentType")
            for node in types
        }
        pixels = []
        for entry in media:
            assert entry.endswith(".png")
            assert image_types.get("/" + entry) == "image/png"
            with Image.open(io.BytesIO(archive.read(entry))) as image:
                assert image.format == "PNG"
                pixels.append((image.size, image.convert("RGB").getpixel((0, 0))))
        assert sorted(pixels) == [
            ((4, 3), (255, 0, 0)),
            ((4, 3), (255, 0, 0)),
            ((96, 48), (0, 128, 0)),
        ]


def assert_readme_pdf(content: bytes) -> None:
    pdf = PdfReader(io.BytesIO(content))
    text = " ".join(" ".join(page.extract_text() for page in pdf.pages).split())
    for label in _EXPECTED_LABELS:
        assert label in text
    links = set()
    for page in pdf.pages:
        for reference in page.get("/Annots", []):
            action = reference.get_object().get("/A")
            if action is not None:
                action = action.get_object()
                if action.get("/S") == "/URI":
                    links.add(str(action["/URI"]))
    assert links == _EXPECTED_LINKS


def assert_readme_pptx(content: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        members = archive.namelist()
        slides = [
            fromstring(archive.read(name))
            for name in members
            if name.startswith("ppt/slides/slide") and name.endswith(".xml")
        ]
        drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
        text = " ".join(
            node.text or "" for slide in slides for node in slide.iter(drawing + "t")
        )
        for label in _EXPECTED_LABELS:
            assert label in text
        external = {
            relation.attrib["Target"]
            for name in members
            if name.startswith("ppt/slides/_rels/") and name.endswith(".rels")
            for relation in fromstring(archive.read(name))
            if relation.attrib.get("TargetMode") == "External"
        }
        assert external == _EXPECTED_LINKS
        types = fromstring(archive.read("[Content_Types].xml"))
        assert any(
            entry.attrib.get("Extension") == "png"
            and entry.attrib.get("ContentType") == "image/png"
            for entry in types
        )
        media = [name for name in members if name.startswith("ppt/media/")]
        assert media
        for name in media:
            assert name.endswith(".png")
            assert archive.read(name).startswith(b"\x89PNG\r\n\x1a\n")
