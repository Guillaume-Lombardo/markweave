"""Unit tests for pre-Pandoc Markdown validation."""

import io
from pathlib import PurePosixPath
from typing import cast

import pytest
from markdown_it import MarkdownIt
from mdit_py_plugins.front_matter import front_matter_plugin
from mdit_py_plugins.front_matter import index as front_matter_index
from PIL import Image

from markweave.conversion import image_references
from markweave.conversion.archive import ApprovedDocument, ApprovedResource
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorCode,
    ConversionErrorDetail,
)
from markweave.conversion.html_policy import HtmlPolicy
from markweave.conversion.images import ImageLimits, normalize_image
from markweave.conversion.service import DocxConversionService
from markweave.conversion.validation import (
    PANDOC_READER,
    validate_document,
    validate_markdown,
)
from tests.front_matter_corpus import CONTAINER_LEAD_DOCUMENTS

IMAGE_LIMITS = ImageLimits(100_000, 256, 256, 65_536, 1_000, 64)


def _normalized_png() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (2, 2), "blue").save(output, format="PNG")
    return normalize_image(PurePosixPath("image.png"), output.getvalue(), IMAGE_LIMITS)


PNG = _normalized_png()


@pytest.mark.unit
def test_reader_expression_is_the_approved_fixed_dialect() -> None:
    assert PANDOC_READER == (
        "commonmark_x+pipe_tables+footnotes+attributes+yaml_metadata_block-raw_html"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw_html",
    [
        "<div>content</div>",
        'text <span\n class="x">content</span>',
        "<!-- comment -->",
        "<?processing instruction?>",
        "<!DOCTYPE html>",
        "<![CDATA[content]]>",
        "---\ntitle: |\n  <span>bad</span>\n---\n# Safe",
        "---\ntitle: '<!ENTITY bad>'\n---\n# Safe",
        '---\ntitle: "\\u003cspan\\u003ebad\\u003c/span\\u003e"\n---\n# Safe',
        "Safe.[^1]\n\n[^1]: note\n\n    <span>bad</span>",
    ],
    ids=[
        "block-element",
        "multiline-inline-element",
        "comment",
        "processing-instruction",
        "doctype",
        "cdata",
        "extension-context-metadata-block-scalar",
        "extension-context-metadata-declaration",
        "extension-context-metadata-unicode-escape",
        "extension-context-footnote-continuation",
    ],
)
def test_raw_html_is_rejected_before_converter_call(mocker, raw_html: str) -> None:
    converter = mocker.Mock()
    service = DocxConversionService(converter, html_policy="reject")
    with pytest.raises(ConversionError) as captured:
        service.convert(raw_html, b"reference")
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert "Markdown input contains raw HTML." in str(captured.value)
    assert captured.value.detail is ConversionErrorDetail.RAW_HTML
    converter.convert.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("markdown", "policy", "message"),
    [
        (
            "# Draft\n\n<iframe></iframe>\n",
            "sanitize",
            "Markdown input contains raw HTML. [html_active_markup at 3:1]",
        ),
        (
            "# Draft\n\nText <span>x</span>\n",
            "reject",
            "Markdown input contains raw HTML. [html_rejected at 3:6]",
        ),
        (
            "# Draft\n\n<div>x</div>\n",
            "reject",
            "Markdown input contains raw HTML. [html_rejected at 3:1]",
        ),
    ],
    ids=["active-markup", "rejected-inline", "rejected-block"],
)
def test_raw_html_detail_survives_location_translation(
    markdown: str, policy: HtmlPolicy, message: str
) -> None:
    with pytest.raises(ConversionError) as captured:
        validate_markdown(markdown, html_policy=policy)
    assert str(captured.value) == message
    assert captured.value.detail is ConversionErrorDetail.RAW_HTML


@pytest.mark.unit
@pytest.mark.parametrize(
    "markdown",
    ["", "a <stack>", "[link](javascript:alert(1))"],
    ids=["empty", "strict-literal", "unsafe-link"],
)
def test_other_validation_failures_carry_no_detail(markdown: str) -> None:
    with pytest.raises(ConversionError) as captured:
        validate_markdown(markdown, strict=True)
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert captured.value.detail is None


