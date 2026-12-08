"""Security regressions for the footnote scanner bypasses (T210 and T223).

The Pandoc differential for the same inputs runs under a 200 MiB heap cap in
``tests/integration/document_engines/test_pandoc_memory.py``.
"""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from markweave.conversion.archive import ApprovedDocument
from markweave.conversion.errors import ConversionError
from markweave.conversion.image_references import (
    FRONT_MATTER_CLOSE_MESSAGE,
    MARKDOWN,
    YAML_ALIAS_MESSAGE,
)
from markweave.conversion.markdown_footnotes import (
    FOOTNOTE_EXPANSION_CATEGORY,
    FOOTNOTE_METADATA_CATEGORY,
    footnote_expansion_limit,
    neutralize_nested_footnotes,
    scan_footnotes,
)
from markweave.conversion.source_format import (
    decode_markdown,
    normalize_markdown_source,
)
from markweave.conversion.validation import validate_document, validate_markdown
from tests.footnote_corpus import (
    BLOCKS_INSIDE_FOOTNOTE,
    BOM,
    BOM_METADATA_CYCLE,
    BOM_NESTED_CYCLE,
    INDENTED_CLOSE_CYCLE,
    LAZY_DEFINITION_CYCLES,
    LAZY_REFERENCE_PARAGRAPHS,
    LONG_LABEL_LENGTHS,
    METADATA_CYCLES,
    NESTED_REFERENCE_BYPASSES,
    QUOTED_LAZY_REFERENCE_PARAGRAPHS,
    QUOTED_REGION_CYCLES,
    aliased_metadata_notes,
    block_inside_footnote,
    bom_expansion_bomb,
    code_span_reference_bomb,
    indented_close_aliases,
    lazy_definition_document,
    lazy_reference_bomb,
    long_label_bomb,
    long_label_cycle,
    nested_metadata_aliases,
)

pytestmark = pytest.mark.unit
NESTED_WARNING = (
    "A footnote reference or definition inside a footnote was kept as text."
)


@pytest.mark.parametrize(
    "source",
    list(NESTED_REFERENCE_BYPASSES.values()),
    ids=list(NESTED_REFERENCE_BYPASSES),
)
def test_block_boundaries_cannot_hide_a_nested_reference(source: str) -> None:
    result = neutralize_nested_footnotes(source)
    # The last reference is the nested one; the scanner escapes it.
    assert [edit[0] for edit in result.edits] == [source.rfind("[^1]")]
    approved = validate_markdown(source)
    assert approved.text.endswith(
        source[source.rfind("[^1]") :].replace("[^1]", "\\[^1]", 1)
    )
    assert any(NESTED_WARNING in warning for warning in approved.warnings)


@pytest.mark.parametrize(
    ("definition", "continuation"),
    list(BLOCKS_INSIDE_FOOTNOTE.values()),
    ids=list(BLOCKS_INSIDE_FOOTNOTE),
)
def test_block_markers_inside_a_note_keep_nested_references_literal(
    definition: str, continuation: str
) -> None:
    source = block_inside_footnote(definition, continuation)
    approved = validate_markdown(source)
    assert approved.text.endswith("\\[^other]\n")
    assert len(approved.warnings) == 1
    assert approved.warnings[0].endswith(NESTED_WARNING)


@pytest.mark.parametrize(
    "form", list(LAZY_DEFINITION_CYCLES.values()), ids=list(LAZY_DEFINITION_CYCLES)
)
def test_lazy_definition_lines_cannot_hide_a_nested_reference(form: str) -> None:
    # T223 review R1: Pandoc reads the indented line as text that continues
    # the note's paragraph, so its label is a live reference to the note.
    source = lazy_definition_document(form)
    lazy = source.rfind("[^a]")
    result = neutralize_nested_footnotes(source)
    assert [edit[0] for edit in result.edits] == [lazy]
    approved = validate_markdown(source)
    assert approved.text == f"{source[:lazy]}\\{source[lazy:]}"
    assert len(approved.warnings) == 1
    assert approved.warnings[0].endswith(NESTED_WARNING)


