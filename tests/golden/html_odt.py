"""Structural goldens for self-contained HTML and ODT outputs."""

from __future__ import annotations

import io
import re
import zipfile
from html.parser import HTMLParser

from defusedxml.ElementTree import fromstring

from markweave.conversion.html_output import (
    CONTENT_SECURITY_POLICY,
    validate_html_output,
)

ODT_MIMETYPE = b"application/vnd.oasis.opendocument.text"
_OFFICE = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
_STYLE = "urn:oasis:names:tc:opendocument:xmlns:style:1.0"
_TEXT = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
_FO = "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"
_DRAW = "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
_XLINK = "http://www.w3.org/1999/xlink"
_REMOTE = re.compile(r"(?:https?:)?//|url\(", re.IGNORECASE)


class _HtmlInventory(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.csp: list[str] = []
        self.image_sources: list[str] = []
        self.tags: set[str] = set()
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.add(tag)
        values = dict(attrs)
        if tag == "meta" and values.get("http-equiv") == "Content-Security-Policy":
            self.csp.append(values.get("content") or "")
        if tag == "img":
            self.image_sources.append(values.get("src") or "")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def assert_self_contained_html(content: bytes) -> _HtmlInventory:
    """Assert the delivered HTML policy and return its structural inventory."""

    validate_html_output(content)
    inventory = _HtmlInventory()
    inventory.feed(content.decode("utf-8"))
    inventory.close()
    assert inventory.csp == [CONTENT_SECURITY_POLICY]
    assert not {"script", "iframe", "object", "embed", "link", "form"} & inventory.tags
    assert all(source.startswith("data:image/") for source in inventory.image_sources)
    style = content.decode("utf-8").split("<style>", 1)[1].split("</style>", 1)[0]
    assert _REMOTE.search(style) is None
    return inventory


def odt_parts(content: bytes) -> dict[str, bytes]:
    """Return every ODT member after asserting the OpenDocument package shape."""

    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        first = archive.infolist()[0]
        assert first.filename == "mimetype"
        assert first.compress_type == zipfile.ZIP_STORED
        parts = {name: archive.read(name) for name in archive.namelist()}
    assert parts["mimetype"] == ODT_MIMETYPE
    assert {"content.xml", "styles.xml", "META-INF/manifest.xml"} <= set(parts)
    assert not any(name.startswith(("Basic/", "Scripts/")) for name in parts)
    return parts


def odt_text(parts: dict[str, bytes]) -> str:
    """Return the visible text of the ODT body."""

    root = fromstring(parts["content.xml"])
    body = root.find(f"{{{_OFFICE}}}body")
    assert body is not None
    return " ".join(" ".join(body.itertext()).split())


def odt_heading_colors(parts: dict[str, bytes]) -> dict[str, str]:
    """Return the text colors of the named heading paragraph styles."""

    root = fromstring(parts["styles.xml"])
    colors: dict[str, str] = {}
    for style in root.iter(f"{{{_STYLE}}}style"):
        name = style.get(f"{{{_STYLE}}}name", "")
        properties = style.find(f"{{{_STYLE}}}text-properties")
        color = None if properties is None else properties.get(f"{{{_FO}}}color")
        if name.startswith("Heading_20_") and color:
            colors[name] = color.lower()
    return colors


def odt_table_of_contents_entries(parts: dict[str, bytes]) -> list[str]:
    """Return the populated table-of-contents entry texts."""

    root = fromstring(parts["content.xml"])
    entries: list[str] = []
    for index in root.iter(f"{{{_TEXT}}}table-of-content"):
        body = index.find(f"{{{_TEXT}}}index-body")
        if body is None:
            continue
        entries.extend(
            " ".join(" ".join(paragraph.itertext()).split())
            for paragraph in body.iter(f"{{{_TEXT}}}p")
        )
    return [entry for entry in entries if entry]


def odt_image_targets(parts: dict[str, bytes]) -> list[str]:
    """Return the package-internal targets of every embedded ODT image."""

    root = fromstring(parts["content.xml"])
    targets = [
        image.get(f"{{{_XLINK}}}href", "") for image in root.iter(f"{{{_DRAW}}}image")
    ]
    assert all(target in parts for target in targets)
    return targets