@pytest.mark.unit
def test_service_propagates_worker_deadline_to_docx_engine(mocker) -> None:
    converter = mocker.Mock()
    converter.convert.return_value = b"docx"

    assert (
        DocxConversionService(converter).convert(
            "# Safe", b"reference", deadline_monotonic=123.5
        )
        == b"docx"
    )
    converter.convert.assert_called_once_with(
        mocker.ANY,
        b"reference",
        deadline_monotonic=123.5,
        cancellation_requested=None,
        warnings=None,
    )


@pytest.mark.unit
def test_service_uses_simple_and_cancellable_document_engine_paths(mocker) -> None:
    converter = mocker.Mock()
    converter.convert.return_value = b"docx"
    service = DocxConversionService(converter)

    assert service.convert("# Safe", b"reference") == b"docx"
    converter.convert.assert_called_once_with(mocker.ANY, b"reference")

    converter.reset_mock()
    document = ApprovedDocument("# Safe", PurePosixPath("readme.md"), ())
    cancellation = mocker.Mock(return_value=False)
    assert (
        service.convert_document(
            document, b"reference", cancellation_requested=cancellation
        )
        == b"docx"
    )
    converter.convert.assert_called_once_with(
        mocker.ANY,
        b"reference",
        deadline_monotonic=None,
        cancellation_requested=cancellation,
        warnings=None,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "remote",
    [
        "![image](ftp://example.test/image.png)",
        "![image](//example.test/image.png)",
        "![image](data:image/png;base64,AAAA)",
        "![image](file:///etc/passwd)",
        "[link](file:///etc/passwd)",
        "[link](data:text/plain,content)",
        "[link](javascript:alert(1))",
        "[link](https:example.test/path)",
        "[link](file%3A///etc/passwd)",
        "[link](https%3A//example.test/path)",
        "[link](https%253A//example.test/path)",
        "[link](https://user@example.test/path)",
        "[link](https://user:secret@example.test/path)",
        "[link](https://example.test/%0Aheader)",
        "[link](https://example.test:invalid/path)",
        "---\nsource: '[local](file:///etc/passwd)'\n---\n# Safe",
        "---\nsource: '![data](data:text/plain,secret)'\n---\n# Safe",
        '---\nsource: "[local](file\\u003a///etc/passwd)"\n---\n# Safe',
        "Safe.[^1]\n\n[^1]: note\n\n    [hidden](file:///etc/passwd)",
    ],
    ids=[
        "ftp-image",
        "scheme-relative-image",
        "data-image",
        "file-image",
        "file-link",
        "data-link",
        "javascript-link",
        "https-without-authority",
        "encoded-file-scheme",
        "encoded-https-scheme",
        "double-encoded-https-scheme",
        "userinfo",
        "userinfo-with-secret",
        "encoded-header-injection",
        "invalid-port",
        "extension-context-metadata-link",
        "extension-context-metadata-data-image",
        "extension-context-metadata-unicode-escape",
        "extension-context-footnote-continuation",
    ],
)
def test_remote_resources_are_rejected_before_converter_call(
    mocker, remote: str
) -> None:
    converter = mocker.Mock()
    service = DocxConversionService(converter)
    with pytest.raises(ConversionError) as captured:
        service.convert(remote, b"reference")
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert "Markdown input contains a remote resource" in captured.value.reason
    converter.convert.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "link",
    [
        "[secure](https://example.test/path?query=value#section)",
        "[encoded path](https://example.test/a%20path)",
        "[plain](http://example.test/path)",
        "<https://example.test/autolink>",
        "[Unicode host](https://例え.テスト/path)",
        "[relative](guide/page.html)",
        "[fragment](#section)",
    ],
)
def test_safe_http_links_and_local_links_are_accepted(mocker, link: str) -> None:
    converter = mocker.Mock()
    converter.convert.return_value = b"docx"

    assert DocxConversionService(converter).convert(link, b"reference") == b"docx"
    converter.convert.assert_called_once()


