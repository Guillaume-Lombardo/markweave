"""Defensive policy tests for literal text and approved HTML translations."""

import json
import time
from pathlib import PurePosixPath

import ijson
import pytest
import yaml

from markweave.conversion import html_policy
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorCode,
    ConversionErrorDetail,
)
from markweave.conversion.html_policy import (
    escape_literal_html_starts,
    raw_html_error,
    sanitize_html,
)
from markweave.conversion.image_references import MARKDOWN, walk
from markweave.conversion.validation import (
    ApprovedMarkdown,
    validate_markdown,
    validate_pandoc_ast,
)

pytestmark = pytest.mark.unit


def test_readme_markup_translates_with_content_free_warnings() -> None:
    result = validate_markdown(
        '# Notes\n\n<p align="center">Welcome</p>\n\n<details><summary>More</summary>\n'
        "\n/opt/stacks/<stack>/config and Option<T> and a <b and c > d\n\n</details>"
    )
    assert result.warnings == (
        "html_unwrapped at 3:1: Presentational HTML removed; its content was kept.",
        "html_literal at 7:13: Tag-like text rendered literally.",
    )
    assert "[More]{.markweave-html-strong}" in result.text
    assert "Welcome" in result.text
    assert "/opt/stacks/&lt;stack>/config" in result.text
    assert "Option&lt;T>" in result.text
    assert "a &lt;b and c > d" in result.text
    assert "align" not in result.text


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("x <!-- draft --> y", "x  y"),
        (
            "<container>\n# Content\n</container>\n",
            "&lt;container>\n# Content\n&lt;/container>\n",
        ),
        (
            "<b>outer <i>inner</i></b>",
            "[outer [inner]{.markweave-html-emphasis}]{.markweave-html-strong}",
        ),
        ("a <b>unfinished", "a &lt;b>unfinished"),
        ("<br/> <hr>", "[]{.markweave-html-br} []{.markweave-html-hr}"),
        ("<!-- unfinished", "&lt;!&#45;&#45; unfinished"),
        ('<a name="old" id="new"></a>', "[]{#new}[]{#old}"),
        (
            '<a id="local" href="#section" title="More">Read</a>',
            '[]{#local}[Read](#section "More")',
        ),
        (
            '<img src="diagram.png" alt="A [diagram]" width="320" height="50%">',
            "![A &#91;diagram&#93;](diagram.png){width=320 height=50%}",
        ),
        ("a <b title='label'>word</b>", "a &lt;b title='label'>word&lt;/b>"),
    ],
)
def test_html_rewrites_literal_and_native_markdown(source: str, expected: str) -> None:
    assert sanitize_html(source)[0] == expected


def test_yaml_and_footnote_comments_are_removed_without_losing_code() -> None:
    source = (
        '---\ntitle: "Title <!-- remove -->"\n---\n\n'
        "Body[^note]\n\n[^note]: note <!-- remove --> and `<!-- literal -->`\n"
        "    \n    ```\n    <meta>\n    ```\n"
    )
    approved = validate_markdown(source)
    assert "remove" not in approved.text
    assert "`<!-- literal -->`" in approved.text
    assert "    <meta>" in approved.text
    assert not approved.warnings


def test_yaml_scalar_uses_offsets_after_carriage_return_normalization() -> None:
    source = '---\ntitle: "First\\r<summary>Second</summary>\\rThird"\n---\n'
    approved = validate_markdown(source)
    assert "[Second]{.markweave-html-strong}" in approved.text
    assert "First" in approved.text and "Third" in approved.text
    assert approved.warnings and approved.warnings[0].startswith("html_unwrapped")


def test_html_in_a_yaml_sequence_preserves_aliases_until_validation() -> None:
    source = (
        "---\nlabels: &labels\n"
        '  - "<b>Summary</b>"\n'
        '  - "<!-- editor note -->Description"\n'
        "copy: *labels\n---\n\nBody\n"
    )
    translated, warnings = sanitize_html(source)
    metadata = yaml.safe_load(translated.split("---", 2)[1])

    assert metadata["labels"] == ["[Summary]{.markweave-html-strong}", "Description"]
    assert metadata["copy"] is metadata["labels"]
    assert not warnings
    # Pandoc reads every alias as its own document, so validation refuses them.
    with pytest.raises(ConversionError) as raised:
        validate_markdown(source, strict=True)
    assert raised.value.category == "yaml_front_matter"
    assert raised.value.location == (2, 9)


@pytest.mark.parametrize(
    "metadata", ["# Blank metadata", "label: 'Keep this quoting' # Keep this comment"]
)
def test_html_in_code_does_not_reserialize_unchanged_yaml(metadata: str) -> None:
    source = f"---\n{metadata}\n---\n\nShow `<b>` literally."

    assert validate_markdown(source, strict=True).text == source


@pytest.mark.parametrize("comment", ["<!-- note -->", "<!-- one --><!-- two -->"])
def test_comment_removal_keeps_adjacent_comparison_literal(comment: str) -> None:
    source = f"Limit <{comment}threshold."
    approved = validate_markdown(source)
    assert approved.text == "Limit &lt;threshold."
    assert approved.warnings == (
        "html_literal at 1:7: Tag-like text rendered literally.",
    )
    with pytest.raises(ConversionError, match=r"html_literal at 1:7"):
        validate_markdown(source, strict=True)
    assert validate_markdown(approved.text, html_policy="reject").text == approved.text


def test_comment_removal_keeps_an_already_escaped_angle() -> None:
    approved = validate_markdown(r"Limit \<<!-- note -->threshold.", strict=True)
    assert approved.text == r"Limit \<threshold."


@pytest.mark.parametrize(
    ("label", "visible", "warns"),
    [
        ("<!-- note -->123@example.test", "&lt;123@example.test", True),
        ("<!-- note -->123<!-- contact -->@example.test", "&lt;123@example.test", True),
        ("123<!-- contact -->@example.test", "&lt;123@example.test", True),
        ("<!-- note -->123", "<123", False),
    ],
)
def test_comment_removal_preserves_angles_and_existing_autolinks(
    label: str, visible: str, warns: bool
) -> None:
    source = f"Label <{label}>. See <https://example.test/>."
    approved = validate_markdown(source)
    assert approved.text == f"Label {visible}>. See <https://example.test/>."
    if warns:
        assert approved.warnings == (
            "html_literal at 1:7: Tag-like text rendered literally.",
        )
        with pytest.raises(ConversionError, match=r"html_literal at 1:7"):
            validate_markdown(source, strict=True)
    else:
        assert not approved.warnings
        assert validate_markdown(source, strict=True) == approved


@pytest.mark.parametrize("operand", ["y", "label"])
def test_native_math_comparisons_pass_both_html_policy_modes(operand: str) -> None:
    source = f"Compare $x<{operand}$."
    assert validate_markdown(source, strict=True).text == source
    assert validate_markdown(source, html_policy="reject").text == source


def test_native_math_does_not_hide_active_markup() -> None:
    with pytest.raises(ConversionError, match=r"html_active_markup at 1:2"):
        validate_markdown("$<script>sample</script>$")