@pytest.mark.parametrize(
    "source", list(QUOTED_REGION_CYCLES.values()), ids=list(QUOTED_REGION_CYCLES)
)
def test_indented_quote_markers_cannot_end_a_quoted_note(source: str) -> None:
    # T223 review R2: Pandoc reads "    >" as text in the note's paragraph, so
    # the following line still continues the note lazily.
    result = neutralize_nested_footnotes(source)
    assert [edit[0] for edit in result.edits] == [source.rfind("[^a]")]
    approved = validate_markdown(source)
    assert len(approved.warnings) == 1
    assert approved.warnings[0].endswith(NESTED_WARNING)


@pytest.mark.parametrize(
    "paragraph",
    list(LAZY_REFERENCE_PARAGRAPHS.values()),
    ids=list(LAZY_REFERENCE_PARAGRAPHS),
)
def test_lazy_definition_lines_count_toward_the_expansion_budget(
    paragraph: str,
) -> None:
    source = lazy_reference_bomb(paragraph)
    # Every lazy line is a top-level reference that copies the 20 KB note.
    scan = scan_footnotes(source)
    assert scan.counted_references == 3_001
    assert scan.copied_bytes >= 3_000 * 20_000
    with pytest.raises(ConversionError) as raised:
        validate_markdown(source)
    assert raised.value.category == FOOTNOTE_EXPANSION_CATEGORY
    assert "word" not in str(raised.value)


@pytest.mark.parametrize(
    "paragraph",
    list(QUOTED_LAZY_REFERENCE_PARAGRAPHS.values()),
    ids=list(QUOTED_LAZY_REFERENCE_PARAGRAPHS),
)
def test_quoted_lazy_definition_lines_keep_references_literal(paragraph: str) -> None:
    # The quoted note region stays open across the repeated quotes: the first
    # lazy reference counts, and every later one is escaped.
    source = lazy_reference_bomb(paragraph)
    scan = scan_footnotes(source)
    assert scan.counted_references == 2
    assert len(scan.edits) == 2_999
    approved = validate_markdown(source)
    assert approved.text.count("\\[^a]") == 2_999


@pytest.mark.parametrize("length", LONG_LABEL_LENGTHS)
def test_long_labels_cannot_hide_a_nested_reference(length: int) -> None:
    # T223 review R3: a label of 1,000 or more characters hid the definition.
    source = long_label_cycle(length)
    result = neutralize_nested_footnotes(source)
    assert [edit[0] for edit in result.edits] == [source.rfind("[^")]
    approved = validate_markdown(source)
    assert len(approved.warnings) == 1
    assert approved.warnings[0].endswith(NESTED_WARNING)


@pytest.mark.parametrize("length", LONG_LABEL_LENGTHS)
def test_long_labels_count_toward_the_expansion_budget(length: int) -> None:
    source = long_label_bomb(length)
    assert scan_footnotes(source).counted_references == 101
    with pytest.raises(ConversionError) as raised:
        validate_markdown(source)
    assert raised.value.category == FOOTNOTE_EXPANSION_CATEGORY
    assert "word" not in str(raised.value)


def test_adjacent_blocks_still_count_toward_the_expansion_budget() -> None:
    source = "Text[^note].\n\n[^note]: Private text.\n# Heading[^note]\n"
    with (
        footnote_expansion_limit(len(source)),
        pytest.raises(ConversionError) as raised,
    ):
        validate_markdown(source)
    assert raised.value.category == FOOTNOTE_EXPANSION_CATEGORY
    assert "Private text" not in str(raised.value)


def test_thematic_break_keeps_body_html_subject_to_validation() -> None:
    with pytest.raises(ConversionError, match=r"\[html_active_markup at 3:1\]"):
        validate_markdown("---\n\n<script>text</script>\n\n---\n")


@pytest.mark.parametrize(
    "line", ["\v", "\xa0", " \v "], ids=["vt", "nbsp", "spaced-vt"]
)
def test_non_blank_whitespace_after_the_delimiter_keeps_yaml_checks(line: str) -> None:
    # CommonMark counts only spaces and tabs as blank, and Pandoc parses these
    # blocks as YAML, so they must not become a thematic break.
    source = f"---\n{line}\ntitle: &t T\n---\n\nBody\n"
    assert MARKDOWN.parse(source)[0].type == "front_matter"
    with pytest.raises(ConversionError) as raised:
        validate_markdown(source)
    assert raised.value.category == "yaml_front_matter"