@pytest.mark.unit
@pytest.mark.parametrize(
    "markdown",
    [
        """---
source: '[documentation](https://example.test/metadata)'
---
Safe.[^1]

[^1]: [reference](http://example.test/footnote)
""",
        """Inline `<span>
https://example.test</span>`.

```html
<div>https://example.test/image.png</div>
```

    <aside>https://example.test/indented</aside>
""",
        """```html
literal
```not-a-closing-fence
<section>still literal code</section>
""",
        "Documentation example: https://example.test/resource",
    ],
    ids=[
        "safe-links-in-metadata-and-footnotes",
        "html-and-urls-as-code-examples",
        "nonclosing-fence-keeps-content-literal",
        "plain-url-text-is-not-a-resource",
    ],
)
def test_safe_or_literal_markdown_is_accepted_unchanged(markdown: str) -> None:
    assert validate_markdown(markdown).text == markdown


@pytest.mark.unit
@pytest.mark.parametrize(
    ("image", "message"),
    [
        ("![absolute](/etc/private.png)", "image path is invalid"),
        ("![escaping](../private.png)", "escapes the archive"),
        ("![relative](assets/local.png)", "missing or unapproved"),
        ("![fragment](#local-image)", "image path is invalid"),
    ],
)
def test_local_images_are_rejected_until_normalized_assets_are_available(
    mocker, image: str, message: str
) -> None:
    converter = mocker.Mock()
    service = DocxConversionService(converter)
    with pytest.raises(ConversionError) as captured:
        service.convert(image, b"reference")
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert message in str(captured.value)
    converter.convert.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "markdown",
    [
        "![local](../assets/image.png?raw=1#image)",
        "Safe.[^1]\n\n[^1]: ![local](../assets/image.png)",
        "---\ncover: '![local](../assets/image.png)'\n---\n# Safe",
    ],
)
def test_archive_images_must_bind_to_approved_normalized_resources(
    mocker, markdown: str
) -> None:
    converter = mocker.Mock()
    service = DocxConversionService(converter)
    document = ApprovedDocument(
        markdown,
        PurePosixPath("docs/readme.md"),
        (ApprovedResource(PurePosixPath("assets/image.png"), PNG),),
        IMAGE_LIMITS,
    )
    service.convert_document(document, b"reference")
    approved = converter.convert.call_args.args[0]
    assert approved.entrypoint == PurePosixPath("docs/readme.md")
    assert approved.resources == document.resources


@pytest.mark.unit
@pytest.mark.parametrize(
    ("image", "message"),
    [
        ("![missing](missing.png)", "missing or unapproved"),
        ("![escape](../../outside.png)", "escapes the archive"),
        ("![absolute](/etc/passwd)", "image path is invalid"),
        ("![encoded](..%2fassets/image.png)", "image path is invalid"),
        ("![double](%252e%252e%252fassets/image.png)", "image path is invalid"),
    ],
)
def test_invalid_archive_image_references_fail_before_converter(
    mocker, image: str, message: str
) -> None:
    converter = mocker.Mock()
    document = ApprovedDocument(
        image,
        PurePosixPath("docs/readme.md"),
        (ApprovedResource(PurePosixPath("assets/image.png"), PNG),),
        IMAGE_LIMITS,
    )
    with pytest.raises(ConversionError, match=message):
        DocxConversionService(converter).convert_document(document, b"reference")
    converter.convert.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "document",
    [
        ApprovedDocument("# Safe", PurePosixPath("../escape.md"), ()),
        ApprovedDocument(
            "# Safe",
            PurePosixPath("document.md"),
            (),
            image_limits=cast("ImageLimits", "invalid"),
        ),
        ApprovedDocument(
            "![x](x.png)",
            PurePosixPath("document.md"),
            (ApprovedResource(PurePosixPath("../x.png"), PNG),),
            IMAGE_LIMITS,
        ),
        ApprovedDocument(
            "![x](x.png)",
            PurePosixPath("document.md"),
            (ApprovedResource(PurePosixPath("x.png"), b"\x89PNG\r\n\x1a\nnot-a-png"),),
            IMAGE_LIMITS,
        ),
        ApprovedDocument(
            "![x](x.png)",
            PurePosixPath("document.md"),
            (ApprovedResource(PurePosixPath("x.png"), PNG),),
        ),
        ApprovedDocument(
            "![x](DOCUMENT.MD)",
            PurePosixPath("document.md"),
            (ApprovedResource(PurePosixPath("DOCUMENT.MD"), PNG),),
            IMAGE_LIMITS,
        ),
        ApprovedDocument(
            "![x](assets/x.png)",
            PurePosixPath("document.md"),
            (
                ApprovedResource(PurePosixPath("assets"), PNG),
                ApprovedResource(PurePosixPath("assets/x.png"), PNG),
            ),
            IMAGE_LIMITS,
        ),
    ],
)
def test_forged_approved_document_manifest_is_rejected(
    document: ApprovedDocument,
) -> None:
    with pytest.raises(ConversionError, match="package is invalid"):
        validate_document(document)


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw_attribute",
    [
        "`<img src=x>`{=html}",
        "`unsafe`{=1html}",
        "`unsafe`{=123}",
        "`unsafe`{=é}",
        "`unsafe`{=λ}",
        "`unsafe`{=日本語}",
        "`unsafe`{=\uff11\uff12\uff13}",
        "`unsafe`{=e\u0301}",
        "`unsafe`{=\u0301}",
        "`unsafe`{=a\u0308\u0301}",
        "`unsafe`{=x\u20dd}",
        "`unsafe`{=x\ufe0f}",
        "`unsafe`{=क्}",
        "`unsafe`{=html}suffix",
        "`\\command{unsafe}`{=tex}",
        "```{=html}\n<div>unsafe</div>\n```",
        "```  {=html}  \n<div>unsafe</div>\n```",
        "```{=123}\nunsafe\n```",
        "~~~{=tex}\n\\command{unsafe}\n~~~",
    ],
)
def test_pandoc_raw_attributes_are_rejected_before_converter_call(
    mocker, raw_attribute: str
) -> None:
    converter = mocker.Mock()
    service = DocxConversionService(converter)
    with pytest.raises(ConversionError) as captured:
        service.convert(raw_attribute, b"reference")
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert "Markdown input contains a raw attribute." in str(captured.value)
    converter.convert.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "literal",
    [
        "`{=html}`",
        r"`literal`\{=html}",
        "`literal` {=html}",
        "`literal`{=_html}",
        "`literal`{=-html}",
        "`literal`{=html:foo}",
        "`literal`{=html.foo}",
        "`literal`{=a\u200db}",
        "```text\n{=html}\n```",
        "    `{=tex}`",
    ],
)
def test_raw_attribute_text_remains_allowed_inside_real_code(literal: str) -> None:
    assert validate_markdown(literal).text == literal