@pytest.mark.parametrize("fragment", ["!-- draft", "?draft", "![CDATA[draft", "!draft"])
def test_joined_declarations_in_math_are_classified_by_prefix(
    fragment: str, mocker
) -> None:
    parse = mocker.spy(html_policy, "_parse_tag")
    source = f"$x<<!-- editorial -->{fragment}$"

    approved = validate_markdown(source)

    parse.assert_not_called()
    assert approved.text == f"$x&lt;{fragment}$"
    assert approved.warnings[0].startswith("html_literal at 1:3")
    with pytest.raises(ConversionError, match="html_literal"):
        validate_markdown(source, strict=True)
    assert validate_markdown(approved.text, html_policy="reject").text == approved.text


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("$a<<!---->!--x b$", "$a&lt;!--x b$"),
        ("$x<<!---->b c$ d>", "$x&lt;b c$ d>"),
        ("$x<<!---->/b c$ d>", "$x&lt;/b c$ d>"),
        ("$x<<!-- editorial -->note words$ tail>", "$x&lt;note words$ tail>"),
        ('$x<<!---->note-tag title="1<2">$', '$x&lt;note-tag title="1<2">$'),
        ("$a<<!---->x1- [[$$>", "$a&lt;x1- [[$$>"),
        ("$a<<!---->b- c c>$", "$a&lt;b- c c>$"),
        ("$x<<!---->b- c <<!---->v d$ e>", "$x&lt;b- c &lt;v d$ e>"),
        ("$$a<<!---->b $ c$$", "$$a&lt;b $ c$$"),
        ("$x<<!---->b- a=x\u00a0/y>$", "$x&lt;b- a=x\u00a0/y>$"),
    ],
)
def test_joined_tags_in_math_are_literal_before_revalidation(
    source: str, expected: str
) -> None:
    approved = validate_markdown(source)

    assert approved.text == expected
    assert any(w.startswith("html_literal at 1:") for w in approved.warnings)
    with pytest.raises(ConversionError, match="html_literal"):
        validate_markdown(source, strict=True)
    assert validate_markdown(approved.text, html_policy="reject").text == expected


def test_joined_math_comparison_ignores_a_later_closing_angle() -> None:
    source = "$a<<!-- note -->b$ and $c>d$"

    approved = validate_markdown(source, strict=True)

    assert approved.text == "$a<b$ and $c>d$"
    assert validate_markdown(approved.text, html_policy="reject").text == approved.text


def test_joined_math_comparisons_parse_disjoint_windows(mocker) -> None:
    parse = mocker.spy(html_policy, "_parse_tag")
    operands = [f"v{index}<<!-- units -->a-b" for index in range(12)]
    source = "$" + " + ".join(operands) + "$"

    approved = validate_markdown(source, strict=True)

    assert approved.text == source.replace("<!-- units -->", "")
    windows = [call.args[0] for call in parse.call_args_list if call.args[2] == ""]
    assert windows == [
        "<a-b$",
        *[f"<a-b + v{index}" for index in range(11, 1, -1)],
        "<a-b + v1",
    ]


_MATH_ANGLE_PAYLOADS = {
    "comment": "a<<!---->!--x ",
    "processing-instruction": "a<<!---->?x ",
    "cdata": "a<<!---->![CDATA[x ",
}


def _math_angle_seconds(unit: str, count: int) -> float:
    source = "$" + unit * count + "b$"
    started = time.perf_counter()
    validate_markdown(source)
    return time.perf_counter() - started


@pytest.mark.slow
@pytest.mark.parametrize(
    "unit", _MATH_ANGLE_PAYLOADS.values(), ids=_MATH_ANGLE_PAYLOADS
)
def test_joined_math_angles_scale_linearly(unit: str) -> None:
    # Eight times the input costs about eight times the work when linear and
    # about sixty-four times when each angle rescans the document.
    small = min(_math_angle_seconds(unit, 2_000) for _ in range(2))
    large = _math_angle_seconds(unit, 16_000)

    assert large < small * 24 + 0.5


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("$<!-- note --> x<y$", "$x<y$"),
        ("$x<y <!-- note -->$", "$x<y$"),
        ("> Compare $<!-- note -->\n> x<y$.", "> Compare $x<y$."),
        ("> Compare $x<y\n> <!-- note -->$.", "> Compare $x<y$."),
        ("$$\nx\n<!-- note\nmore -->\n+y\n$$", "$$\nx\n+y\n$$"),
        ("$x<!-- first --> <!-- next -->+y$", "$x +y$"),
    ],
)
def test_math_comments_preserve_source_for_strict_and_reject(
    source: str, expected: str
) -> None:
    approved = validate_markdown(source, strict=True)

    assert approved.text == expected
    assert not approved.warnings
    assert validate_markdown(approved.text, html_policy="reject").text == expected


def test_duplicate_attributes_in_math_remain_literal_markup() -> None:
    source = '$a<span title="one" title="two">b$'
    approved = validate_markdown(source)
    assert "&lt;span" in approved.text
    assert approved.warnings[0].startswith("html_literal")


def test_html_cells_share_one_source_projection_per_table_row(mocker) -> None:
    project = mocker.spy(html_policy, "_table_row_projection")
    count = 64
    header = "| " + " | ".join(f"Item {i}" for i in range(count)) + " |"
    separator = "|" + "---|" * count
    row = (
        "| "
        + " | ".join(rf"<strong>Size {i} \| Status</strong>" for i in range(count))
        + " |"
    )

    approved = validate_markdown("\n".join((header, separator, row)))

    assert approved.text.count("{.markweave-html-strong}") == count
    assert approved.text.count(r"\|") == count
    assert not approved.warnings
    project.assert_called_once_with(row)


@pytest.mark.parametrize(
    "source",
    [
        "`<span onload=example>x</span>`",
        "> ```\n> <iframe>\n> ```\n",
        "    <script>\n",
        "| A | B |\n| --- | --- |\n| `one \\| <svg> two` | `<frame>` |\n",
        "<https://example.com/>",
        '[Example](<https://example.com/> "<title>")',
        '[Ref]: <https://example.com/> "<title>"\n\n[Ref]',
        "\\<literal>",
    ],
)
def test_code_escaped_text_and_markdown_link_syntax_are_preserved(source: str) -> None:
    approved = validate_markdown(source)
    assert approved.text == source
    assert not approved.warnings


@pytest.mark.parametrize(
    "source",
    [
        "<script>sample</script>",
        "<form><input></form>",
        "<SVG></SVG>",
        "<!DOCTYPE html>",
        "<?document?>",
        "<![CDATA[text]]>",
        "<span ONFOCUS='sample'>word</span>",
        '<span / title="a > b" onfocus="sample">word</span>',
        '<span /onfocus="sample">word</span>',
        '<span title="example"onfocus="sample">word</span>',
        "<span srcdoc='sample'>word</span>",
        "<a formaction='/example'>word</a>",
        '<a href="&#102;ile:/example">local</a>',
        '<img src="d%61ta:example" alt="sample">',
        '<span class="vbscript:example">sample</span>',
        '<div title="javascript:example">sample</div>',
        '<stack event="sample" oninput="sample">sample</stack>',
    ],
)
def test_active_markup_is_rejected_with_safe_location(source: str) -> None:
    with pytest.raises(ConversionError, match=r"html_active_\w+ at 1:1") as caught:
        validate_markdown(source)
    assert caught.value.code is ConversionErrorCode.VALIDATION
    assert "sample" not in str(caught.value)


@pytest.mark.parametrize(
    ("html", "markdown", "valid"),
    [
        ('<a href="https://example.com">link</a>', "[link](https://example.com)", True),
        ('<a href="#section">link</a>', "[link](#section)", True),
        ('<a href="ftp://example.com">link</a>', "[link](ftp://example.com)", False),
        ('<img src="image.png" alt="test">', "![test](image.png)", False),
    ],
)
def test_html_destinations_have_the_same_policy_as_markdown(
    html: str, markdown: str, valid: bool
) -> None:
    if valid:
        assert validate_markdown(html).text == markdown
        assert validate_markdown(markdown).text == markdown
    else:
        with pytest.raises(ConversionError) as native:
            validate_markdown(markdown)
        with pytest.raises(ConversionError) as translated:
            validate_markdown(html)
        assert str(translated.value) == str(native.value)


