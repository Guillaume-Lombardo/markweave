"""Self-contained, inert HTML output through the shared Pandoc pipeline (D11).

The HTML writer receives the same validated AST as the Word writer. A fixed
internal template embeds no scripts or remote references and declares a
restrictive Content Security Policy. A final Lua filter removes author
attributes that the writer would emit as live HTML. A strict output validator
then rejects anything outside the allowlist, so a writer regression fails
closed instead of publishing active or remote content.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from html.parser import HTMLParser
from pathlib import Path

from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.link_policy import is_safe_external_link
from markweave.conversion.pandoc import PandocConfig, PandocDocxConverter

_TEMPLATE = Path(__file__).resolve().with_name("html_document.html5")
_ATTRIBUTE_FILTER = Path(__file__).resolve().with_name("html_attributes.lua")
_ATTRIBUTES_MARKER = "html-attributes-removed"
_VALIDATION_CHUNK_CHARACTERS = 1024 * 1024

CONTENT_SECURITY_POLICY = (
    "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
    "base-uri 'none'; form-action 'none'"
)
HTML_ATTRIBUTES_WARNING = (
    "[html_attributes_removed] Unsupported element attributes were removed from "
    "the HTML output."
)
HTML_TEMPLATE_WARNING = (
    "[template_not_applied] Word template styles do not apply to HTML output; "
    "the built-in HTML style and the template's document options were used."
)

_ELEMENTS = frozenset(
    {
        "a",
        "abbr",
        "aside",
        "blockquote",
        "body",
        "br",
        "caption",
        "cite",
        "code",
        "col",
        "colgroup",
        "dd",
        "del",
        "div",
        "dl",
        "dt",
        "em",
        "figcaption",
        "figure",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "head",
        "header",
        "hr",
        "html",
        "img",
        "input",
        "ins",
        "kbd",
        "label",
        "li",
        "mark",
        "meta",
        "nav",
        "ol",
        "p",
        "pre",
        "q",
        "s",
        "samp",
        "section",
        "small",
        "span",
        "strong",
        "style",
        "sub",
        "sup",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "title",
        "tr",
        "u",
        "ul",
        "var",
        "wbr",
    }
)
_GLOBAL_ATTRIBUTES = frozenset(
    {"aria-hidden", "aria-label", "class", "dir", "id", "lang", "role", "tabindex"}
)
_ELEMENT_ATTRIBUTES: Mapping[str, frozenset[str]] = {
    "a": frozenset({"href", "title"}),
    "col": frozenset({"span"}),
    "colgroup": frozenset({"span"}),
    "img": frozenset({"alt", "height", "src", "title", "width"}),
    "input": frozenset({"checked", "disabled", "type"}),
    "li": frozenset({"value"}),
    "meta": frozenset({"charset", "content", "http-equiv", "name"}),
    "ol": frozenset({"reversed", "start", "type"}),
    "td": frozenset({"colspan", "rowspan"}),
    "th": frozenset({"colspan", "rowspan", "scope"}),
}
_DATA_ATTRIBUTE = re.compile(r"data-[a-z0-9][a-z0-9-]*")
# Writer-generated declarations such as widths, alignment, and counters. No
# functions, quotes, escapes, at-rules, or URL-like values are permitted.
_SAFE_STYLE = re.compile(r"[A-Za-z0-9 .,:;%#-]*")
_DATA_IMAGE = re.compile(
    r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/]+={0,2}"
)
_UNSAFE_STYLESHEET = (
    "\\",
    "<",
    "@font-face",
    "@import",
    "cross-fade(",
    "element(",
    "expression",
    "image(",
    "image-set(",
    "javascript:",
    "src(",
    "url(",
)
_META_NAMES = frozenset({"referrer", "viewport"})


def _invalid_html() -> ConversionError:
    return ConversionError(
        ConversionErrorCode.INVALID_HTML,
        "Pandoc produced HTML outside the self-contained output policy.",
    )


class _HtmlOutputValidator(HTMLParser):
    """Reject active, remote, or unexpected markup in generated HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_head = False
        self._in_style = False
        self._policy_declared = False
        self._doctype_seen = False

    def finish(self) -> None:
        self.close()
        if not self._policy_declared or not self._doctype_seen or self._in_style:
            raise _invalid_html()

    def handle_decl(self, decl: str) -> None:
        if decl.casefold() != "doctype html" or self._doctype_seen:
            raise _invalid_html()
        self._doctype_seen = True

    def unknown_decl(self, data: str) -> None:
        raise _invalid_html()

    def handle_pi(self, data: str) -> None:
        raise _invalid_html()

    def handle_comment(self, data: str) -> None:
        # Comments are inert. Refuse legacy conditional comments outright.
        if data.lstrip().startswith("[") or self._in_style:
            raise _invalid_html()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _ELEMENTS or self._in_style:
            raise _invalid_html()
        if tag == "head":
            self._in_head = True
        elif tag == "style":
            if not self._in_head or attrs:
                raise _invalid_html()
            self._in_style = True
        elif tag == "meta":
            self._check_meta(attrs)
        elif tag == "input" and ("type", "checkbox") not in attrs:
            raise _invalid_html()
        allowed = _ELEMENT_ATTRIBUTES.get(tag, frozenset())
        names: set[str] = set()
        for name, value in attrs:
            if name in names:
                raise _invalid_html()
            names.add(name)
            self._check_attribute(tag, name, value, allowed)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag not in _ELEMENTS:
            raise _invalid_html()
        if tag == "head":
            self._in_head = False
        elif tag == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style:
            folded = data.casefold()
            if any(token in folded for token in _UNSAFE_STYLESHEET):
                raise _invalid_html()

    def _check_meta(self, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if values == {"charset": "utf-8"} or (
            set(values) == {"name", "content"} and values["name"] in _META_NAMES
        ):
            return
        if (
            values
            != {
                "http-equiv": "Content-Security-Policy",
                "content": CONTENT_SECURITY_POLICY,
            }
            or self._policy_declared
            or not self._in_head
        ):
            raise _invalid_html()
        self._policy_declared = True

    @staticmethod
    def _check_attribute(
        tag: str, name: str, value: str | None, allowed: frozenset[str]
    ) -> None:
        if name == "style":
            if value is None or not _SAFE_STYLE.fullmatch(value):
                raise _invalid_html()
            return
        if name == "href":
            if value is None or not (
                value.startswith("#") or is_safe_external_link(value)
            ):
                raise _invalid_html()
            return
        if name == "src":
            if value is None or not _DATA_IMAGE.fullmatch(value):
                raise _invalid_html()
            return
        if not (
            name in _GLOBAL_ATTRIBUTES
            or name in allowed
            or _DATA_ATTRIBUTE.fullmatch(name)
        ):
            raise _invalid_html()
        if tag == "input" and name == "type" and value != "checkbox":
            raise _invalid_html()


def validate_html_output(
    content: bytes, check_progress: Callable[[], None] | None = None
) -> None:
    """Require UTF-8 HTML inside the self-contained output allowlist."""

    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        raise _invalid_html() from None
    validator = _HtmlOutputValidator()
    for start in range(0, len(text), _VALIDATION_CHUNK_CHARACTERS):
        if check_progress is not None:
            check_progress()
        validator.feed(text[start : start + _VALIDATION_CHUNK_CHARACTERS])
    validator.finish()


class PandocHtmlConverter(PandocDocxConverter):
    """Write one self-contained HTML document with embedded local images."""

    output_format = "html5"
    final_filters = (_ATTRIBUTE_FILTER,)
    extra_arguments = (
        "--embed-resources",
        "--standalone",
        f"--template={_TEMPLATE}",
    )

    def __init__(
        self,
        config: PandocConfig,
        host_environment: Mapping[str, str],
        *,
        max_output_bytes: int,
    ) -> None:
        super().__init__(config, host_environment)
        if type(max_output_bytes) is not int or max_output_bytes <= 0:
            raise ValueError("HTML output limit must be positive")
        self._max_output_bytes = max_output_bytes

    def _workspace_warnings(self, workspace: Path) -> list[str]:
        warnings = super()._workspace_warnings(workspace)
        if (workspace / _ATTRIBUTES_MARKER).exists():
            warnings.append(HTML_ATTRIBUTES_WARNING)
        return warnings

    def _read_output(self, path: Path) -> bytes:
        with path.open("rb") as output:
            content = output.read(self._max_output_bytes + 1)
        if len(content) > self._max_output_bytes:
            raise ConversionError(
                ConversionErrorCode.HTML_LIMIT_EXCEEDED,
                "HTML output exceeds configured limits.",
            )
        return content

    def _check_output(self, content: bytes) -> None:
        if not content:
            raise _invalid_html()

    def _finalize_output(
        self, content: bytes, _check_progress: Callable[[], None]
    ) -> bytes:
        validate_html_output(content, _check_progress)
        return content