@pytest.mark.unit
@pytest.mark.parametrize(
    "literal",
    [r"\<span>escaped\</span>", "<https://example.test/resource>"],
)
def test_escaped_html_and_safe_http_autolinks_are_accepted(literal: str) -> None:
    assert validate_markdown(literal).text == literal


@pytest.mark.unit
def test_wrapped_front_matter_rule_is_the_public_plugin_rule() -> None:
    # image_references wraps this private rule of mdit-py-plugins (verified in
    # 0.5.0 to 0.7.0). Fail here, not in a parser, if a release drops it or
    # registers a different rule.
    rule = getattr(front_matter_index, "_front_matter_rule", None)
    assert rule is not None, "mdit-py-plugins no longer defines _front_matter_rule"
    parser = MarkdownIt("commonmark").use(front_matter_plugin)
    assert rule in parser.block.ruler.getRules(""), (
        "front_matter_plugin no longer registers _front_matter_rule"
    )


@pytest.mark.unit
@pytest.mark.parametrize("blank", ["", " \t "])
def test_leading_thematic_break_is_not_parsed_as_yaml(blank: str) -> None:
    source = f"---\n{blank}\nParagraph with <b>bold</b> text.\n\n---\n"
    approved = validate_markdown("\ufeff\ufeff" + source.replace("\n", "\r\n"))
    assert approved.text == source.replace(
        "<b>bold</b>", "[bold]{.markweave-html-strong}"
    )
    assert approved.warnings == ()


@pytest.mark.unit
@pytest.mark.parametrize(
    "markdown",
    [document for document, *_ in CONTAINER_LEAD_DOCUMENTS.values()],
    ids=list(CONTAINER_LEAD_DOCUMENTS),
)
def test_first_container_line_never_opens_front_matter(markdown: str) -> None:
    # A first list item or block quote also starts on line 0; its marker is
    # not a delimiter dash, and Pandoc reads the document as that container.
    tokens = image_references.MARKDOWN.parse(markdown)
    assert all(token.type != "front_matter" for token in tokens)
    approved = validate_markdown(markdown)
    assert approved.text == markdown
    assert approved.warnings == ()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("markdown", "message"),
    [
        (
            "---\na: &x 1\nb: *x\n---\n- a--b item\n",
            image_references.YAML_ALIAS_MESSAGE,
        ),
        (
            "---\ntitle: [invalid\n---\n- a--b item\n",
            image_references.INVALID_METADATA,
        ),
    ],
    ids=["alias", "malformed"],
)
def test_document_start_front_matter_keeps_its_yaml_checks(
    markdown: str, message: str
) -> None:
    with pytest.raises(ConversionError) as captured:
        validate_markdown(markdown)
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert message in str(captured.value)