def test_strict_fails_on_html_warnings() -> None:
    with pytest.raises(ConversionError, match=r"html_literal at 1:3"):
        validate_markdown("a <stack>", strict=True)
    assert validate_markdown("<strong>safe</strong>", strict=True).warnings == ()
    with pytest.raises(ConversionError, match="raw HTML"):
        validate_markdown("<strong>safe</strong>", html_policy="reject")


def test_html_tokenization_preserves_native_pandoc_bracket_pairs() -> None:
    source = "<strong>Read [the guide]{data.label=sample}</strong>"
    translated, warnings = sanitize_html(source)
    assert translated == "[Read [the guide]{data.label=sample}]{.markweave-html-strong}"
    assert not warnings


def test_lexical_code_closing_inside_an_image_title_is_literal() -> None:
    translated, warnings = sanitize_html(
        '<code>example <img src="visible.png" title="Example </code> end">'
    )
    assert translated.startswith("&lt;code>example ![](visible.png ")
    assert len(warnings) == 1


@pytest.mark.parametrize(
    ("node", "message", "detail"),
    [
        (
            {"t": "RawInline", "c": ["html", "sample"]},
            "raw HTML",
            ConversionErrorDetail.RAW_HTML,
        ),
        (
            {"t": "RawBlock", "c": ["latex", "sample"]},
            "raw HTML",
            ConversionErrorDetail.RAW_HTML,
        ),
        (
            {"t": "Image", "c": [[], [], ["image.png", ""]]},
            "missing or unapproved",
            None,
        ),
        (
            {"t": "Image", "c": [[], [], ["https://example.com/image.png", ""]]},
            "remote resource",
            None,
        ),
        (
            {"t": "Link", "c": [[], [], ["ftp://example.com", ""]]},
            "remote resource",
            None,
        ),
        (
            {"t": "Link", "c": [[], []]},
            "invalid document structure",
            ConversionErrorDetail.INVALID_PANDOC_AST,
        ),
        (
            {"t": "Link", "c": [[], [], [0, ""]]},
            "invalid document structure",
            ConversionErrorDetail.INVALID_PANDOC_AST,
        ),
    ],
)
def test_final_ast_is_validated_through_metadata(
    node: dict[str, object], message: str, detail: ConversionErrorDetail | None
) -> None:
    with pytest.raises(ConversionError, match=message) as captured:
        validate_pandoc_ast(
            ijson.basic_parse(
                json.dumps(
                    {
                        "pandoc-api-version": [1, 23, 1],
                        "meta": {"title": node},
                        "blocks": [],
                    }
                ).encode()
            ),
            ApprovedMarkdown("safe", PurePosixPath("source.md")),
        )
    assert captured.value.detail is detail
    assert captured.value.code is (
        ConversionErrorCode.PANDOC_FAILURE
        if detail is ConversionErrorDetail.INVALID_PANDOC_AST
        else ConversionErrorCode.VALIDATION
    )


@pytest.mark.parametrize(
    "ast",
    [
        b"[]",
        b'{"blocks":[]}',
        b'{"blocks":[],"meta":[],"pandoc-api-version":[1]}',
        b'{"blocks":[],"blocks":[],"meta":{},"pandoc-api-version":[1]}',
        b'{"blocks":[{"t":"Str","t":"Str","c":"sample"}],"meta":{},"pandoc-api-version":[1]}',
    ],
)
def test_final_ast_requires_pandoc_document_shape(ast: bytes) -> None:
    with pytest.raises(ConversionError, match="invalid document structure") as captured:
        validate_pandoc_ast(ijson.basic_parse(ast), ApprovedMarkdown("safe"))
    assert captured.value.code is ConversionErrorCode.PANDOC_FAILURE
    assert captured.value.detail is ConversionErrorDetail.INVALID_PANDOC_AST
    assert str(captured.value) == "Pandoc produced an invalid document structure."


def test_raw_html_error_keeps_its_detail_with_any_diagnostic() -> None:
    located = raw_html_error(category="markdown_html", location=(3, None))
    assert str(located) == "[markdown_html at 3] Markdown input contains raw HTML."
    assert located.code is ConversionErrorCode.VALIDATION
    assert located.detail is ConversionErrorDetail.RAW_HTML
    marked = raw_html_error(" [html_rejected at 1:2]")
    assert str(marked) == "Markdown input contains raw HTML. [html_rejected at 1:2]"
    assert marked.detail is ConversionErrorDetail.RAW_HTML


def test_final_ast_validates_destinations_with_reordered_object_keys() -> None:
    ast = b'{"blocks":[{"c":[[],[],["https://example.com/",""]],"t":"Link"}],"meta":{},"pandoc-api-version":[1]}'
    validate_pandoc_ast(ijson.basic_parse(ast), ApprovedMarkdown("safe"))


@pytest.mark.parametrize(
    "source",
    [
        "<code>sample\n\n```text\nuntouched\n```\n\n</code>",
        "| One | Two |\n| --- | --- |\n| <code>one | two</code> |",
        "<code>sample ^[note ending\u00a0here</code>]",
        "<kbd>sample [a link</kbd>](#anchor)",
    ],
)
def test_html_code_openers_cannot_capture_another_markdown_block_or_cell(
    source: str,
) -> None:
    translated, warnings = sanitize_html(source)
    assert translated == source.replace("<", "&lt;")
    assert len(warnings) == 1


def test_brackets_cannot_cross_generated_span_boundaries() -> None:
    translated, warnings = sanitize_html("<strong>[outer <em>]inner</em></strong>")
    assert (
        translated
        == "[&#91;outer [&#93;inner]{.markweave-html-emphasis}]{.markweave-html-strong}"
    )
    assert not warnings


def test_summary_indentation_is_relative_to_the_markdown_container() -> None:
    translated, warnings = sanitize_html(
        "> <details>\n>     <summary>More</summary>\n> </details>"
    )
    assert "> []{.markweave-html-structure}" in translated
    assert ">     [More]{.markweave-html-strong}" in translated
    assert len(warnings) == 1


@pytest.mark.parametrize(("marker", "indent"), [("-", 2), ("1.", 3)])
def test_summary_preserves_the_part_of_a_tab_used_by_its_list(
    marker: str, indent: int
) -> None:
    translated, warnings = sanitize_html(
        f"{marker} <details>\n\t{' ' * indent}<summary>More</summary>\n"
        f"{' ' * indent}</details>"
    )
    assert translated.startswith(f"{marker} []{{.markweave-html-structure}}\n")
    assert f"\t{' ' * indent}[More]{{.markweave-html-strong}}" in translated
    assert len(warnings) == 1


def test_indented_markdown_code_inside_details_keeps_its_literal_html() -> None:
    translated, warnings = sanitize_html(
        "<details>\n\n    <summary>Literal</summary>\n</details>"
    )
    assert "    <summary>Literal</summary>" in translated
    assert len(warnings) == 1