def test_code_spans_cannot_hide_references_from_the_expansion_budget() -> None:
    source = code_span_reference_bomb()
    with pytest.raises(ConversionError) as raised:
        validate_markdown(source)
    assert raised.value.category == FOOTNOTE_EXPANSION_CATEGORY
    assert "Repeated note" not in str(raised.value)
    # The same references outside the list are refused identically.
    plain = source.replace("- `\n", "", 1).replace("- `\n", "", 1)
    with pytest.raises(ConversionError) as plain_raised:
        validate_markdown(plain)
    assert plain_raised.value.category == FOOTNOTE_EXPANSION_CATEGORY


@pytest.mark.parametrize(
    "source", list(METADATA_CYCLES.values()), ids=list(METADATA_CYCLES)
)
def test_metadata_scalars_cannot_carry_a_nested_reference(source: str) -> None:
    with pytest.raises(ConversionError) as raised:
        validate_markdown(source)
    assert raised.value.category == FOOTNOTE_METADATA_CATEGORY
    assert raised.value.location == (2, source.index('"', 4) - 3)
    assert raised.value.detail is None
    assert "b[^1]" not in str(raised.value)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(decode_markdown(BOM_NESTED_CYCLE), id="decoded-double-bom"),
        pytest.param(BOM_NESTED_CYCLE.decode("utf-8"), id="raw-single-bom"),
    ],
)
def test_leading_byte_order_marks_cannot_hide_a_definition(source: str) -> None:
    approved = validate_markdown(source)
    # Pandoc reads exactly the text the scanner saw: no BOM is left.
    assert approved.text == "[^1]: b\\[^1]\n\na[^1]\n"
    assert approved.warnings == (f"[footnote_nested at 1:8] {NESTED_WARNING}",)


def test_leading_byte_order_marks_cannot_hide_an_expansion_bomb() -> None:
    with pytest.raises(ConversionError) as raised:
        validate_markdown(bom_expansion_bomb())
    assert raised.value.category == FOOTNOTE_EXPANSION_CATEGORY
    assert "Repeated note" not in str(raised.value)


def test_leading_byte_order_marks_cannot_hide_front_matter() -> None:
    with pytest.raises(ConversionError) as raised:
        validate_markdown(BOM + BOM_METADATA_CYCLE)
    assert raised.value.category == FOOTNOTE_METADATA_CATEGORY
    assert raised.value.location == (2, 11)


def test_byte_order_marks_alone_are_empty_input() -> None:
    assert normalize_markdown_source(BOM * 3 + "a\r\n") == "a\n"
    # Only leading marks are removed; one inside the text stays content.
    assert normalize_markdown_source(f"a{BOM}") == f"a{BOM}"
    with pytest.raises(ConversionError, match="must not be empty"):
        validate_markdown(BOM * 2)


@pytest.mark.parametrize(
    ("source", "location"),
    [
        pytest.param(aliased_metadata_notes(), (2, 4), id="aliased-note-copies"),
        pytest.param(nested_metadata_aliases(), (2, 5), id="nested-aliases"),
        pytest.param("---\ntitle: &t Title\n---\n\nBody\n", (2, 8), id="anchor"),
    ],
)
def test_front_matter_anchors_and_aliases_are_refused(
    source: str, location: tuple[int, int]
) -> None:
    with pytest.raises(ConversionError) as raised:
        validate_markdown(source)
    assert raised.value.category == "yaml_front_matter"
    assert raised.value.location == location
    assert str(raised.value).endswith(YAML_ALIAS_MESSAGE)
    assert "Title" not in str(raised.value)


@pytest.mark.parametrize(
    ("source", "location"),
    [
        pytest.param(
            '---\nabstract: "a[^1]\n\n  [^1]: b[^1]"\n---\n\nBody\n',
            (2, 11),
            id="multiline-double-quoted",
        ),
        pytest.param(
            '---\ntitle: <b>T</b>\nabstract: "a[^1]\n\n  [^1]: b[^1]"\n---\n\nB\n',
            (3, 11),
            id="after-sanitized-html",
        ),
        pytest.param(
            '---\nabstract: "a[^1]\n\n  [^1]: b[^1]"\n---\n\nIntro <b>x</b>\n',
            (2, 11),
            id="before-sanitized-body-html",
        ),
        pytest.param(
            '---\nabstract: "a[^1]\n\n  [^1]: b[^1]"\n---\n\n'
            "Intro <b>x</b> ![a](https://example.com/x.png)\n",
            (2, 11),
            id="before-html-and-remote-image-rewrites",
        ),
    ],
)
def test_multiline_double_quoted_metadata_cycles_get_their_category(
    source: str, location: tuple[int, int]
) -> None:
    with pytest.raises(ConversionError) as raised:
        validate_markdown(source)
    assert raised.value.category == FOOTNOTE_METADATA_CATEGORY
    assert raised.value.location == location


