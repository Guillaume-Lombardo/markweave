"""Defensive policy tests for literal text and approved HTML translations."""

import json
import re
import time
from pathlib import PurePosixPath

import ijson
import pytest
import yaml
from markdown_it.common.html_re import open_tag

from markweave.conversion import html_policy
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.html_policy import sanitize_html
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


def test_html_in_a_yaml_sequence_preserves_aliases() -> None:
    source = (
        "---\nlabels: &labels\n"
        '  - "<b>Summary</b>"\n'
        '  - "<!-- editor note -->Description"\n'
        "copy: *labels\n---\n\nBody\n"
    )
    approved = validate_markdown(source, strict=True)
    metadata = yaml.safe_load(approved.text.split("---", 2)[1])

    assert metadata["labels"] == ["[Summary]{.markweave-html-strong}", "Description"]
    assert metadata["copy"] is metadata["labels"]
    assert not approved.warnings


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
        ("$a<<!---->b- onx$", "$a&lt;b- onx$"),
        ("$a<<!---->script+1$", "$a&lt;script+1$"),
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


@pytest.mark.parametrize(
    "source",
    [
        "<b>",
        "<b-1 />",
        "<b a>",
        "<b a = 'x>y' c=\"<\" d=e/>",
        "<b a=x\u00a0/y>",
        "<b a=x\u00a0y=z>",
        "<b a=x\u00a0y\u00a0=z>",
        "<b a=x\u00a0=z>",
        "<b a=>",
        "<b =a>",
        "<b a/ >",
        "<b a='x' c>",
        "<b a='x'c>",
        "<b\u00a0a>",
        "<b:c>",
        "<b a",
        "<b a=x\u00a0y\u00a0",
    ],
)
def test_open_tag_automaton_matches_the_markdown_it_grammar(source: str) -> None:
    expected = re.compile(open_tag).match(source) is not None
    assert html_policy._is_open_tag(source, 0) is expected


def test_open_tag_automaton_stays_linear_with_unicode_spaces() -> None:
    source = "<b-" + " a=x\u00a0y" * 20_000 + " zz=foo=bar> + 1"
    started = time.perf_counter()

    assert not html_policy._is_open_tag(source, 0)
    assert time.perf_counter() - started < 5


def test_open_tag_automaton_stops_without_reading_the_rest() -> None:
    # Revalidation asks once per math comparison, starting in the full text.
    text = "<b+" + "x" * 10_000_000
    started = time.perf_counter()

    assert not any(html_policy._is_open_tag(text, 0) for _ in range(20_000))
    assert time.perf_counter() - started < 2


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
        (
            '<img src="https://example.com/image.png">',
            "![](https://example.com/image.png)",
            False,
        ),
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


def test_strict_fails_only_on_html_warnings() -> None:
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
    ("node", "message"),
    [
        ({"t": "RawInline", "c": ["html", "sample"]}, "raw HTML"),
        ({"t": "RawBlock", "c": ["latex", "sample"]}, "raw HTML"),
        ({"t": "Image", "c": [[], [], ["image.png", ""]]}, "unapproved image"),
        (
            {"t": "Image", "c": [[], [], ["https://example.com/image.png", ""]]},
            "remote resource",
        ),
        ({"t": "Link", "c": [[], [], ["ftp://example.com", ""]]}, "remote resource"),
        ({"t": "Link", "c": [[], []]}, "raw HTML"),
        ({"t": "Link", "c": [[], [], [0, ""]]}, "raw HTML"),
    ],
)
def test_final_ast_is_validated_through_metadata(
    node: dict[str, object], message: str
) -> None:
    with pytest.raises(ConversionError, match=message):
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
    with pytest.raises(ConversionError, match="raw HTML"):
        validate_pandoc_ast(ijson.basic_parse(ast), ApprovedMarkdown("safe"))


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