def test_html_and_markdown_badge_have_the_same_safe_destination() -> None:
    html = validate_markdown('<img src="https://example.com/image.png">')
    markdown = validate_markdown("![](https://example.com/image.png)")
    assert html == markdown
    assert html.text == "[Remote image](<https://example.com/image.png>)"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # T176: comparisons whose tail only resembles an attribute.
        ("$a<c+ <!---->onx$", "$a<c+ onx$"),
        ("$a<c+ onx$", "$a<c+ onx$"),
        ("$a<<!---->b- onx$", "$a<b- onx$"),
        ("$a<<!---->c+ onx=1>$", "$a<c+ onx=1>$"),
        # Element names that are only variables in a comparison.
        ("$x<input+1$", "$x<input+1$"),
        ("$a<<!---->script+1$", "$a<script+1$"),
        # The last operand before the closing delimiter.
        ("$$a<<!---->b $$", "$$a<b $$"),
        ("$$a<<!-- note -->b\n$$", "$$a<b\n$$"),
        ("> $$a<<!---->b\n> $$", "> $$a<b\n> $$"),
        ("> > $$a<<!---->b\n> > $$", "> > $$a<b\n> > $$"),
        ("> $a<c+ <!---->onx$", "> $a<c+ onx$"),
        # A quote marker is not the end of a tag.
        ("> $$a<<!---->b- c\n> d$$", "> $$a<b- c\n> d$$"),
        # A quote mark that cannot open an attribute value.
        ("$$a<b- c' <!---->d$$", "$$a<b- c' d$$"),
        # An arrow after the equation is not a quote marker.
        ('$$a<<!---->b-1$$ => "yes"', '$$a<b-1$$ => "yes"'),
        ('> $$a<<!---->b-1$$ => "yes"', '> $$a<b-1$$ => "yes"'),
    ],
)
def test_math_comparisons_are_not_escaped_or_rejected(
    source: str, expected: str
) -> None:
    approved = validate_markdown(source, strict=True)

    assert approved.text == expected
    assert not approved.warnings
    assert validate_markdown(expected, html_policy="reject").text == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # A complete tag after a joined angle is still neutralized.
        ("$x<<!---->b- onclick=1>$", "$x&lt;b- onclick=1>$"),
        # Text after the last operand is not a closing delimiter.
        ("$$a<<!---->b $ c$$", "$$a&lt;b $ c$$"),
        ("> $$a<<!---->b\n>c $$", "> $$a&lt;b\n>c $$"),
        # An indented ``>`` is text, not a quote marker.
        ("$$a<<!---->b\n    > $$", "$$a&lt;b\n    > $$"),
        # A comparison that a removed comment joins to a tag on the next line.
        ("$$x<b-\n<!---->c> $$", "$$x&lt;b-\nc> $$"),
        ("> $$x<b-\n> <!---->c> $$", "> $$x&lt;b-\n> c> $$"),
        ("-   > $$x<b-\n    > <!---->c> $$", "-   > $$x&lt;b-\n    > c> $$"),
        # A ``>`` after the quote markers belongs to the equation.
        ("> $$a<<!---->b- c\n> \t  > d$$", "> $$a&lt;b- c\n> \t  > d$$"),
        ("> $$a<<!-- x -->b\n>     > $$", "> $$a&lt;b\n>     > $$"),
        ("$$a<<!-- x -->script\n    > $$", "$$a&lt;script\n    > $$"),
        # Any space markdown-it accepts may precede the value.
        (
            '$$a<<!---->b- title=\u00a0"x< y"> $$',
            '$$a&lt;b- title=\u00a0"x< y"> $$',
        ),
        # A comment-only line leaves a quote marker between ``=`` and a value.
        (
            '> $$a<<!---->b- x=\n> <!---->\n> "<" onclick=1>c$$',
            '> $$a&lt;b- x=\n> "<" onclick=1>c$$',
        ),
        (
            "> $$a<<!---->b- x=\n> <!---->\n> '<' onerror=1>c$$",
            "> $$a&lt;b- x=\n> '<' onerror=1>c$$",
        ),
        (
            '> $$a<<!---->b- x=\n> <!---->\n> "<" href=javascript:x>c$$',
            '> $$a&lt;b- x=\n> "<" href=javascript:x>c$$',
        ),
        # An edit after the closing delimiter completes the tag.
        (
            "$$a<x- onclick=sample$$ <!---->>",
            "$$a&lt;x- onclick=sample$$ >",
        ),
        (
            "$$a<x- href=javascript:sample$$ <!---->>",
            "$$a&lt;x- href=javascript:sample$$ >",
        ),
        ("$a<x- onclick=sample$ <!\nz>", "$a&lt;x- onclick=sample$ &lt;!\nz>"),
        (
            "$$a<x- y=$$ <!---->z onclick=sample>",
            "$$a&lt;x- y=$$ z onclick=sample>",
        ),
    ],
)
def test_joined_math_angles_before_markup_are_escaped(
    source: str, expected: str
) -> None:
    approved = validate_markdown(source)

    assert approved.text == expected
    assert approved.warnings[0].startswith("html_literal at 1:")
    assert validate_markdown(expected, html_policy="reject").text == expected


@pytest.mark.parametrize(
    ("source", "category"),
    [
        ("$a<c+ <img src=x onerror=sample>$", "html_active_attribute at 1:7"),
        ("$a<b- onclick=sample>$", "html_active_attribute at 1:3"),
        ("$a<b- title=x onclick=sample>$", "html_active_attribute at 1:3"),
        ("$a<c+ <!-- note --><script>sample$", "html_active_markup at 1:20"),
        ("$a<c+ <style>sample</style>$", "html_active_markup at 1:7"),
        ("$a<b-x href=javascript:sample>$", "html_active_attribute at 1:3"),
        ("<scr<!---->ipt>sample</script>", "html_active_markup at 1:22"),
    ],
)
def test_active_markup_in_math_and_split_by_comments_is_rejected(
    source: str, category: str
) -> None:
    with pytest.raises(ConversionError, match=category) as caught:
        validate_markdown(source)
    assert "sample" not in str(caught.value)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("<img src=x <!-- note -->onerror=y>", "&lt;img src=x onerror=y>"),
        ("<b<!---->onclick=x>y</b>", "&lt;bonclick=x>y&lt;/b>"),
        (
            '> <img src="https://example.com/a.png"\n> <!-- c -->onerror=y>',
            '> &lt;img src="https://example.com/a.png"\n> onerror=y>',
        ),
    ],
)
def test_comments_splitting_tags_leave_neutralized_text(
    source: str, expected: str
) -> None:
    translated, warnings = sanitize_html(source)

    assert translated == expected
    assert warnings[0].startswith("html_literal at 1:")
    assert sanitize_html(translated, policy="reject")[0] == translated


@pytest.mark.parametrize(
    ("source", "expected", "warnings"),
    [
        (
            '> <a href="https://example.com"\n> title="Guide">guide</a>',
            '> [guide](https://example.com "Guide")',
            (),
        ),
        (
            '> > Read <a href="https://example.com"\n> > title="Guide">the\n> > guide</a>.',
            '> > Read [the\n> > guide](https://example.com "Guide").',
            (),
        ),
        (
            '> <img src="figure.png"\n> alt="Alt text"\n> width="32">',
            "> ![Alt text](figure.png){width=32}",
            (),
        ),
        (
            '> a <a href="https://example.com"\ntitle="Lazy">lazy</a>',
            '> a [lazy](https://example.com "Lazy")',
            (),
        ),
        (
            '> <span\n> class="note">kept</span>',
            "> kept",
            (
                "html_unwrapped at 1:3: Presentational HTML removed; its content was kept.",
            ),
        ),
        (
            '> text\n> <span\n> class="note">\n> more',
            "> text\n> []{.markweave-html-structure}\n> more",
            (
                "html_unwrapped at 2:3: Presentational HTML removed; its content was kept.",
            ),
        ),
        ("> <b>multi\n> line</b>", "> [multi\n> line]{.markweave-html-strong}", ()),
    ],
)
def test_tags_continued_on_blockquote_lines_are_translated(
    source: str, expected: str, warnings: tuple[str, ...]
) -> None:
    translated, found = sanitize_html(source)

    assert translated == expected
    assert found == warnings
    assert sanitize_html(translated, policy="reject")[0] == translated