@pytest.mark.parametrize("body", ["Intro\n", "Intro <b>x</b>\n"])
def test_double_quoted_metadata_cycles_map_to_package_lines(body: str) -> None:
    document = ApprovedDocument(
        f'---\nabstract: "a[^1]\n\n  [^1]: b[^1]"\n---\n\n{body}',
        PurePosixPath("docs/input.md"),
        (),
        source_lines=tuple(range(10, 17)),
    )
    with pytest.raises(ConversionError) as raised:
        validate_document(document)
    assert raised.value.category == FOOTNOTE_METADATA_CATEGORY
    assert raised.value.location == (11, 11)


def test_multiline_single_quoted_metadata_cycles_are_neutralized() -> None:
    source = "---\nabstract: 'a[^1]\n\n  [^1]: b[^1]'\n---\n\nBody\n"
    approved = validate_markdown(source)
    assert "  [^1]: b\\[^1]'" in approved.text
    assert approved.warnings == (f"[footnote_nested at 4:10] {NESTED_WARNING}",)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(INDENTED_CLOSE_CYCLE, id="cycle"),
        pytest.param(INDENTED_CLOSE_CYCLE.replace("  ---", " ---"), id="one-space"),
        pytest.param(indented_close_aliases(), id="nested-aliases"),
        pytest.param("---\ntitle: T\n-----\n\nBody\n", id="long-delimiter"),
    ],
)
def test_front_matter_must_close_where_pandoc_closes_it(source: str) -> None:
    with pytest.raises(ConversionError) as raised:
        validate_markdown(source)
    assert raised.value.category == "yaml_front_matter"
    assert str(raised.value).endswith(FRONT_MATTER_CLOSE_MESSAGE)
    assert raised.value.location == (4 if "a: |" in source else 3, 1)


@pytest.mark.parametrize("closing", ["---", "...", "---  ", "...\t"])
def test_pandoc_front_matter_delimiters_are_accepted(closing: str) -> None:
    approved = validate_markdown(f"---\ntitle: T\n{closing}\n\nBody\n")
    assert approved.warnings == ()


def test_front_matter_close_maps_to_package_lines() -> None:
    document = ApprovedDocument(
        INDENTED_CLOSE_CYCLE,
        PurePosixPath("docs/input.md"),
        (),
        source_lines=tuple(range(10, 18)),
    )
    with pytest.raises(ConversionError) as raised:
        validate_document(document)
    assert raised.value.location == (13, 1)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            '---\ntitle: T\n---\rabstract: "a[^1]\\n\\n[^1]: b[^1]"\n---\n\nBody\n',
            id="front-matter-close",
        ),
        pytest.param("x[^1]\n\n[^1]: a\r\rb[^1]\n", id="note-region"),
        pytest.param("---\ntitle: T\n---\r" + nested_metadata_aliases(), id="aliases"),
        pytest.param("---\ntitle: T\n---\r" + aliased_metadata_notes(), id="notes"),
    ],
)
def test_lone_carriage_returns_cannot_split_lines_only_for_validation(
    source: str,
) -> None:
    # Pandoc deletes a lone CR; the validated text it reads has none, so every
    # parser sees the same lines as the checks.
    approved = validate_markdown(source)
    assert "\r" not in approved.text
    assert approved.text.split("\n")[2] in {"---", "[^1]: a"}
    assert approved.text.count("\n") == source.count("\n") + source.count("\r")


def test_crlf_and_lone_cr_line_endings_are_normalized() -> None:
    approved = validate_markdown("# Title\r\n\r\nFirst\rSecond\r\n")
    assert approved.text == "# Title\n\nFirst\nSecond\n"


def test_lone_carriage_returns_keep_error_locations() -> None:
    with pytest.raises(ConversionError) as raised:
        validate_markdown("---\rtitle: T\r  ---\rbody\r")
    assert raised.value.category == "yaml_front_matter"
    assert raised.value.location == (3, 1)
