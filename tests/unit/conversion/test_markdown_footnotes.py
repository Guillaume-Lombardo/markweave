"""Unit and security tests for nested footnote neutralization (T210)."""

from __future__ import annotations

import re
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path, PurePosixPath
from time import process_time

import pytest

from markweave.conversion.archive import ApprovedDocument
from markweave.conversion.errors import ConversionError
from markweave.conversion.markdown_footnotes import (
    DEFAULT_FOOTNOTE_EXPANSION_MAX_BYTES,
    FOOTNOTE_EXPANSION_CATEGORY,
    footnote_expansion_limit,
    footnote_expansion_max_bytes,
    footnote_label,
    neutralize_nested_footnotes,
    scan_footnotes,
)
from markweave.conversion.validation import (
    PANDOC_READER,
    validate_document,
    validate_markdown,
)
from tests.footnote_corpus import (
    BLOCKS_AFTER_FOOTNOTE,
    E2E_FOOTNOTE_EXPANSION_MAX_BYTES,
    INDENTED_DEFINITIONS,
    repeated_long_note,
)

LABEL = r"\[\^(?P<label>(?:[^\[\]\\\n]|\\[^\n])+)\]"
WARNING = "A footnote reference or definition inside a footnote was kept as text."


def neutralized(source: str) -> str:
    return neutralize_nested_footnotes(source).text


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "a[^1]\n\n[^1]: b[^1]\n", "a[^1]\n\n[^1]: b\\[^1]\n", id="direct-cycle"
        ),
        pytest.param(
            "a[^1]\n\n[^1]: b[^2]\n\n[^2]: c[^1]\n",
            "a[^1]\n\n[^1]: b\\[^2]\n\n[^2]: c\\[^1]\n",
            id="indirect-cycle",
        ),
        pytest.param(
            "a[^A]\n\n[^a]: b[^A]\n", "a[^A]\n\n[^a]: b\\[^A]\n", id="case-folding"
        ),
        pytest.param(
            "a[^STRASSE]\n\n[^straße]: b[^Strasse]\n",
            "a[^STRASSE]\n\n[^straße]: b\\[^Strasse]\n",
            id="unicode-case-folding",
        ),
        pytest.param(
            "a[^x  Y]\n\n[^X y]: b[^ x\ty ]\n",
            "a[^x  Y]\n\n[^X y]: b\\[^ x\ty ]\n",
            id="whitespace-labels",
        ),
        pytest.param(
            "a[^1]\n\n> [^1]: q[^1]\n>\n>     more[^1]\n\nout[^1]\n",
            "a[^1]\n\n> [^1]: q\\[^1]\n>\n>     more\\[^1]\n\nout[^1]\n",
            id="blockquote-definition",
        ),
        pytest.param(
            "a[^1]\n\n- [^1]: item[^1]\n", "a[^1]\n\n- [^1]: item\\[^1]\n", id="list"
        ),
        pytest.param(
            "a[^1]\n\n[^1]: one\nlazy[^1]\n\n    indented[^1]\n\nbody[^1]\n",
            "a[^1]\n\n[^1]: one\nlazy\\[^1]\n\n    indented\\[^1]\n\nbody[^1]\n",
            id="continuation",
        ),
        pytest.param(
            "x[^1]\n\n[^1]: [^2]: inner[^1]\n",
            "x[^1]\n\n[^1]: [^2]: inner\\[^1]\n",
            id="definition-inside-definition",
        ),
        pytest.param(
            "a[^1]\n\n[^1]: b\\[^1] \\\\[^1]\n",
            "a[^1]\n\n[^1]: b\\[^1] \\\\\\[^1]\n",
            id="backslashes",
        ),
    ],
)
def test_nested_references_become_literal_text(source: str, expected: str) -> None:
    assert neutralized(source) == expected
    assert neutralized(expected) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "a[^1]\n\n[^1]: b `[^1]` c\n",
            "a[^1]\n\n[^1]: b `\\[^1]` c\n",
            id="code-span",
        ),
        pytest.param(
            "a[^1]\n\n[^1]: b ``x ` [^1]`` c\n",
            "a[^1]\n\n[^1]: b ``x ` \\[^1]`` c\n",
            id="double-code-span",
        ),
        pytest.param(
            "a[^1]\n\n[^1]: b\n\n    ```\n    [^1]\n    ```\n",
            "a[^1]\n\n[^1]: b\n\n    ```\n    \\[^1]\n    ```\n",
            id="fence",
        ),
        pytest.param(
            "a[^1]\n\n```\n[^1]: b[^1]\n```\n",
            "a[^1]\n\n```\n[^1]: b\\[^1]\n```\n",
            id="top-level-fence",
        ),
        pytest.param(
            "a[^1]\n\n```\n[^1]: b[^1]\n",
            "a[^1]\n\n```\n[^1]: b\\[^1]\n",
            id="unclosed-fence",
        ),
    ],
)
def test_code_is_over_matched_on_purpose(source: str, expected: str) -> None:
    # Code spans and fences do not protect a reference: Pandoc ends them at
    # block boundaries the line scanner cannot see, so a visible backslash in
    # rare code is the safe direction.
    assert neutralized(source) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        pytest.param("a[^1]\n\n[^1]: b[^2]\n", id="undefined-label"),
        pytest.param("a[^1]\n\n[^1]: b\n\nbody[^1]\n", id="outside-note"),
        pytest.param("plain text without notes\n", id="no-footnotes"),
    ],
)
def test_top_level_references_are_unchanged(source: str) -> None:
    assert neutralized(source) == source