@pytest.mark.parametrize(
    ("source", "content"),
    [
        ("> <code>first\n> second</code>", "first\nsecond"),
        ("> > <kbd>a\n> > b<!-- note\n> > -->c</kbd>", "a\nbc"),
        ("> <code>lazy\nline</code>", "lazy\nline"),
    ],
)
def test_html_code_in_a_blockquote_drops_the_quote_markers(
    source: str, content: str
) -> None:
    translated, warnings = sanitize_html(source)

    assert f'text="{content.encode().hex()}"' in translated
    assert not warnings


@pytest.mark.parametrize(
    ("source", "category"),
    [
        (
            '> <img src="figure.png"\n> onerror="sample">',
            "html_active_attribute at 1:3",
        ),
        ('> <a\n> href="javascript:sample">y</a>', "html_active_attribute at 1:3"),
        ('> <a href="java\n> script:sample">y</a>', "html_active_attribute at 1:3"),
        (
            '> <a href="&#106;ava\n> script:sample">y</a>',
            "html_active_attribute at 1:3",
        ),
        ('> > <a\n> > href="vbscript:sample">y</a>', "html_active_attribute at 1:5"),
        (
            "> > > <div\n> > > onmouseover=sample>y</div>",
            "html_active_attribute at 1:7",
        ),
        ("> <script\n> >sample", "html_active_markup at 1:3"),
        ("> <iframe\n> src=sample>", "html_active_markup at 1:3"),
        (
            '> <a href="https://example.com"\n> onclick="sample">y</a>',
            "html_active_attribute at 1:3",
        ),
    ],
)
def test_unsafe_tags_continued_on_blockquote_lines_are_rejected(
    source: str, category: str
) -> None:
    with pytest.raises(ConversionError, match=category) as caught:
        validate_markdown(source)
    assert "sample" not in str(caught.value)


def test_a_nested_quote_marker_ends_the_tag_line() -> None:
    # The second '>' opens a nested quote, so the tag stays incomplete.
    translated, warnings = sanitize_html("> <b\n> >x</b>")

    assert translated == "> &lt;b\n> >x&lt;/b>"
    assert warnings == ("html_literal at 1:3: Tag-like text rendered literally.",)


def test_a_quoted_tag_without_a_mapped_end_is_escaped() -> None:
    environment = {"comments_exhausted": False}
    view = html_policy._TagView("<b>", 0, [0, 1, None])

    markup = html_policy._read_markup("<b title=x>", 0, 0, "", environment, view=view)

    assert markup.tag is None
    assert markup.end == 1


@pytest.mark.parametrize(
    "source",
    [
        # A tag that a ``>`` completes is validated across its lines.
        "> <b\ntitle=x\u00a0/y formaction=sample>",
        "> <b\n> title=x\u00a0/y formaction=sample>",
        "> <b\n> onclick=sample>",
        '> <b "x"\n> onclick=sample>',
        '> <b-\n> "a" href=javascript:sample>',
    ],
)
def test_completed_quoted_tags_with_active_attributes_are_rejected(
    source: str,
) -> None:
    with pytest.raises(ConversionError, match="html_active_attribute at 1:3") as caught:
        validate_markdown(source)
    assert "sample" not in str(caught.value)


def test_an_unfinished_quoted_tag_with_a_quoted_value_is_escaped() -> None:
    source = '> <b title="only\n> text"'

    approved = validate_markdown(source)

    assert approved.text == source.replace("<", "&lt;")
    assert approved.warnings == (
        "html_literal at 1:3: Tag-like text rendered literally.",
    )


def test_edit_shifts_do_not_map_offsets_inside_an_edit() -> None:
    shifts = html_policy._EditShifts()
    shifts.add(2, 6, 3)

    assert shifts.result_offset(1) == 1
    assert shifts.result_offset(4) is None
    assert shifts.result_offset(8) == 5


def _quoted_seconds(unit: str, count: int) -> float:
    source = unit * count
    started = time.perf_counter()
    validate_markdown(source)
    return time.perf_counter() - started


_QUOTED_PAYLOADS = {
    "open-tags": "> <span title=x\n",
    "nested-open-tags": "> > > <b c\n",
    "math-comparisons": "> $a<<!---->b+c$ and $x<c+ onx$\n",
    "unclosed-values": '> <a title="x\n',
}


@pytest.mark.slow
@pytest.mark.parametrize("unit", _QUOTED_PAYLOADS.values(), ids=_QUOTED_PAYLOADS)
def test_blockquote_tags_scale_linearly(unit: str) -> None:
    # Eight times the input costs about eight times the work when linear and
    # about sixty-four times when each tag rescans the paragraph.
    small = min(_quoted_seconds(unit, 1_000) for _ in range(2))
    large = _quoted_seconds(unit, 8_000)

    assert large < small * 24 + 0.5


def _equation_seconds(count: int) -> float:
    source = "$$a" + "<<!---->b+x " * count + "$$"
    started = time.perf_counter()
    validate_markdown(source)
    return time.perf_counter() - started


@pytest.mark.slow
def test_joined_angles_in_one_equation_scale_linearly() -> None:
    small = min(_equation_seconds(1_000) for _ in range(2))
    large = _equation_seconds(8_000)

    assert large < small * 24 + 0.5


def _comment_line_family() -> list[str]:
    heads = ["a<<!---->b-", "a<b-", "a<b<!---->-", "a<img<!---->+"]
    middles = [
        " x=\n> <!---->\n> ",
        " x=\n> <!---->\n>> ",
        " x=\n>\t<!---->\n> ",
        " x=<!---->\n> <!---->\n> ",
        " x=\n> <!--\n> -->\n> ",
        " x=\n> <!----> <!---->\n> ",
        "\n> <!---->\n> x=",
        " x =\n> <!---->\n> ",
    ]
    tails = ['"<" onclick=1>c', "'<' onerror=1>c", '"<" href=javascript:x>c']
    return [
        f"{prefix}{head}{middle}{tail}{prefix.strip(' >-')}"
        for prefix in ("> $$", "> > $$", "- > $$", "> $")
        for head in heads
        for middle in middles
        for tail in tails
    ]


@pytest.mark.parametrize("source", _comment_line_family())
def test_quoted_math_across_comment_lines_leaves_no_html(source: str) -> None:
    try:
        sanitized, _ = html_policy.sanitize_html(source)
    except ConversionError:
        return
    assert not [
        token
        for token in walk(MARKDOWN.parse(sanitized))
        if token.type in {"html_inline", "html_block"}
    ]


def _escaped_once(source: str) -> str:
    return source.replace("<", "&lt;", 1)


