"""Verify the blockquote work limit and CommonMark compatibility."""

from collections.abc import Callable
from pathlib import PurePosixPath
from time import perf_counter

import pytest
from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from pytest_mock import MockerFixture

from markweave.conversion import markdown_blockquote
from markweave.conversion.archive import ApprovedDocument
from markweave.conversion.citations import selected_catalogue_style
from markweave.conversion.errors import ConversionError, ConversionErrorDetail
from markweave.conversion.html_policy import sanitize_html
from markweave.conversion.image_references import image_destinations
from markweave.conversion.markdown_blockquote import (
    blockquote_max_line_visits,
    bounded_blockquote_plugin,
)
from markweave.conversion.markdown_resources import rewrite_destinations
from markweave.conversion.mermaid import contains_mermaid
from markweave.conversion.validation import validate_markdown
from markweave.presentations.models import PresentationDialect, PresentationOptions
from markweave.presentations.preparation import plan_presentation, presentation_images

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "source",
    [
        "",
        "> A quote\nwith a lazy continuation\n\n> Another quote.\n",
        "- Item\n\n  > Outer\n  > > Nested\n  >\n  > Outer again\n\n- Next item\n",
        ">\t```\r\n>\tcode\r\n>\t```\r\n\r\n    > Not a quote",
        "> [!NOTE]\n> Read **these** instructions.\n\n## Next\n",
    ],
)
def test_guard_keeps_upstream_tokens(source: str) -> None:
    upstream = MarkdownIt("commonmark", {"alerts": True})
    guarded = MarkdownIt("commonmark", {"alerts": True}).use(bounded_blockquote_plugin)
    assert guarded.parse(source) == upstream.parse(source)
    assert guarded.parseInline(source) == upstream.parseInline(source)


@pytest.mark.parametrize(
    "parse",
    [
        validate_markdown,
        sanitize_html,
        image_destinations,
        rewrite_destinations,
        contains_mermaid,
        lambda source: presentation_images(source, PresentationDialect.AUTO),
        lambda source: selected_catalogue_style("---\ntitle: Notes\n---\n\n" + source),
    ],
)
@pytest.mark.parametrize("source", ["> > <em>Quoted example</em>\n", "> > $x < y$\n"])
def test_service_parsers_fail_promptly_under_a_reduced_limit(
    parse: Callable[[str], object], source: str
) -> None:
    started = perf_counter()
    with (
        blockquote_max_line_visits.set(1),
        pytest.raises(
            ConversionError, match="Split the surrounding quotation"
        ) as raised,
    ):
        parse(source)
    assert perf_counter() - started < 2
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert raised.value.location is not None
    assert "Quoted example" not in str(raised.value)
    assert "$x < y$" not in str(raised.value)


@pytest.mark.parametrize(
    ("parse", "caption"),
    [(sanitize_html, "<em>Quoted text</em>"), (image_destinations, "Quoted text")],
)
def test_decoded_yaml_quote_has_no_document_line_number(
    parse: Callable[[str], object], caption: str
) -> None:
    source = f"---\ntitle: Notes\ncaption: |-\n  > > {caption}\n---\n\nBody.\n"
    with blockquote_max_line_visits.set(1), pytest.raises(ConversionError) as raised:
        parse(source)
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert raised.value.location is None
    assert caption not in str(raised.value)


def test_wide_table_inside_quote_keeps_upstream_tokens() -> None:
    columns = 96
    source = "> |" + " Header |" * columns + "\n> |" + " --- |" * columns + "\n"
    upstream = MarkdownIt().enable("table")
    guarded = MarkdownIt().use(bounded_blockquote_plugin).enable("table")
    expected = upstream.parse(source)
    assert any(token.type == "table_open" for token in expected)
    assert guarded.parse(source) == expected


def test_presentation_keeps_nested_quote_continuations() -> None:
    continuation = "This line continues the quoted paragraph. " * 24
    source = "## Example\n\n> > > > Quoted text\n" + (continuation + "\n") * 4
    document = ApprovedDocument(source, PurePosixPath("document.md"), ())
    plan = plan_presentation(document, PresentationOptions())
    assert plan.titles == ("Example",)
    assert plan.document.markdown == source


def test_sibling_quotes_share_the_work_limit(mocker: MockerFixture) -> None:
    starts: list[int] = []

    def scan_shared_line(state: StateBlock, start: int, end: int, silent: bool) -> bool:
        if silent:
            return False
        starts.append(start)
        _ = state.eMarks[end - 1]
        state.line = start + 1
        return True

    mocker.patch.object(markdown_blockquote, "blockquote", scan_shared_line)
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    with blockquote_max_line_visits.set(1), pytest.raises(ConversionError) as raised:
        guarded.parse("> First quotation\n\n> Second quotation\n")
    assert starts == [0, 2]
    assert raised.value.location == (3, None)


def test_quote_scan_budget_accounts_for_long_lines(mocker: MockerFixture) -> None:
    completed_visits = 0

    def probe_line(state: StateBlock, start: int, end: int, silent: bool) -> bool:
        nonlocal completed_visits
        if silent:
            return False
        _ = state.eMarks[end - 1]
        _ = state.eMarks[end - 1]
        completed_visits += 1
        state.line = start + 1
        return True

    mocker.patch.object(markdown_blockquote, "blockquote", probe_line)
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    source = "> Quotation\n\n" * 64 + "Ordinary prose. " * 3_000 + "\n"
    with pytest.raises(ConversionError) as raised:
        guarded.parse(source)
    assert completed_visits == 32
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY


def test_many_ordinary_quotes_keep_converting() -> None:
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    example = "> A quotation\n> with two lines.\n\n"
    started = perf_counter()
    tokens = guarded.parse(example * 4_000)
    assert sum(token.type == "blockquote_open" for token in tokens) == 4_000
    assert perf_counter() - started < 5