@pytest.mark.unit
@pytest.mark.parametrize(
    "block",
    [source for source, _ in BLOCKS_AFTER_FOOTNOTE.values()],
    ids=BLOCKS_AFTER_FOOTNOTE,
)
def test_adjacent_top_level_block_ends_note_region(block: str) -> None:
    note = "[^note]: Note with é.\n"
    source = f"Text[^note].\n\n{note}{block}"
    result = neutralize_nested_footnotes(source)
    assert result.text == source
    assert result.edits == ()
    # Keep counting code and other literal references toward the safety budget.
    assert result.copied_bytes == block.count("[^note]") * len(note.encode())


@pytest.mark.unit
@pytest.mark.parametrize("separator", ["", "\n"])
def test_unquoted_definition_ends_the_preceding_quoted_region(separator: str) -> None:
    source = (
        "Text[^old] [^new].\n\n> [^old]: First.\n\n"
        f"[^new]: Second.\n{separator}> Quote[^new]\n"
    )
    assert neutralized(source) == source


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source", "copied"),
    [
        pytest.param("Text [^a]\n\n[^a]: x\n\np\n    [^a]: y\n", 12, id="paragraph"),
        pytest.param("Text [^a]\n\n[^a]: x\n\np\n\t[^a]: y\n", 9, id="tab"),
        pytest.param("Text [^a]\n\n[^a]: x\n\n> p\n    [^a]: y\n", 12, id="quote"),
    ],
)
def test_lazy_definition_line_outside_a_note_is_a_counted_reference(
    source: str, copied: int
) -> None:
    # Pandoc reads "p [^a]: y" as one paragraph with a live reference, so the
    # label counts. It is still sized as a note in case it is a definition.
    result = neutralize_nested_footnotes(source)
    assert result.text == source
    assert result.copied_bytes == copied
    assert scan_footnotes(source).counted_references == 2


@pytest.mark.unit
@pytest.mark.parametrize(
    ("line", "lazy"),
    [
        pytest.param("   >", False, id="three-space-quote-marker"),
        pytest.param("> > \t", False, id="nested-quote-markers"),
        pytest.param("    >", True, id="four-space-gt"),
        pytest.param("\t>", True, id="tab-gt"),
        pytest.param(">     >", True, id="indented-gt-in-quote"),
    ],
)
def test_only_real_quote_markers_make_a_blank_line(line: str, lazy: bool) -> None:
    source = f"Text [^a]\n\n[^a]: x\n\np\n{line}\n    [^a]: y\n"
    # After a blank line the indented line is code or a definition; after
    # text it is a lazy continuation whose reference counts.
    assert scan_footnotes(source).counted_references == (2 if lazy else 1)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("marker", "lazy"),
    [
        pytest.param("1.", False, id="one"),
        pytest.param("01)", False, id="zero-padded-one"),
        pytest.param("2.", True, id="two"),
        pytest.param("0.", True, id="zero"),
        pytest.param("123456789)", True, id="nine-digits"),
    ],
)
def test_only_an_ordered_list_starting_at_one_interrupts_a_paragraph(
    marker: str, lazy: bool
) -> None:
    source = f"Text [^a]\n\n[^a]: x\n\np\n{marker} [^a]: y\n"
    assert scan_footnotes(source).counted_references == (2 if lazy else 1)