@pytest.mark.parametrize(
    "source",
    [
        # T205: no reader completes these tags, so their text stays inert.
        '> <b-\n> "a href=javascript:sample',
        '> <b\n> "a onclick=sample',
        "> <b\n> onclick=sample",
        "> <img\n> onerror=sample",
        '> <b title=\n> "file:sample"',
        "> <b- onclick=sample\n> y",
        "<b onclick=sample",
        "<a href=javascript:sample",
        '<b-\n"a href=javascript:sample',
        # The tag cannot continue into a later Markdown block.
        "a <b\n\nonclick=sample>",
        "a <b\n- onclick=sample>",
        "> a <b\n\n> onclick=sample>",
    ],
)
def test_unfinished_tags_with_active_attributes_are_escaped(source: str) -> None:
    approved = validate_markdown(source)

    assert approved.text == _escaped_once(source)
    assert len(approved.warnings) == 1
    assert approved.warnings[0].startswith("html_literal at 1:")
    assert validate_markdown(approved.text, html_policy="reject").text == approved.text


def test_an_unfinished_tag_before_a_complete_tag_is_escaped() -> None:
    approved = validate_markdown("<img src=x.png onerror=sample <i>y</i>")

    assert (
        approved.text
        == "&lt;img src=x.png onerror=sample [y]{.markweave-html-emphasis}"
    )
    assert approved.warnings == (
        "html_literal at 1:1: Tag-like text rendered literally.",
    )


@pytest.mark.parametrize(
    "source",
    [
        # A ``>`` completes a malformed tag, so its attributes are still read.
        '<b "x" onclick=sample>',
        "<b onclick=sample\nz>",
        "<b-\n onclick=sample\n/y>",
        "<b title=x\u00a0onclick=sample>t</b>",
        "<img src=x.png\u00a0onerror=sample>",
        "<b title=x\u00a0on\u00a0=sample>t</b>",
        '<a href="https://example.com/"\u00a0onclick=sample>x</a>',
    ],
)
def test_completed_malformed_tags_with_active_attributes_are_rejected(
    source: str,
) -> None:
    with pytest.raises(ConversionError, match="html_active_attribute at 1:1") as caught:
        validate_markdown(source)
    assert "sample" not in str(caught.value)


@pytest.mark.parametrize(
    ("name", "category"),
    [("b", "html_active_attribute"), ("script", "html_active_markup")],
)
def test_a_tag_markdown_it_completes_is_validated(
    name: str, category: str, mocker
) -> None:
    # The service grammar stops at ``<``; markdown-it still decides.
    complete = mocker.patch.object(html_policy, "is_open_tag", return_value=True)
    source = f"<{name} onclick=sample <"

    with pytest.raises(ConversionError, match=category):
        html_policy._parse_tag(source, 0, "")
    complete.assert_called_once_with(source, 0)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # A no-break space continues an unquoted value, as in HTML.
        ("<b title=x\u00a0only/y>t</b>", "&lt;b title=x\u00a0only/y>t&lt;/b>"),
        (
            '<a href="https://example.com/" title=Read\u00a0only>guide</a>',
            '[guide](https://example.com/ "Read\u00a0only")',
        ),
    ],
)
def test_unquoted_values_with_a_no_break_space_are_not_rejected(
    source: str, expected: str
) -> None:
    approved = validate_markdown(source)

    assert approved.text == expected
    assert validate_markdown(expected, html_policy="reject").text == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # A removed comment-only line joins the quoted lines around it.
        ("> $$a<b-\n> <!---->\n> c$$", "> $$a<b-\n> c$$"),
        ("> $$a<b-\n> <!---->\n> <!---->\n> c$$", "> $$a<b-\n> c$$"),
        ("> > $$a<<!---->b-\n> > <!---->\n> > c$$", "> > $$a<b-\n> > c$$"),
        # The joined angle is read on its own paragraph only.
        (
            '$$a<<!---->b-1$$\n\nAnswer =\n> \u00a0"yes"',
            '$$a<b-1$$\n\nAnswer =\n> \u00a0"yes"',
        ),
        ("> $$a<<!---->b- c$$\n> d", "> $$a<b- c$$\n> d"),
        ("- $$a<<!---->b- c$$\n  d", "- $$a<b- c$$\n  d"),
        # Comment removal keeps distinct backtick runs apart.
        ("$$a<<!---->b-`x`<!---->`y`$$", "$$a<b-`x` `y`$$"),
        ("$`x`<!---->`y`$", "$`x` `y`$"),
    ],
)
def test_projected_math_paragraphs_are_not_over_escaped(
    source: str, expected: str
) -> None:
    approved = validate_markdown(source, strict=True)

    assert approved.text == expected
    assert not approved.warnings
    assert validate_markdown(expected, html_policy="reject").text == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # A value continued after a removed comment-only line completes a tag.
        (
            "> $$a<<!---->b- x=\n> <!---->\n> y onclick=1>c$$",
            "> $$a&lt;b- x=\n> y onclick=1>c$$",
        ),
        (
            "> $$a<<!---->b- x=\n> <!---->\n> <!---->\n> y onclick=1>c$$",
            "> $$a&lt;b- x=\n> y onclick=1>c$$",
        ),
        ("> $$a<<!---->b- c\n> d onclick=1>$$", "> $$a&lt;b- c\n> d onclick=1>$$"),
    ],
)
def test_joined_math_angles_in_projected_paragraphs_are_escaped(
    source: str, expected: str
) -> None:
    approved = validate_markdown(source)

    assert approved.text == expected
    assert approved.warnings == (
        "html_literal at 1:6: Tag-like text rendered literally.",
    )
    assert validate_markdown(expected, html_policy="reject").text == expected


def test_a_tag_after_math_cannot_end_in_a_later_block() -> None:
    approved = validate_markdown("$a<x- onclick=sample$ <!\n>")

    assert approved.text == "$a<x- onclick=sample$ &lt;!\n>"
    assert approved.warnings == (
        "html_literal at 1:23: Tag-like text rendered literally.",
    )


def test_result_line_starts_follow_removed_comment_lines() -> None:
    source = html_policy._SourceMarkup([0], metadata=False)
    # Lines end at 9, 19, and 29; each resumes two characters later.
    source.math_line_starts.update({9: 12, 19: 22, 29: 32})
    shifts = html_policy._EditShifts()
    shifts.add(10, 30, 10)

    assert html_policy._result_line_starts(source, shifts) == {9: 12}
    assert shifts.surviving(15) == 10
    assert shifts.surviving(31) == 11
    assert shifts.surviving(4) == 4


def test_result_line_starts_skip_an_unrelated_removed_newline() -> None:
    source = html_policy._SourceMarkup([0], metadata=False)
    source.math_line_starts.update({9: 12, 40: 43})
    shifts = html_policy._EditShifts()
    shifts.add(11, 13, 11)
    shifts.add(39, 45, 37)

    assert html_policy._result_line_starts(source, shifts) == {}


@pytest.mark.parametrize(
    ("source", "expected", "location"),
    [
        # An edit later in the block could complete a tag after ``](<``.
        ("[a](<img- <!---->onclick=1<i>x)", "[a](&lt;img- onclick=1&lt;i>x)", "1:27"),
        ("[a](<x <!---->>)", "[a](&lt;x >)", "1:5"),
        ("[a](<b <i>x</i>", "[a](&lt;b [x]{.markweave-html-emphasis}", "1:5"),
        # A line that starts an HTML block for the final validation.
        ("a `b\n<div>c` d", "a `b\n&lt;div>c` d", "2:1"),
        ("a `b\n<!--c` d", "a `b\n&lt;!--c` d", "2:1"),
        ("$$x\n<p\n$$", "$$x\n&lt;p\n$$", "2:1"),
    ],
)
def test_markup_kept_from_the_final_validation_is_escaped(
    source: str, expected: str, location: str
) -> None:
    approved = validate_markdown(source)

    assert approved.text == expected
    assert approved.warnings[0].startswith(f"html_literal at {location}:")
    assert validate_markdown(expected, html_policy="reject").text == expected