@pytest.mark.unit
@pytest.mark.parametrize(
    "markdown",
    [
        "---\ntitle: [invalid\n---\n# Safe",
        "---\nvalue: " + "[" * 500 + "safe" + "]" * 500 + "\n---\n# Safe",
    ],
    ids=["malformed", "excessively-nested"],
)
def test_invalid_yaml_metadata_has_stable_validation_error(
    mocker, markdown: str
) -> None:
    converter = mocker.Mock()
    service = DocxConversionService(converter)
    with pytest.raises(ConversionError) as captured:
        service.convert(markdown, b"reference")
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert "Markdown input contains invalid YAML metadata." in str(captured.value)
    converter.convert.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("empty", ["", "  \n"])
def test_empty_markdown_has_stable_validation_error(empty: str) -> None:
    with pytest.raises(ConversionError) as captured:
        validate_markdown(empty)
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert str(captured.value) == "Markdown input must not be empty."


@pytest.mark.unit
def test_invalid_yaml_diagnostic_contains_location_and_repair_but_no_input():
    with pytest.raises(ConversionError) as error:
        validate_markdown("---\ntitle: [private-data\nauthor: someone\n---\n# Body\n")
    message = str(error.value)
    assert message.startswith("[yaml_front_matter at ")
    assert "Check indentation, quotes, and key: value syntax" in message
    assert "private-data" not in message


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "location"),
    [
        ("`[sample](file:///invalid)`\nHere [bad [label]](file:///invalid)\n", (2, 6)),
        ("First paragraph line\nHere ![alt](ftp://example.test/a.png)\n", (2, 6)),
        (
            "First paragraph line\nHere ![alt][img]\n\n[img]: ftp://example.test/a.png\n",
            (2, 6),
        ),
    ],
)
def test_inline_diagnostic_locates_the_construct_when_known(source, location):
    with pytest.raises(ConversionError) as error:
        validate_markdown(source)
    assert error.value.location == location


@pytest.mark.unit
def test_retained_image_keeps_original_line_after_multiline_html_comment():
    source = "# Intro\n\n<!-- first\nsecond -->\n\n![image](ftp://example.test/a.png)\n"
    with pytest.raises(ConversionError) as error:
        validate_markdown(source)
    assert error.value.location == (6, 1)


@pytest.mark.unit
def test_rejected_html_diagnostic_includes_the_source_position():
    source = "First paragraph line\nHere <b>HTML</b>\n"
    with pytest.raises(ConversionError, match=r"html_rejected at 2:6"):
        validate_markdown(source, html_policy="reject")


@pytest.mark.unit
def test_invalid_yaml_containing_html_keeps_its_yaml_diagnostic():
    source = "---\ntitle: [<b>sample</b>\n---\n# Intro\n"
    with pytest.raises(ConversionError, match=r"\[yaml_front_matter at ") as error:
        validate_markdown(source)
    assert "Check indentation, quotes" in str(error.value)
    assert "sample" not in str(error.value)
    assert error.value.category == "yaml_front_matter"
    assert error.value.location == (3, 1)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("<b>HTML</b> some ![image](ftp://example.test/a.png)", (1, 18)),
        (
            "Before <!-- first\nsecond --> ![image](ftp://example.test/a.png)\n",
            (2, 12),
        ),
        (
            "---\ntitle: '<b>HTML</b>'\n\n\nsource: '![bad](ftp://example.test/a)'\n---\n\nBody\n",
            (5, 9),
        ),
    ],
)
def test_html_rewriting_does_not_shift_markdown_validation_diagnostics(
    source, expected
):
    with pytest.raises(ConversionError) as error:
        validate_markdown(source)
    assert error.value.location == expected