@pytest.mark.unit
@pytest.mark.parametrize(
    "source", list(INDENTED_DEFINITIONS.values()), ids=list(INDENTED_DEFINITIONS)
)
def test_indented_definition_without_lazy_text_stays_a_definition(
    source: str,
) -> None:
    # After a blank or a quote-only line nothing can continue lazily, and
    # fewer than four columns cannot form indented code.
    result = neutralize_nested_footnotes(source)
    assert result.text == source.replace("b[^2]", "b\\[^2]")
    assert result.copied_bytes == 0


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        pytest.param("[^a\\[^b] [^a\\[^b]", id="escaped-bracket-in-label"),
        pytest.param("[^\\[^\\[^a] [^a]", id="escaped-bracket-run"),
        pytest.param("[^a [^b] [^b]]", id="unescaped-bracket-ends-label"),
        pytest.param("[^a\\\n[^b] [^b]", id="backslash-at-line-end"),
        pytest.param("[^] [^ ] [^\\]] [^\\]]", id="empty-and-escaped-close"),
    ],
)
def test_reference_scan_matches_the_label_grammar(source: str) -> None:
    # The linear reference scan must find exactly the labels that a regex
    # search over Pandoc's label grammar finds.
    text = f"{source}\n\n" + "".join(
        f"[^{match['label']}]: note\n\n" for match in re.finditer(LABEL, source)
    )
    expected = len(re.findall(LABEL, source))
    assert scan_footnotes(text).counted_references == expected


@pytest.mark.unit
def test_inline_notes_are_text_in_the_pinned_reader() -> None:
    # Pandoc 3.10.2 renders ^[...] literally without inline_notes, so its
    # references are top-level references.
    assert "inline_notes" not in PANDOC_READER
    source = "a^[inline [^1]]\n\n[^1]: one\n"
    assert neutralized(source) == source


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "a[^1]\n\n`` [^1]: x[^1]\n\n[^1]: y`` [^1]\n", id="span-across-blank"
        ),
        pytest.param("a[^1]\n\n[^1]: \\`b[^1]`\n", id="escaped-backtick"),
        pytest.param(
            "a[^2]\n\n[^1]: x\n\n    ```\n[^2]: b[^2]\n", id="note-fence-ends-with-note"
        ),
        pytest.param(
            "a[^2]\n\n> ```\n[^2]: b[^2]\n", id="quoted-fence-ends-with-quote"
        ),
        pytest.param("a[^2]\n\n- ```\n[^2]: b[^2]\n", id="list-fence-ends-with-list"),
        pytest.param(
            "a[^2]\n\n    ```\n[^2]: b[^2]\n", id="indented-code-is-not-a-fence"
        ),
        pytest.param(
            "a[^1]\n\n[^1]: x\n    a\u2028\u2028b[^1]\n", id="unicode-separators"
        ),
        pytest.param(
            "a[^1]\n\n[^1]: x\n\u00a0\nb[^1]\n", id="no-break-space-is-not-blank"
        ),
    ],
)
def test_scanner_constructs_cannot_hide_a_cycle(source: str) -> None:
    result = neutralize_nested_footnotes(source)
    (edit,) = result.edits
    assert source[edit[0] : edit[0] + 2] == "[^"
    assert source.rfind("[^") == edit[0]


@pytest.mark.unit
def test_footnote_label_matches_pandoc() -> None:
    assert footnote_label(" X\t\n  Y ") == "x y"
    assert footnote_label("STRASSE") == footnote_label("straße")


@pytest.mark.unit
def test_expansion_budget_refuses_repeated_long_notes_without_content() -> None:
    note = "secret " * 20
    source = "a" + "[^n]" * 50 + f"\n\n[^n]: {note}\n"
    limit = len(source) + 49 * len(f"[^n]: {note}\n")
    with (
        footnote_expansion_limit(limit - 1),
        pytest.raises(ConversionError) as raised,
    ):
        neutralize_nested_footnotes(source)
    assert raised.value.category == FOOTNOTE_EXPANSION_CATEGORY
    assert raised.value.detail is None
    assert str(raised.value).startswith("[footnote_expansion] ")
    assert "Reference each long footnote once." in str(raised.value)
    assert "secret" not in str(raised.value)
    with footnote_expansion_limit(limit):
        assert neutralized(source) == source