def test_a_broken_destination_without_a_later_edit_is_kept() -> None:
    approved = validate_markdown("[a](<b", strict=True)

    assert approved.text == "[a](<b"


_ACTIVE_NAMES = (
    "script",
    "style",
    "iframe",
    "frame",
    "frameset",
    "object",
    "embed",
    "applet",
    "base",
    "link",
    "meta",
    "form",
    "input",
    "button",
    "select",
    "option",
    "optgroup",
    "textarea",
    "label",
    "fieldset",
    "legend",
    "datalist",
    "output",
    "template",
    "noscript",
    "svg",
    "math",
)
_ACTIVE_DECLARATIONS = (
    ("<?", "?>"),
    ("<?php", " ?>"),
    ("<![CDATA[", "x]]>"),
    ("<! [cDaTa[", "x]]>"),
    ("<!DOCTYPE", ">"),
    ("<!doctype html", ">"),
    ("<!\tDoCtYpE", " html>"),
)


@pytest.mark.parametrize(
    ("fragment", "end"),
    [
        *(
            (f"<{prefix}{name.title()}", ">")
            for name in _ACTIVE_NAMES
            for prefix in ("", "/")
        ),
        *_ACTIVE_DECLARATIONS,
        ('<script src="example"', ">"),
    ],
)
def test_unfinished_active_html_is_literal_but_complete_forms_are_rejected(
    fragment: str, end: str
) -> None:
    approved = validate_markdown(fragment)
    assert approved.text == "&lt;" + fragment[1:]
    assert approved.warnings == (
        "html_literal at 1:1: Tag-like text rendered literally.",
    )
    assert validate_markdown(approved.text, html_policy="reject").text == approved.text
    with pytest.raises(ConversionError, match="html_rejected at 1:1"):
        validate_markdown(fragment, html_policy="reject")
    with pytest.raises(ConversionError, match="html_literal at 1:1"):
        validate_markdown(fragment, strict=True)
    with pytest.raises(ConversionError, match="html_active_markup at 1:1"):
        validate_markdown(fragment + end)


@pytest.mark.parametrize(
    "source",
    [
        "<script/x>",
        '<script "x">',
        '<script a="1"b="2">',
        '<script title=">',
        "</script foo>",
        "<iframe/src=x>",
        "<output>",
        "<?>",
        "Text\n<?>",
        "> <?>",
        "> <script\n> >",
        "> <!DOCTYPE\n> html>",
        "> <!DOCTYPE\n> >",
        "> <?php\n> ?>",
        "> <![CDATA[\n> ]]>",
        "<![CDATA[<script>",
        "<?php <script>",
        "<script <iframe src=x>",
        "<!-- note -->\n\n</script>",
    ],
)
def test_complete_active_html_cannot_be_downgraded_to_literal(source: str) -> None:
    with pytest.raises(ConversionError, match="html_active_markup"):
        validate_markdown(source)


@pytest.mark.parametrize(
    "tag",
    [
        "<img src=chart.png onerror=sample>",
        "<div srcdoc=sample>",
        '<a href="javascript:sample">',
    ],
)
def test_unfinished_active_html_does_not_hide_later_active_attributes(tag: str) -> None:
    with pytest.raises(ConversionError, match=r"html_active_attribute|html_unsafe"):
        validate_markdown("<?draft " + tag)


@pytest.mark.parametrize("fragment", ["<script", "<?", "<!DOCTYPE", "<![CDATA["])
@pytest.mark.parametrize("prefix", ["[a](", "[a]: "])
def test_unfinished_active_html_in_broken_destinations(
    fragment: str, prefix: str
) -> None:
    source = prefix + fragment
    approved = validate_markdown(source)
    assert approved.text == prefix + "&lt;" + fragment[1:]
    assert len(approved.warnings) == 1
    assert approved.warnings[0].startswith("html_literal")
    with pytest.raises(ConversionError, match="html_rejected"):
        validate_markdown(source, html_policy="reject")
    with pytest.raises(ConversionError, match="html_literal"):
        validate_markdown(source, strict=True)


def test_destination_rewriting_cannot_complete_an_unfinished_doctype() -> None:
    approved = validate_markdown(
        "[a](<!DOCTYPE ![](img.png?v=1)", allow_local_images=True
    )

    assert approved.text == "[a](&lt;!DOCTYPE ![](<img.png>)"
    assert approved.warnings[0].startswith("html_literal at 1:5")


@pytest.mark.parametrize(
    "source",
    [
        "Text <input_max",
        "Text <math.pi",
        "<script\n\nLater >",
        "<?\n\n?>",
        "<![CDATA[\n\n]]>",
        "<!DOCTYPE\n\nlater>",
        "> <!DOCTYPE\n> html",
        "> <script\n> src=x",
        "> Intro\n<script",
        "Text\n<script",
        "Text\n<?xml",
        "Text\n<!DOCTYPE",
        "Text\n<![CDATA[",
        "Text\n<iframe",
        "Text <?>",
        "# <?>",
        "- <iframe",
        "-\t<script",
        "| Name |\n| --- |\n| <!DOCTYPE |",
        "# Heading <script",
        "Heading <!DOCTYPE\n=======",
        "[Name <script](#section)",
        "![Description <iframe](image.png)",
        "Body[^note]\n\n[^note]: <script",
        "Text ^[<iframe]",
        "\ufeffFirst\r\n<script\r\nLast",
    ],
)
def test_unfinished_active_html_preserves_markdown_structure(source: str) -> None:
    approved = validate_markdown(source, allow_local_images=True)
    assert approved.text == source.removeprefix("\ufeff").replace("\r\n", "\n").replace(
        "<", "&lt;"
    )
    assert len(approved.warnings) == 1
    assert approved.warnings[0].startswith("html_literal")
    assert (
        validate_markdown(
            approved.text, html_policy="reject", allow_local_images=True
        ).text
        == approved.text
    )


@pytest.mark.parametrize("fragment", ["<script", "<?php", "<!DOCTYPE", "<![CDATA["])
def test_unfinished_active_html_in_yaml_title_and_other_scalars(fragment: str) -> None:
    source = f"---\ntitle: '{fragment}'\nsubtitle: '{fragment}'\n---\n\nBody"
    approved = validate_markdown(source)
    escaped = "&lt;" + fragment[1:]

    assert yaml.safe_load(approved.text.split("---", 2)[1]) == {
        "title": escaped,
        "subtitle": escaped,
    }
    assert len(approved.warnings) == 1
    assert approved.warnings[0].startswith("html_literal")
    assert validate_markdown(approved.text, html_policy="reject").text == approved.text


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("<scr<!---->ipt", "&lt;script"),
        ("<<!---->script", "&lt;script"),
        ("<<!---->?", "&lt;?"),
        ("<<!---->![CDATA[", "&lt;![CDATA["),
    ],
)
def test_comment_joins_leave_unfinished_active_html_literal(
    source: str, expected: str
) -> None:
    approved = validate_markdown(source)
    assert approved.text == expected
    assert approved.warnings == (
        "html_literal at 1:1: Tag-like text rendered literally.",
    )


