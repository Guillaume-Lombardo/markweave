"""Validation for independent, local Citation Style Language styles."""

from __future__ import annotations

import hashlib
import re
from graphlib import CycleError, TopologicalSorter
from xml.etree.ElementTree import ParseError, TreeBuilder

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import DefusedXMLParser

from markweave.templates.errors import (
    TemplateValidationError,
    TemplateValidationErrorCode,
)
from markweave.templates.validation import ValidatedTemplate

MAX_CSL_BYTES = 256 * 1024
_MAX_ELEMENTS = 4096
_MAX_STYLE_DEPTH = 32
_MAX_MACRO_EXPANSION = 20_000
_CSL = "{http://purl.org/net/xbiblio/csl}"
_XML_LANGUAGE = "{http://www.w3.org/XML/1998/namespace}lang"
_XML_DECLARATION = re.compile(r"^<\?xml\s[^?]*\?>")


def _invalid_style() -> TemplateValidationError:
    return TemplateValidationError(
        TemplateValidationErrorCode.INVALID_PACKAGE,
        "Upload a valid independent CSL style with a citation and bibliography layout.",
    )


def validate_csl_style(content: bytes) -> ValidatedTemplate:
    """Reject external dependencies, unsafe XML, and unbounded style expansion."""
    if len(content) > MAX_CSL_BYTES:
        raise TemplateValidationError(
            TemplateValidationErrorCode.LIMIT_EXCEEDED,
            "CSL style exceeds the byte limit.",
        )
    parser = DefusedXMLParser(
        target=TreeBuilder(insert_pis=True),
        forbid_dtd=True,
        forbid_entities=True,
        forbid_external=True,
    )
    try:
        text = content.decode("utf-8-sig")
        if "<?" in _XML_DECLARATION.sub("", text, count=1):
            raise _invalid_style()
        parser.feed(content)
        root = parser.close()
    except ParseError, DefusedXmlException, UnicodeError, LookupError:
        raise _invalid_style() from None
    if (
        root.tag != f"{_CSL}style"
        or root.get("version") != "1.0"
        or root.get("class") not in {"in-text", "note"}
        or not len(root.findall(f"{_CSL}citation/{_CSL}layout/*"))
        or not len(root.findall(f"{_CSL}bibliography/{_CSL}layout/*"))
    ):
        raise _invalid_style()

    metadata = root.find(f"{_CSL}info")
    metadata_links = (
        set(metadata.findall(f"{_CSL}link")) if metadata is not None else set()
    )
    pending = [(root, 1)]
    count = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        if (
            count > _MAX_ELEMENTS
            or depth > _MAX_STYLE_DEPTH
            or not isinstance(node.tag, str)
            or not node.tag.startswith(_CSL)
            or any(key.startswith("{") and key != _XML_LANGUAGE for key in node.attrib)
            or ("href" in node.attrib and node not in metadata_links)
            or (node in metadata_links and node.get("rel") == "independent-parent")
        ):
            raise _invalid_style()
        pending.extend((child, depth + 1) for child in node)

    macros = root.findall(f"{_CSL}macro")
    definitions = {macro.get("name"): macro for macro in macros}
    if None in definitions or "" in definitions or len(definitions) != len(macros):
        raise _invalid_style()
    calls = {
        name: [node.attrib["macro"] for node in macro.iter() if "macro" in node.attrib]
        for name, macro in definitions.items()
    }
    if any(
        node.attrib["macro"] not in definitions
        for node in root.iter()
        if "macro" in node.attrib
    ):
        raise _invalid_style()
    sizes: dict[str | None, int] = {}
    try:
        for name in TopologicalSorter(calls).static_order():
            sizes[name] = sum(1 for _ in definitions[name].iter()) + sum(
                sizes[dependency] for dependency in calls[name]
            )
            if sizes[name] > _MAX_MACRO_EXPANSION:
                raise _invalid_style()
    except CycleError:
        raise _invalid_style() from None

    return ValidatedTemplate(
        hashlib.sha256(content).hexdigest(),
        (),
        (),
        (),
        (),
        kind="csl",
    )
