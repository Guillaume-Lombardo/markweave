"""Editable PowerPoint writer using the existing isolated Pandoc process adapter."""

import io
import re
import zipfile
from collections.abc import Callable, Mapping
from xml.dom import Node, minidom
from xml.parsers.expat import ExpatError

from defusedxml.common import DefusedXmlException
from defusedxml.minidom import parseString

from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.pandoc import PandocConfig, PandocDocxConverter
from markweave.presentations.models import MAX_SLIDE_LEVEL

_DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"
_MARK_START = "x-markweave-html-start"
_MARK_END = "x-markweave-html-end"
_PROGRESS_INTERVAL = 256
_TEXT_PART = re.compile(r"ppt/(?:slides/slide|notesSlides/notesSlide)[0-9]+\.xml")
_AFTER_HIGHLIGHT = frozenset(
    {
        "uLnTx",
        "uLn",
        "uFillTx",
        "uFill",
        "latin",
        "ea",
        "cs",
        "sym",
        "hlinkClick",
        "hlinkMouseOver",
        "rtl",
        "extLst",
    }
)


def _drawing_children(element: minidom.Element, name: str) -> list[minidom.Element]:
    return [
        child
        for child in element.childNodes
        if isinstance(child, minidom.Element)
        and child.namespaceURI == _DRAWING
        and child.localName == name
    ]


def _highlight_run(properties: minidom.Element, document: minidom.Document) -> None:
    for existing in _drawing_children(properties, "highlight"):
        properties.removeChild(existing)
    highlight = document.createElementNS(_DRAWING, "a:highlight")
    color = document.createElementNS(_DRAWING, "a:srgbClr")
    color.setAttribute("val", "FFFF00")
    highlight.appendChild(color)
    following = next(
        (
            child
            for child in properties.childNodes
            if child.nodeType == Node.ELEMENT_NODE
            and child.localName in _AFTER_HIGHLIGHT
        ),
        None,
    )
    properties.insertBefore(highlight, following)


def _highlight_paragraph(
    document: minidom.Document,
    paragraph: minidom.Element,
    depth: int,
    check_progress: Callable[[], None],
) -> int:
    kept = []
    previous = None
    for index, child in enumerate(paragraph.childNodes):
        if index % _PROGRESS_INTERVAL == 0:
            check_progress()
        if (
            isinstance(child, minidom.Element)
            and child.namespaceURI == _DRAWING
            and child.localName == "r"
        ):
            properties = _drawing_children(child, "rPr")
            boundary = properties[0].getAttribute("lang") if properties else ""
            if boundary in {_MARK_START, _MARK_END}:
                depth = max(0, depth + (1 if boundary == _MARK_START else -1))
                child.unlink()
                continue
            if depth:
                if properties:
                    formatting = properties[0]
                else:
                    formatting = document.createElementNS(_DRAWING, "a:rPr")
                    child.insertBefore(formatting, child.firstChild)
                _highlight_run(formatting, document)
        child.previousSibling = previous
        if previous is not None:
            previous.nextSibling = child
        previous = child
        kept.append(child)
    if previous is not None:
        previous.nextSibling = None
    paragraph.childNodes[:] = kept
    return depth


def _highlight_text_part(xml: bytes, check_progress: Callable[[], None]) -> bytes:
    with parseString(xml) as document:
        previous_parent = None
        depth = 0
        for paragraph in document.getElementsByTagNameNS(_DRAWING, "p"):
            if paragraph.parentNode is not previous_parent:
                depth = 0
                previous_parent = paragraph.parentNode
            depth = _highlight_paragraph(document, paragraph, depth, check_progress)
        check_progress()
        return document.toxml(encoding="utf-8")


class PandocPptxConverter(PandocDocxConverter):
    output_format = "pptx"
    required_parts = frozenset(
        {"[Content_Types].xml", "_rels/.rels", "ppt/presentation.xml"}
    )
    applies_document_options = False

    def __init__(
        self,
        config: PandocConfig,
        host_environment: Mapping[str, str],
        *,
        slide_level: int = 2,
    ) -> None:
        super().__init__(config, host_environment)
        if type(slide_level) is not int or not 0 <= slide_level <= MAX_SLIDE_LEVEL:
            raise ValueError("Invalid slide heading level")
        self.extra_arguments = (f"--slide-level={slide_level}",)

    def _finalize_output(
        self, content: bytes, _check_progress: Callable[[], None]
    ) -> bytes:
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                parts = {}
                for part in archive.namelist():
                    if _TEXT_PART.fullmatch(part):
                        _check_progress()
                        xml = archive.read(part)
                        if _MARK_START.encode() in xml or _MARK_END.encode() in xml:
                            parts[part] = _highlight_text_part(xml, _check_progress)
                if not parts:
                    _check_progress()
                    return content
                result = io.BytesIO()
                with zipfile.ZipFile(result, "w") as rewritten:
                    for member in archive.infolist():
                        _check_progress()
                        data = parts.get(member.filename)
                        rewritten.writestr(
                            member, archive.read(member) if data is None else data
                        )
                content = result.getvalue()
                _check_progress()
                return content
        except DefusedXmlException, ExpatError, zipfile.BadZipFile:
            raise ConversionError(
                ConversionErrorCode.INVALID_PPTX,
                "Pandoc produced an invalid PPTX document.",
            ) from None