@pytest.mark.unit
def test_expansion_budget_counts_only_extra_top_level_copies() -> None:
    notes = "".join(f"[^{index}]: {'x' * 100}\n" for index in range(50))
    references = "".join(f"[^{index}]" for index in range(50))
    source = f"{references}\n\n{notes}"
    with footnote_expansion_limit(len(source)):
        assert neutralized(source) == source
    # Nested copies are neutralized before the budget is computed.
    nested = f"a[^1]\n\n[^1]: {'[^1]' * 1000}\n"
    with footnote_expansion_limit(len(nested)):
        assert neutralized(nested).count("\\[^1]") == 1000


@pytest.mark.unit
def test_expansion_budget_never_refuses_an_admitted_source_by_size_alone() -> None:
    source = "a[^1]\n\n[^1]: " + "x" * 200 + "\n"
    with footnote_expansion_limit(10):
        assert neutralized(source) == source
    with footnote_expansion_limit(10), pytest.raises(ConversionError):
        neutralized(source + "\nb[^1]\n")


@pytest.mark.unit
def test_e2e_heap_input_fits_the_e2e_expansion_budget() -> None:
    # The final-image heap test needs Pandoc to run: validation must accept it.
    settings = Path("scripts/e2e/runtime-settings.sh").read_text(encoding="utf-8")
    limits = dict(re.findall(r"--env (MARKWEAVE_CONVERSION_\w+)=(\d+)", settings))
    assert "MARKWEAVE_CONVERSION_HARD_MAX_DECOMPRESSED_BYTES" not in settings
    assert "MARKWEAVE_CONVERSION_UPLOAD_HARD_MAX_BYTES" not in settings
    assert (
        4
        * max(
            int(limits["MARKWEAVE_CONVERSION_UPLOAD_MAX_BYTES"]),
            int(limits["MARKWEAVE_CONVERSION_MAX_DECOMPRESSED_BYTES"]),
        )
        == E2E_FOOTNOTE_EXPANSION_MAX_BYTES
    )
    source = repeated_long_note()
    with footnote_expansion_limit(E2E_FOOTNOTE_EXPANSION_MAX_BYTES):
        assert validate_markdown(source).warnings == ()
    with (
        footnote_expansion_limit(E2E_FOOTNOTE_EXPANSION_MAX_BYTES // 2),
        pytest.raises(ConversionError),
    ):
        validate_markdown(source)


@pytest.mark.unit
def test_expansion_limit_context_is_validated_and_restored() -> None:
    assert footnote_expansion_max_bytes.get() == DEFAULT_FOOTNOTE_EXPANSION_MAX_BYTES
    with footnote_expansion_limit(123):
        assert footnote_expansion_max_bytes.get() == 123
    assert footnote_expansion_max_bytes.get() == DEFAULT_FOOTNOTE_EXPANSION_MAX_BYTES
    for invalid in (0, -1, True, 1.5):
        with (
            pytest.raises(ValueError, match="positive integer"),
            footnote_expansion_limit(invalid),  # ty: ignore[invalid-argument-type]
        ):
            pass


@pytest.mark.unit
def test_metadata_note_copies_count_toward_the_expansion_budget() -> None:
    note = "[^1]: " + "z" * 100
    source = f'---\nabstract: "x[^1] y[^1]\\n\\n{note}"\n---\n\nBody\n'
    limit = len(source) + len(note)
    with footnote_expansion_limit(limit):
        assert validate_markdown(source).warnings == ()
    with (
        footnote_expansion_limit(limit - 1),
        pytest.raises(ConversionError) as raised,
    ):
        validate_markdown(source)
    assert raised.value.category == FOOTNOTE_EXPANSION_CATEGORY


@pytest.mark.unit
def test_metadata_without_nested_references_is_accepted() -> None:
    source = '---\nabstract: "x[^1]\\n\\n[^1]: plain"\ntitle: T\n---\n\nBody\n'
    assert validate_markdown(source).warnings == ()


@pytest.mark.unit
def test_validation_warns_with_the_original_source_location() -> None:
    approved = validate_markdown(
        "Intro <b>bold</b>\r\n\r\na[^1]\r\n\r\n[^1]: b <i>x</i> c[^1]\r\n"
    )
    assert approved.text.endswith(" c\\[^1]\n")
    assert approved.warnings == (f"[footnote_nested at 5:19] {WARNING}",)
    plain = validate_markdown("a[^1]\n\n[^1]: b[^1] c[^1]\n")
    assert plain.warnings == (f"[footnote_nested at 3:8] {WARNING}",)


@pytest.mark.unit
def test_strict_validation_refuses_nested_references() -> None:
    with pytest.raises(ConversionError) as raised:
        validate_markdown("a[^1]\n\n[^1]: secret[^1]\n", strict=True)
    assert raised.value.category == "footnote_nested"
    assert raised.value.location == (3, 13)
    assert "secret" not in str(raised.value)


@pytest.mark.unit
def test_document_validation_maps_package_lines_and_is_idempotent() -> None:
    document = ApprovedDocument(
        "a[^1]\n\n[^1]: b[^1]\n",
        PurePosixPath("docs/input.md"),
        (),
        source_lines=(10, 11, 12),
    )
    approved = validate_document(document)
    assert approved.warnings == (f"[footnote_nested at 12:8] {WARNING}",)
    again = validate_document(
        ApprovedDocument(approved.text, document.entrypoint, ()),
        html_policy="reject",
    )
    assert again.text == approved.text
    assert again.warnings == ()


def _scaled(builder: Callable[[int], str]) -> tuple[float, float]:
    timings = []
    for count in (20_000, 80_000):
        source = builder(count)
        best = float("inf")
        for _ in range(3):
            started = process_time()
            with suppress(ConversionError):
                neutralize_nested_footnotes(source)
            best = min(best, process_time() - started)
        timings.append(best)
    return timings[0], timings[1]


@pytest.mark.unit
@pytest.mark.parametrize(
    "builder",
    [
        pytest.param(lambda count: "a[^1]\n\n[^1]: " + "[^1]" * count, id="refs"),
        pytest.param(
            lambda count: (
                "[^1]: x\n" + "".join(f"`{'`' * (i % 50)} " for i in range(count))
            ),
            id="backtick-runs",
        ),
        pytest.param(
            lambda count: "".join(f"[^{i}]: [^{i + 1}]\n" for i in range(count)),
            id="definition-chain",
        ),
        pytest.param(
            lambda count: "[^1]: x\n" + "\\" * count + "[^1]" * (count // 4),
            id="backslashes",
        ),
        pytest.param(
            lambda count: "".join("[^1]: x\n\n    ```\n" for _ in range(count // 4)),
            id="fences",
        ),
        pytest.param(
            lambda count: "a[^1]\n\n[^1]: x\n" + "  [^2]: y\n" * (count // 4),
            id="nested-definitions",
        ),
        pytest.param(
            lambda count: "[^1]: x\n\n" + "- `[^1]`\n" * (count // 8),
            id="defined-references",
        ),
        pytest.param(
            lambda count: "[^1]: x\n\n" + "p\n    [^1]: y\n\n" * (count // 8),
            id="lazy-definitions",
        ),
        pytest.param(
            lambda count: "> [^1]: x\n" + "   >" * count + " x[^1]\n",
            id="quote-marker-run",
        ),
        pytest.param(
            lambda count: "> [^1]: x\n" + "   > \t" * (count // 2) + "\n[^1]\n",
            id="blank-quote-marker-run",
        ),
        pytest.param(
            lambda count: "[^1]: x\n\np\n" + "2. " * count + "[^1]: y\n",
            id="ordered-marker-run",
        ),
        pytest.param(
            lambda count: f"a[^{'b' * count}]\n\n[^{'b' * count}]: [^{'b' * count}]\n",
            id="long-labels",
        ),
        pytest.param(
            lambda count: "[^1]: x\n[^" + "\\[^" * count + "\n",
            id="escaped-bracket-run",
        ),
        pytest.param(
            lambda count: "[^1]: x\n" + f"> [^{'b' * 40}\n" * (count // 40),
            id="unclosed-label-lines",
        ),
    ],
)
def test_neutralization_is_linear(builder: Callable[[int], str]) -> None:
    small, large = _scaled(builder)
    # Four times the input; a quadratic scan would take about sixteen times longer.
    assert large < max(small, 0.005) * 8
