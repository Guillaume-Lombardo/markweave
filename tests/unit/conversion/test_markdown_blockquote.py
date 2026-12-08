"""Verify the blockquote work limit and CommonMark compatibility."""

from collections.abc import Callable
from itertools import chain, repeat
from pathlib import PurePosixPath
from time import perf_counter, sleep, thread_time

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
    DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS,
    DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS,
    blockquote_limits,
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


@pytest.mark.parametrize(
    ("visits", "timeout", "expected_scans"),
    [(256, 3, 32), (256, 60, 32), (512, 3, 64)],
)
def test_quote_scan_budget_accounts_for_long_lines(
    mocker: MockerFixture, visits: int, timeout: float, expected_scans: int
) -> None:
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
    source = "> Quotation\n\n" * 96 + "Ordinary prose. " * 10_000 + "\n"
    with blockquote_limits(visits, timeout), pytest.raises(ConversionError) as raised:
        guarded.parse(source)
    assert completed_visits == expected_scans
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY


@pytest.mark.parametrize(
    ("parse", "paragraph", "size"),
    [
        (
            validate_markdown,
            "> A quotation from the meeting notes.\n> It continues.\n\n",
            44_000,
        ),
        (validate_markdown, "> The formula is $x < y$.\n\n", 48_000),
        (sanitize_html, "> A <em>short citation</em> in a quotation.\n\n", 120_000),
    ],
)
def test_service_parsers_report_expired_default_time_budget(
    mocker: MockerFixture, parse: Callable[[str], object], paragraph: str, size: int
) -> None:
    mocker.patch.object(
        markdown_blockquote,
        "thread_time",
        side_effect=chain([0], repeat(DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS)),
    )
    source = paragraph * (size // len(paragraph))
    started = perf_counter()
    with pytest.raises(ConversionError) as raised:
        parse(source)
    assert perf_counter() - started < 5
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert raised.value.location == (1, None)


def test_quote_deadline_is_checked_during_a_scan(mocker: MockerFixture) -> None:
    mocker.patch.object(
        markdown_blockquote,
        "thread_time",
        side_effect=[
            0,
            DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS,
            DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS,
        ],
    )
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    with pytest.raises(ConversionError) as raised:
        guarded.parse("> A line from the discussion.\n" * 800)
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert raised.value.location == (256, None)


def test_body_time_and_consumed_scans_leave_the_shared_budget_available(
    mocker: MockerFixture,
) -> None:
    mocker.patch.object(
        markdown_blockquote,
        "thread_time",
        side_effect=[10, 12, 100, 100, 200, 202, 300, 300],
    )
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    source = "> A quotation.\n"
    with blockquote_limits(DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS, 3):
        guarded.parse(source)
        guarded.parse(source)


def test_speculative_scan_time_carries_across_parses_and_resets(
    mocker: MockerFixture,
) -> None:
    def scan_ahead(state: StateBlock, start: int, end: int, silent: bool) -> bool:
        if silent or not state.src.startswith(">", state.bMarks[start]):
            return False
        _ = state.eMarks[end - 1]
        state.push("blockquote_open", "blockquote", 1)
        state.push("blockquote_close", "blockquote", -1)
        state.line = start + 1
        return True

    mocker.patch.object(markdown_blockquote, "blockquote", scan_ahead)
    mocker.patch.object(
        markdown_blockquote, "thread_time", side_effect=[10, 12, 100, 102, 200, 202]
    )
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    source = "> A quotation.\n\nAn ordinary paragraph.\n\nAnother paragraph.\n"
    with blockquote_limits(DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS, 3):
        guarded.parse(source)
        with pytest.raises(ConversionError) as raised:
            guarded.parse(source)
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert guarded.parse(source)[0].type == "blockquote_open"


def test_nested_quote_uses_remaining_time_budget(mocker: MockerFixture) -> None:
    mocker.patch.object(
        markdown_blockquote,
        "thread_time",
        side_effect=chain([0, 2, 100], repeat(102)),
    )
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    with pytest.raises(ConversionError) as raised:
        guarded.parse("> Introduction.\n>\n> > Quoted reply.\n")
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert raised.value.location == (3, None)


def test_scan_checks_the_real_thread_clock(mocker: MockerFixture) -> None:
    def scan(state: StateBlock, start: int, end: int, silent: bool) -> bool:
        assert not silent
        # Model a slow rule before it makes enough probes to check the clock.
        stop = thread_time() + 0.02
        while thread_time() < stop:
            pass
        for line in range(start, end):
            _ = state.eMarks[line]
        pytest.fail("The scan completed after its CPU budget expired")

    mocker.patch.object(markdown_blockquote, "blockquote", scan)
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    with (
        blockquote_limits(DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS, 0.01),
        pytest.raises(ConversionError) as raised,
    ):
        guarded.parse("> Quoted line.\n" * 800)
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert raised.value.location == (256, None)


def test_time_budget_excludes_time_when_the_parsing_thread_is_idle(
    mocker: MockerFixture,
) -> None:
    rule = markdown_blockquote.blockquote

    def pause_then_scan(state: StateBlock, start: int, end: int, silent: bool) -> bool:
        if not silent:
            sleep(0.05)
        return rule(state, start, end, silent)

    mocker.patch.object(markdown_blockquote, "blockquote", pause_then_scan)
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    with blockquote_limits(DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS, 0.02):
        assert guarded.parse("> Quoted line.\n")[0].type == "blockquote_open"


def test_quote_scan_budget_charges_short_lines(mocker: MockerFixture) -> None:
    mocker.patch.object(markdown_blockquote, "_MIN_SCAN_BUDGET", 0)
    mocker.patch.object(markdown_blockquote, "_MAX_SCAN_FACTOR", 1)
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    with pytest.raises(ConversionError) as raised:
        guarded.parse("> Hi\n")
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert raised.value.location == (1, None)


def test_small_document_can_afford_repeat_visits(mocker: MockerFixture) -> None:
    def probe_line(state: StateBlock, start: int, end: int, silent: bool) -> bool:
        if silent:
            return False
        _ = state.eMarks[end - 1]
        state.line = start + 1
        return True

    mocker.patch.object(markdown_blockquote, "blockquote", probe_line)
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    quote = "> Quotation\n\n"
    # Simulate multiple scans of the same line in a small document.
    guarded.parse(quote * 300 + "A line of prose " * 120 + "\n")


@pytest.mark.parametrize("line_ending", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize(
    ("discover_images", "completed_parses"),
    [
        (False, 2),  # Destination rewriting after Marp normalization
        (False, 3),  # Validation parse
        (False, 4),  # Fenced div discovery
        (True, 1),  # HTML sanitization during archive image discovery
        (True, 2),  # Fenced div discovery during archive image discovery
        (True, 4),  # Image discovery on HTML-sanitized Markdown
    ],
)
def test_marp_quote_deadline_reports_the_original_line(
    mocker: MockerFixture,
    discover_images: bool,
    completed_parses: int,
    line_ending: str,
) -> None:
    source = (
        "---\nmarp: true\ntheme: gaia\n---\n# Slide\n\n<!-- _footer: ignored -->\n"
        "> A <em>quotation</em> from the report.\n"
    ).replace("\n", line_ending)
    mocker.patch.object(
        markdown_blockquote,
        "thread_time",
        side_effect=chain(
            repeat(0, 4 * completed_parses + 1),
            repeat(DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS),
        ),
    )
    with (
        blockquote_limits(
            DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS, DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS
        ),
        pytest.raises(ConversionError) as raised,
    ):
        if discover_images:
            presentation_images(source, PresentationDialect.AUTO)
        else:
            document = ApprovedDocument(source, PurePosixPath("slides.md"), ())
            plan_presentation(document, PresentationOptions())
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert raised.value.location == (8, None)
    assert "report" not in raised.value.reason


@pytest.mark.parametrize(
    ("opening", "line"),
    [("<!-- ", 6), ("<!--\n", 7), ("<!-- notes:\n", 7)],
)
def test_marp_notes_report_the_quoted_lines_from_the_comment(
    mocker: MockerFixture, opening: str, line: int
) -> None:
    source = f"---\nmarp: true\n---\n# Slide\n\n{opening}> A quotation.\n-->\n"
    mocker.patch.object(
        markdown_blockquote,
        "thread_time",
        side_effect=chain([0], repeat(DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS)),
    )
    document = ApprovedDocument(source, PurePosixPath("slides.md"), ())
    with pytest.raises(ConversionError) as raised:
        plan_presentation(document, PresentationOptions())
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert raised.value.location == (line, None)


def test_mixed_line_endings_keep_the_original_quote_line_after_marp_edit(
    mocker: MockerFixture,
) -> None:
    source = (
        "---\nmarp: true\n---\n# Slide\r<!-- _footer: ignored -->\n\n> A quotation.\n"
    )
    mocker.patch.object(
        markdown_blockquote,
        "thread_time",
        side_effect=chain(repeat(0, 5), repeat(DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS)),
    )
    document = ApprovedDocument(source, PurePosixPath("slides.md"), ())
    with pytest.raises(ConversionError) as raised:
        plan_presentation(document, PresentationOptions())
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert raised.value.location == (7, None)


def test_many_ordinary_quotes_keep_converting() -> None:
    guarded = MarkdownIt().use(bounded_blockquote_plugin)
    example = "> A quotation\n> with two lines.\n\n"
    started = perf_counter()
    tokens = guarded.parse(example * 4_000)
    assert sum(token.type == "blockquote_open" for token in tokens) == 4_000
    assert perf_counter() - started < 5
