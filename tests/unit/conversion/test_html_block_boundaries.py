"""Pin the source safety checks around Pandoc block boundaries."""

from time import thread_time

import pytest
from markdown_it import MarkdownIt
from mdit_py_plugins.footnote import footnote_plugin

from markweave.conversion.errors import ConversionError, ConversionErrorDetail
from markweave.conversion.html_policy import sanitize_html
from markweave.conversion.validation import validate_markdown
from tests.golden.html_block_boundaries import (
    BOUNDARY_CASES,
    LAZY_CONTINUATIONS,
    BoundaryCase,
)

pytestmark = pytest.mark.unit

_COMMONMARK = MarkdownIt("commonmark", {"html": True}).use(
    footnote_plugin, move_to_end=False
)


@pytest.mark.parametrize("case", BOUNDARY_CASES, ids=lambda case: case.name)
def test_block_boundary_corpus_has_no_html_after_validation(case: BoundaryCase) -> None:
    text = case.source()
    after = validate_markdown(text)
    original_tokens = _COMMONMARK.parse(text)
    assert case.markdown_it in {
        token.type
        for block in original_tokens
        for token in (block, *(block.children or ()))
    }
    assert after.text == validate_markdown(after.text).text
    assert "<b>" not in after.text
    for phrase in case.text:
        assert phrase.replace("<", "&lt;") in after.text


@pytest.mark.parametrize("case", BOUNDARY_CASES, ids=lambda case: case.name)
def test_active_markup_at_block_boundary_is_rejected(case: BoundaryCase) -> None:
    source, line, column = case.unsafe_source()
    with pytest.raises(
        ConversionError, match=rf"html_active_attribute at {line}:{column}"
    ):
        validate_markdown(source)


@pytest.mark.parametrize("case", BOUNDARY_CASES, ids=lambda case: case.name)
def test_reject_policy_at_block_boundary(case: BoundaryCase) -> None:
    with pytest.raises(ConversionError, match="html_rejected at") as raised:
        validate_markdown(case.source(), html_policy="reject")
    assert raised.value.detail is ConversionErrorDetail.RAW_HTML


@pytest.mark.parametrize(
    "source",
    [
        "Title\n---\n\n    <script>code</script>\n",
        "> Quotation\n---\n\n    <script>code</script>\n",
        "- Item\n\n      <script>code</script>\n",
        "IV) Item\n\n        <script>code</script>\n",
        "A. Ordinary text\n\n    <script>code</script>\n",
        "Iv) Ordinary text\n\n    <script>code</script>\n",
        "甲) Ordinary text\n\n    <script>code</script>\n",
        "> Quotation `\n> <sample>\n> end`\n",
        "- Item `\n  <sample>\n  end`\n",
        "Paragraph `\n<sample>\nend`\n",
    ],
)
def test_unambiguous_code_keeps_its_literal_html(source: str) -> None:
    assert validate_markdown(source, strict=True).text == source


def test_definition_list_restores_indentation_between_bodies_and_after_list() -> None:
    source = (
        "Term\n:   Wide definition\n\n"
        "      <b>Wide continuation</b>\n\n"
        ": Narrow definition\n\n"
        "    <b>Narrow continuation</b>\n\n"
        "      <b>Literal code in the narrow definition</b>\n\n"
        "# After the list\n\n"
        "    <b>Literal code after the list</b>\n"
    )
    expected = source.replace(
        "<b>Wide continuation</b>", "[Wide continuation]{.markweave-html-strong}"
    ).replace(
        "<b>Narrow continuation</b>", "[Narrow continuation]{.markweave-html-strong}"
    )

    assert validate_markdown(source, strict=True).text == expected


@pytest.mark.parametrize(("source", "expected"), LAZY_CONTINUATIONS)
def test_lazy_continuations_are_sanitized_like_paragraph_text(
    source: str, expected: str
) -> None:
    assert validate_markdown(source).text == expected


@pytest.mark.parametrize(
    "source",
    [
        # Less than four columns past the item's parent: a quote starts.
        "   1. x\n  > <b>y</b>\n",
        "   ii. x\n   > <b>y</b>\n",
        # Inside the item, the quote belongs to the item.
        "1. x\n   > <b>y</b>\n",
    ],
)
def test_quotes_that_interrupt_an_item_paragraph_still_start(source: str) -> None:
    after = validate_markdown(source).text
    assert after.endswith("> [y]{.markweave-html-strong}\n")
    assert [token.type for token in _COMMONMARK.parse(after)].count(
        "blockquote_open"
    ) == 1


@pytest.mark.parametrize("source", [case[0] for case in LAZY_CONTINUATIONS])
def test_active_markup_in_lazy_continuations_is_located(source: str) -> None:
    line = source.count("\n", 0, source.rindex("<"))
    unsafe = source[: source.rindex("<")] + "<b onclick=sample>"
    with pytest.raises(ConversionError, match=rf"html_active_attribute at {line + 1}:"):
        validate_markdown(unsafe + "\n")


@pytest.mark.slow
@pytest.mark.parametrize("case", BOUNDARY_CASES, ids=lambda case: case.name)
def test_block_boundary_rewrites_scale_linearly(case: BoundaryCase) -> None:
    unit = case.source().replace("[^", "[^note-INDEX-") + "\n\n"

    def elapsed(count: int) -> float:
        source = "".join(unit.replace("INDEX", str(index)) for index in range(count))
        start = thread_time()
        sanitize_html(source)
        return thread_time() - start

    small = min(elapsed(48) for _ in range(2))
    assert elapsed(384) < small * 20 + 0.1