@pytest.mark.parametrize(
    "source", ["$a<script$", "$a<input+1$", "`<script`", "&lt;script", "&#60;script"]
)
def test_inert_active_html_like_text_needs_no_warning(source: str) -> None:
    assert validate_markdown(source, strict=True).text == source


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # markdown-it-py before 4.4 strips these leading lines from the paragraph.
        ("\u00a0\n<i>x</i>", "\u00a0\n[x]{.markweave-html-emphasis}"),
        ("\u00a0\n\u00a0\n<i>x</i>", "\u00a0\n\u00a0\n[x]{.markweave-html-emphasis}"),
    ],
)
def test_html_after_a_leading_unicode_space_line_is_translated(
    source: str, expected: str
) -> None:
    assert validate_markdown(source, strict=True).text == expected


def test_active_html_after_a_leading_unicode_space_line_is_rejected() -> None:
    with pytest.raises(ConversionError, match="html_active_attribute at 3:1"):
        validate_markdown("\u00a0\n\u00a0\n<b onclick=sample>")


_T205_PAYLOADS = {
    "unfinished-tags": "a <b onclick=x title=y\n",
    "unfinished-quoted-tags": "> <b\n> onclick=x\n",
    "unfinished-quoted-values": '<b title="x <i title="y\n',
    "broken-destinations": "[a](<img- <!---->x\n",
    "html-block-lines": "a `b\n<div>c`\n",
    "comment-lines-in-math": "> $$a<<!---->b- x=\n> <!---->\n> y$$\n>\n",
    "active-tag": "<script ",
    "active-tag-lines": "<script\n",
    "active-tag-quote": '<script a="',
    "active-pi": "<? ",
    "active-cdata": "<![CDATA[ ",
    "active-doctype": "<!DOCTYPE ",
    "active-and-comments": "<script <!-- editor --> <? <![CDATA[\n",
    "active-doctype-and-comments": "<!DOCTYPE\n\n<!-- editor -->\n\n",
}


@pytest.mark.slow
@pytest.mark.parametrize("unit", _T205_PAYLOADS.values(), ids=_T205_PAYLOADS)
def test_t205_paths_scale_linearly(unit: str) -> None:
    small = min(_quoted_seconds(unit, 1_000) for _ in range(2))
    large = _quoted_seconds(unit, 8_000)

    assert large < small * 24 + 0.5


def _paragraph_seconds(count: int) -> float:
    source = "> $$a<<!---->b- c$$ " + "x\n> " * count + "d"
    started = time.perf_counter()
    validate_markdown(source)
    return time.perf_counter() - started


@pytest.mark.slow
def test_projected_paragraph_lines_scale_linearly() -> None:
    small = min(_paragraph_seconds(2_000) for _ in range(2))
    large = _paragraph_seconds(16_000)

    assert large < small * 24 + 0.5


@pytest.mark.unit
@pytest.mark.parametrize("operand", ["$a<script b>$", "$a<script>$"])
def test_a_complete_active_operand_tag_is_rejected(operand: str) -> None:
    with pytest.raises(ConversionError, match="html_active_markup"):
        html_policy._parse_tag(operand, 2, "", operand=True)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("positions", "expected"),
    [([None, None], 7), ([3, None], 4), ([], 7)],
)
def test_a_block_ends_after_its_last_mapped_character(
    positions: list[int | None], expected: int
) -> None:
    assert html_policy._block_end(positions, 7) == expected


# markdown-it-py 4.4 trims only ASCII whitespace from a paragraph; earlier versions
# also trim every space listed here except U+001C to U+001F and U+0085. The
# projection must not depend on which of them stay in the paragraph text.
_LEADING_SPACES = [
    "\x1c",
    "\x1d",
    "\x1e",
    "\x1f",
    "\x85",
    "\u00a0",
    "\u2028",
    "\u2029",
    "\u3000",
    "\v",
    "\f",
]


@pytest.mark.unit
@pytest.mark.parametrize("lead", _LEADING_SPACES)
@pytest.mark.parametrize("underline", ["", "\n===", "\n---"])
def test_a_leading_space_line_keeps_the_projection(lead: str, underline: str) -> None:
    translated = validate_markdown(f"{lead}\nT <i>x</i>{underline}", strict=True)
    escaped = validate_markdown(f"{lead}\nT <b onclick=x{underline}")

    assert translated.text == f"{lead}\nT [x]{{.markweave-html-emphasis}}{underline}"
    assert escaped.text == f"{lead}\nT &lt;b onclick=x{underline}"
    assert escaped.warnings == (
        "html_literal at 2:3: Tag-like text rendered literally.",
    )
    with pytest.raises(ConversionError, match="html_active_attribute at 2:3"):
        validate_markdown(f"{lead}\nT <b onclick=x>{underline}")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("Title `b\n<div>c`\n===", "Title `b\n&lt;div>c`\n==="),
        ("Title $$x\n<p\n$$\n---", "Title $$x\n&lt;p\n$$\n---"),
        (
            "Title\n<!-- a\nb -->\n===",
            "Title\n[]{.markweave-html-structure}\n===",
        ),
        ("Title <i>x\ny</i>\n===", "Title [x\ny]{.markweave-html-emphasis}\n==="),
    ],
)
def test_setext_headings_are_projected_like_paragraphs(
    source: str, expected: str
) -> None:
    assert validate_markdown(source).text == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        "Title\n<b onclick=x>\n===",
        "Title <b\nonclick=x>\n---",
        "> Title\n> <a href=javascript:x>y</a>\n> ===",
    ],
)
def test_active_html_in_setext_headings_is_rejected(source: str) -> None:
    with pytest.raises(ConversionError, match="html_active_attribute"):
        validate_markdown(source)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("<pre\n\n<!-- note -->", "&lt;pre\n\n<!-- note -->"),
        ("<pre>\n\n<!-- note -->", "&lt;pre>\n\n<!-- note -->"),
        ("<pre>\nx\n</pre>", "&lt;pre>\nx\n&lt;/pre>"),
        ("<!ELEMENT\n\n<!-- note -->", "&lt;!ELEMENT\n\n<!-- note -->"),
        ("<script\n\n<!-- note -->", "&lt;script\n\n<!-- note -->"),
        ("<!DOCTYPE\n<?x", "&lt;!DOCTYPE\n&lt;?x"),
        ("`a\n<pre>b`", "`a\n&lt;pre>b`"),
        # D3 translates complete `div` and `b` tags depending on their context.
        # They open only HTML blocks that end at a blank line, so the view
        # keeps them. D3 always escapes an unfinished tag.
        (
            "<div>\n<b>x</b> <i\n\n<!-- note -->",
            "<div>\n<b>x</b> &lt;i\n\n<!-- note -->",
        ),
        ("<!-- <pre --> <!-- x\n", "<!-- <pre --> <!-- x\n"),
    ],
)
def test_marp_view_escapes_what_d3_always_renders_literally(
    source: str, expected: str
) -> None:
    assert escape_literal_html_starts(source) == expected


@pytest.mark.unit
def test_marp_view_keeps_the_rejections_of_d3() -> None:
    with pytest.raises(ConversionError, match="html_active_markup at 1:1"):
        escape_literal_html_starts("<script>x</script>")


def _view_seconds(count: int) -> float:
    source = "<pre a=b>\n<!ELEMENT x\n\n<!-- note -->\n\n" * count
    started = time.perf_counter()
    escape_literal_html_starts(source)
    return time.perf_counter() - started


@pytest.mark.slow
@pytest.mark.unit
def test_marp_view_scales_linearly() -> None:
    small = min(_view_seconds(1_000) for _ in range(2))
    large = _view_seconds(8_000)

    assert large < small * 24 + 0.5
