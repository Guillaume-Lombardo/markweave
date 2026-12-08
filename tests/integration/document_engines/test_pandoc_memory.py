"""Real Pandoc tests for nested footnotes and the GHC heap cap (T210)."""

from __future__ import annotations

import json
import os
import random
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from markweave.conversion import pandoc as pandoc_module
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorCode,
    ConversionErrorDetail,
)
from markweave.conversion.markdown_footnotes import (
    footnote_expansion_limit,
    neutralize_nested_footnotes,
    scan_footnotes,
)
from markweave.conversion.pandoc import MIB, PandocConfig, PandocDocxConverter
from markweave.conversion.service import DocxConversionService
from markweave.conversion.source_format import decode_markdown
from markweave.conversion.validation import (
    PANDOC_READER,
    ApprovedMarkdown,
    validate_markdown,
)
from tests.footnote_corpus import (
    BLOCKS_AFTER_FOOTNOTE,
    BLOCKS_INSIDE_FOOTNOTE,
    BOM_METADATA_CYCLE,
    BOM_NESTED_CYCLE,
    E2E_FOOTNOTE_EXPANSION_MAX_BYTES,
    INDENTED_CLOSE_CYCLE,
    INDENTED_DEFINITIONS,
    LAZY_DEFINITION_CYCLES,
    LAZY_DEFINITION_OVER_MATCHES,
    LAZY_REFERENCE_PARAGRAPHS,
    LONG_LABEL_LENGTHS,
    NESTED_REFERENCE_BYPASSES,
    QUOTED_LAZY_REFERENCE_PARAGRAPHS,
    QUOTED_REGION_CYCLES,
    aliased_metadata_notes,
    block_inside_footnote,
    bom_expansion_bomb,
    indented_close_aliases,
    lazy_definition_bomb,
    lazy_definition_document,
    lazy_reference_bomb,
    long_label_bomb,
    long_label_cycle,
    nested_metadata_aliases,
    repeated_long_note,
)
from tests.golden.limits import ArchiveLimits
from tests.golden.openxml import inspect_docx

pytestmark = [pytest.mark.integration, pytest.mark.requires_pandoc]
DOCX_LIMITS = ArchiveLimits(200, 5_000_000, 20_000_000, 200.0)
CYCLE = "Body text[^1].\n\n[^1]: Note text[^1].\n"
# Every Pandoc process in this module runs below this heap, so a scanner
# regression cannot exhaust the shared machine's memory.
SAFE_HEAP = 200 * MIB


def _converter(tmp_path: Path, *, heap: int = SAFE_HEAP) -> PandocDocxConverter:
    return PandocDocxConverter(
        PandocConfig(
            "pandoc",
            30.0,
            2.0,
            tmp_path,
            writer_heap_bytes=heap,
            reader_heap_bytes=heap,
        ),
        os.environ,
    )


def test_capped_cycle_converts_with_a_located_warning(tmp_path: Path) -> None:
    approved = validate_markdown(CYCLE)
    assert approved.warnings == (
        "[footnote_nested at 3:16] A footnote reference or definition inside a "
        "footnote was kept as text.",
    )
    started = time.monotonic()
    docx = _converter(tmp_path).convert(approved, None)
    assert time.monotonic() - started < 30
    snapshot = inspect_docx(docx, DOCX_LIMITS)
    footnotes = snapshot.xml_parts["word/footnotes.xml"]
    assert "Note text[^1]." in footnotes
    assert snapshot.document_text[0].startswith("Body text")


def test_note_bomb_is_refused_before_pandoc_runs(tmp_path: Path, mocker) -> None:
    note = "Repeated note text. " * 500
    bomb = "Body" + "[^1]" * 20_000 + f"\n\n[^1]: {note}\n"
    popen = mocker.spy(pandoc_module.subprocess, "Popen")
    with pytest.raises(ConversionError) as raised:
        DocxConversionService(_converter(tmp_path)).convert(bomb, None)
    assert raised.value.category == "footnote_expansion"
    assert "Repeated note" not in str(raised.value)
    popen.assert_not_called()


def test_heap_overflow_is_a_terminal_memory_limit(tmp_path: Path) -> None:
    markdown = Path("tests/corpus/markdown-structures/document.md").read_text(
        encoding="utf-8"
    )
    with pytest.raises(ConversionError) as raised:
        DocxConversionService(_converter(tmp_path, heap=2 * MIB)).convert(
            markdown, None
        )
    assert raised.value.code is ConversionErrorCode.PANDOC_FAILURE
    assert raised.value.detail is ConversionErrorDetail.MEMORY_LIMIT
    assert not list(tmp_path.iterdir())


def test_admitted_note_copies_stop_at_the_heap_cap(tmp_path: Path) -> None:
    # The final-image E2E input: validation admits it, Pandoc stops at its cap.
    with footnote_expansion_limit(E2E_FOOTNOTE_EXPANSION_MAX_BYTES):
        approved = validate_markdown(repeated_long_note())
    started = time.monotonic()
    with pytest.raises(ConversionError) as raised:
        _converter(tmp_path).convert(approved, None)
    assert time.monotonic() - started < 30
    assert raised.value.code is ConversionErrorCode.PANDOC_FAILURE
    assert raised.value.detail is ConversionErrorDetail.MEMORY_LIMIT


def test_heap_cap_stops_a_cycle_the_scanner_missed(tmp_path: Path, mocker) -> None:
    # Simulate a scanner miss: Pandoc reads the raw cycle and must stop at its
    # heap cap instead of growing for minutes.
    mocker.patch.object(
        pandoc_module,
        "validate_document",
        side_effect=lambda document, **_options: ApprovedMarkdown(
            document.markdown, entrypoint=document.entrypoint
        ),
    )
    started = time.monotonic()
    with pytest.raises(ConversionError) as raised:
        _converter(tmp_path, heap=64 * MIB).convert(ApprovedMarkdown(CYCLE), None)
    assert time.monotonic() - started < 30
    assert raised.value.detail is ConversionErrorDetail.MEMORY_LIMIT


def test_pinned_pandoc_reports_heap_exhaustion_with_status_251(tmp_path: Path) -> None:
    source = tmp_path / "cycle.md"
    source.write_text(CYCLE, encoding="utf-8")
    completed = subprocess.run(
        [
            "pandoc",
            *pandoc_module.pandoc_heap_arguments(64 * MIB),
            "--from=commonmark_x+footnotes",
            "--to=json",
            str(source),
        ],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=60,
    )
    assert completed.returncode in pandoc_module.GHC_HEAP_EXHAUSTED_STATUSES


def _contains_note(node: object) -> bool:
    if isinstance(node, dict):
        return node.get("t") == "Note" or any(map(_contains_note, node.values()))
    if isinstance(node, list):
        return any(map(_contains_note, node))
    return False


def _read_pandoc_ast(source: str) -> dict[str, Any]:
    completed = subprocess.run(
        [
            "pandoc",
            *pandoc_module.pandoc_heap_arguments(SAFE_HEAP),
            f"--from={PANDOC_READER}",
            "--to=json",
        ],
        input=source,
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    return json.loads(completed.stdout)


@pytest.mark.parametrize(
    ("block", "block_types"),
    list(BLOCKS_AFTER_FOOTNOTE.values()),
    ids=list(BLOCKS_AFTER_FOOTNOTE),
)
def test_scanner_keeps_references_in_an_adjacent_pandoc_block(
    block: str, block_types: list[str]
) -> None:
    source = f"Text[^note].\n\n[^note]: Note.\n{block}"
    original = _read_pandoc_ast(source)
    assert [node["t"] for node in original["blocks"]] == ["Para", *block_types]
    assert _contains_note(original["blocks"][-1])
    approved = validate_markdown(source, strict=True)
    assert _read_pandoc_ast(approved.text) == original


@pytest.mark.parametrize(
    ("definition", "continuation"),
    list(BLOCKS_INSIDE_FOOTNOTE.values()),
    ids=list(BLOCKS_INSIDE_FOOTNOTE),
)
def test_pandoc_keeps_continuations_the_scanner_escapes_in_the_note(
    definition: str, continuation: str
) -> None:
    source = block_inside_footnote(definition, continuation)
    blocks = _read_pandoc_ast(source)["blocks"]
    # Only the outer reference is live: the nested one stayed inside the note,
    # where Pandoc drops it, so escaping it is the scanner's only change.
    assert _top_level_notes(blocks[0]) == 1
    assert not _contains_note(blocks[1:])
    assert len(neutralize_nested_footnotes(source).edits) == 1


def _top_level_notes(paragraph: dict[str, Any]) -> int:
    return sum(inline.get("t") == "Note" for inline in paragraph["c"])


@pytest.mark.parametrize(
    "form", list(LAZY_DEFINITION_CYCLES), ids=list(LAZY_DEFINITION_CYCLES)
)
def test_scanner_and_pandoc_agree_on_lazy_definition_lines(form: str) -> None:
    # Name another label on the lazy line so Pandoc reads it without a cycle:
    # "[^b]" stays literal text unless Pandoc reads that line as a definition.
    source = lazy_definition_document(LAZY_DEFINITION_CYCLES[form], "b")
    paragraph = _read_pandoc_ast(source)["blocks"][0]
    pandoc_defines = _top_level_notes(paragraph) == 2
    assert pandoc_defines == (form in LAZY_DEFINITION_OVER_MATCHES)
    # The scanner always treats the lazy label as a reference: escaped here
    # because it lies in a note region. Where Pandoc reads a definition, the
    # escape is a documented, safe over-approximation.
    edits = neutralize_nested_footnotes(source).edits
    assert [edit[0] for edit in edits] == [source.rfind("[^b]")]


@pytest.mark.parametrize(
    "paragraph",
    [*LAZY_REFERENCE_PARAGRAPHS.values(), *QUOTED_LAZY_REFERENCE_PARAGRAPHS.values()],
    ids=[*LAZY_REFERENCE_PARAGRAPHS, *QUOTED_LAZY_REFERENCE_PARAGRAPHS],
)
def test_scanner_and_pandoc_agree_on_lazy_references(paragraph: str) -> None:
    head, _, tail = paragraph.rpartition("[^a]")
    source = f"Text [^a] [^b]\n\n[^a]: Note.\n\n{head}[^b]{tail}\n"
    # "[^b]" stays literal text: Pandoc reads its line as paragraph text.
    assert _top_level_notes(_read_pandoc_ast(source)["blocks"][0]) == 1
    # The scanner keeps "[^b]" a reference: the two top-level references and
    # the lazy one are all counted.
    assert scan_footnotes(source).counted_references == 3


@pytest.mark.parametrize(
    "source", list(INDENTED_DEFINITIONS.values()), ids=list(INDENTED_DEFINITIONS)
)
def test_scanner_and_pandoc_agree_on_indented_definitions(source: str) -> None:
    # Pandoc reads the cycle-free variant: "a[^2]" references a defined note.
    paragraph = _read_pandoc_ast(source.replace("b[^2]", "b"))["blocks"][0]
    assert _top_level_notes(paragraph) == 1
    assert neutralize_nested_footnotes(source).edits == (
        (source.rfind("[^2]"), source.rfind("[^2]"), "\\"),
    )


def test_pandoc_reads_a_long_footnote_label() -> None:
    # The scanner's labels have no length cap because Pandoc's have none.
    label = "a" * 1_200
    paragraph = _read_pandoc_ast(f"Text [^{label}]\n\n[^{label}]: Dad\n")["blocks"]
    assert _top_level_notes(paragraph[0]) == 1
    assert scan_footnotes(f"Text [^{label}]\n\n[^{label}]: Dad\n").edits == ()


@pytest.mark.parametrize("line", ["\v", "\xa0"], ids=["vt", "nbsp"])
def test_pandoc_reads_yaml_after_a_non_blank_whitespace_line(line: str) -> None:
    # Validation keeps checking these blocks as YAML because Pandoc does too:
    # it fails on them instead of reading a thematic break.
    completed = subprocess.run(
        [
            "pandoc",
            *pandoc_module.pandoc_heap_arguments(SAFE_HEAP),
            f"--from={PANDOC_READER}",
            "--to=json",
        ],
        input=f"---\n{line}\ntitle: T\n---\n\nBody\n",
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert completed.returncode != 0
    assert "YAML metadata" in completed.stderr


@pytest.mark.parametrize("blank", ["", " \t "])
def test_scanner_keeps_pandocs_leading_thematic_break(blank: str) -> None:
    source = f"---\n{blank}\nParagraph text.\n\n---\n"
    original = _read_pandoc_ast(source)
    assert original["meta"] == {}
    assert [node["t"] for node in original["blocks"]] == [
        "HorizontalRule",
        "Para",
        "HorizontalRule",
    ]
    assert _read_pandoc_ast(validate_markdown(source).text) == original


def _nested_notes(node: object) -> int:
    if isinstance(node, dict):
        if node.get("t") == "Note":
            return int(_contains_note(node.get("c"))) + _nested_notes(node.get("c"))
        return sum(map(_nested_notes, node.values()))
    if isinstance(node, list):
        return sum(map(_nested_notes, node))
    return 0


def test_nested_note_detector_sees_a_raw_note_inside_a_note() -> None:
    note = {"t": "Note", "c": [{"t": "Para", "c": [{"t": "Note", "c": []}]}]}
    assert _nested_notes({"blocks": [{"t": "Para", "c": [note]}]}) == 1
    assert _nested_notes({"blocks": [{"t": "Note", "c": []}]}) == 0


@pytest.mark.parametrize(
    "source",
    [
        *NESTED_REFERENCE_BYPASSES.values(),
        "---\nabstract: |\n  a[^1]\n\n  [^1]: b[^1]\n---\n\nBody\n",
        *map(lazy_definition_document, LAZY_DEFINITION_CYCLES.values()),
        *QUOTED_REGION_CYCLES.values(),
        long_label_cycle(),
        *(
            lazy_reference_bomb(paragraph, 20, 400)
            for paragraph in QUOTED_LAZY_REFERENCE_PARAGRAPHS.values()
        ),
    ],
    ids=[
        *NESTED_REFERENCE_BYPASSES,
        "metadata-block-scalar",
        *(f"lazy-{form}" for form in LAZY_DEFINITION_CYCLES),
        *(f"quoted-region-{form}" for form in QUOTED_REGION_CYCLES),
        "long-label",
        *(f"{form}-references" for form in QUOTED_LAZY_REFERENCE_PARAGRAPHS),
    ],
)
def test_neutralized_bypasses_read_without_a_nested_note(
    tmp_path: Path, source: str
) -> None:
    approved = validate_markdown(source)
    path = tmp_path / "approved.md"
    path.write_text(approved.text, encoding="utf-8")
    completed = subprocess.run(
        [
            "pandoc",
            *pandoc_module.pandoc_heap_arguments(SAFE_HEAP),
            f"--from={PANDOC_READER}",
            "--to=json",
            str(path),
        ],
        check=False,
        capture_output=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.returncode
    # Pandoc may read some inputs without any note, for example once the
    # unwrapped <div> leaves an unclosed fence; it never reads a nested one.
    assert _nested_notes(json.loads(completed.stdout)) == 0


def test_double_bom_cycle_converts_with_a_warning(tmp_path: Path) -> None:
    # Pandoc drops one BOM; validation drops them all, so it sees the cycle.
    warnings: list[str] = []
    started = time.monotonic()
    docx = DocxConversionService(_converter(tmp_path)).convert(
        decode_markdown(BOM_NESTED_CYCLE), None, warnings=warnings
    )
    assert time.monotonic() - started < 30
    assert warnings == [
        "[footnote_nested at 1:8] A footnote reference or definition inside a "
        "footnote was kept as text.",
    ]
    assert "b[^1]" in inspect_docx(docx, DOCX_LIMITS).xml_parts["word/footnotes.xml"]


@pytest.mark.parametrize(
    ("source", "category"),
    [
        pytest.param(bom_expansion_bomb(), "footnote_expansion", id="bom-bomb"),
        pytest.param(BOM_METADATA_CYCLE, "footnote_metadata", id="bom-front-matter"),
        pytest.param(aliased_metadata_notes(), "yaml_front_matter", id="aliases"),
        pytest.param(nested_metadata_aliases(), "yaml_front_matter", id="nested"),
        pytest.param(INDENTED_CLOSE_CYCLE, "yaml_front_matter", id="indented-close"),
        pytest.param(
            indented_close_aliases(), "yaml_front_matter", id="indented-aliases"
        ),
        pytest.param(lazy_definition_bomb(), "footnote_expansion", id="lazy-bomb"),
        pytest.param(
            lazy_definition_bomb("> "), "footnote_expansion", id="lazy-quoted-bomb"
        ),
        *(
            pytest.param(
                long_label_bomb(length),
                "footnote_expansion",
                id=f"long-label-{length}-bomb",
            )
            for length in LONG_LABEL_LENGTHS
        ),
        *(
            pytest.param(
                lazy_reference_bomb(LAZY_REFERENCE_PARAGRAPHS[form]),
                "footnote_expansion",
                id=f"lazy-{form}-bomb",
            )
            for form in ("indented-gt-line", "ordered-two")
        ),
    ],
)
def test_hidden_expansions_are_refused_before_pandoc_runs(
    tmp_path: Path, mocker, source: str, category: str
) -> None:
    popen = mocker.spy(pandoc_module.subprocess, "Popen")
    with pytest.raises(ConversionError) as raised:
        DocxConversionService(_converter(tmp_path)).convert(source, None)
    assert raised.value.category == category
    popen.assert_not_called()


def test_pandoc_reads_metadata_past_an_indented_delimiter(tmp_path: Path) -> None:
    # Benign input: Pandoc keeps reading YAML after "  ---", which is why
    # validation refuses a block that markdown-it closes there.
    path = tmp_path / "metadata.md"
    path.write_text("---\na: |\n  x\n  ---\nb: later\n---\n\nBody\n", "utf-8")
    completed = subprocess.run(
        [
            "pandoc",
            *pandoc_module.pandoc_heap_arguments(SAFE_HEAP),
            f"--from={PANDOC_READER}",
            "--to=json",
            str(path),
        ],
        check=False,
        capture_output=True,
        timeout=60,
    )
    assert completed.returncode == 0
    assert "b" in json.loads(completed.stdout)["meta"]


# Differential fuzz in the grammar of the T223 security reviews: container
# prefixes, indented quote markers and ordered markers around definitions.
_FUZZ_PREFIXES = (
    *("", "", "> ", "> > ", "- ", "1. ", "2. ", "0. ", "10) ", "01. "),
    *("  ", "   ", "    ", "     ", "\t", " \t", "\t\t", ">     ", ">\t"),
    *("-     ", "1.    ", "    > ", "  - ", "    - "),
)
_FUZZ_BODIES = ("p", "text", ">", "> >", ">>", "", "", "-", "1.", "# h", "```")
_FUZZ_HEADS = ("[^a]: Dad", "> [^a]: Dad", "- [^a]: Dad", "[^a]:\n    Dad")
# Review R3: labels longer than a CommonMark link label.
_FUZZ_LABELS = ("a", "a", "a", "a" * 1_200)


def _fuzz_document(rng: random.Random) -> str:
    lines = [rng.choice(_FUZZ_HEADS)]
    for _ in range(rng.randint(1, 5)):
        body = "[^a]: y" if rng.random() < 0.35 else rng.choice(_FUZZ_BODIES)
        lines.append(rng.choice(_FUZZ_PREFIXES) + body)
    lines.append(rng.choice(_FUZZ_PREFIXES) + "[^a]: z")
    top = "Top [^a]\n\n" if rng.random() < 0.5 else ""
    source = top + "\n".join(lines) + "\n"
    return source.replace("[^a]", f"[^{rng.choice(_FUZZ_LABELS)}]")


def _text_bytes(node: object) -> int:
    """Return the UTF-8 size of the text in a Pandoc AST node."""

    if isinstance(node, dict):
        kind = node.get("t")
        if kind == "Str":
            return len(node["c"].encode())
        if kind in {"Space", "SoftBreak"}:
            return 1
        if kind in {"Code", "CodeBlock"}:
            return len(node["c"][-1].encode())
        node = list(node.values())
    if isinstance(node, list):
        return sum(map(_text_bytes, node))
    return 0


def _note_sizes(node: object) -> list[int]:
    if isinstance(node, dict):
        if node.get("t") == "Note":
            return [_text_bytes(node["c"])]
        node = list(node.values())
    if isinstance(node, list):
        return [size for child in node for size in _note_sizes(child)]
    return []


def _note_counts(node: object, *, inside: bool = False) -> tuple[int, int]:
    """Return the top-level and nested notes of a Pandoc AST node."""

    if isinstance(node, dict):
        if node.get("t") == "Note":
            top, nested = _note_counts(node.get("c"), inside=True)
            return top + (not inside), nested + inside
        node = list(node.values())
    if isinstance(node, list):
        counts = [_note_counts(child, inside=inside) for child in node]
        return sum(top for top, _ in counts), sum(nested for _, nested in counts)
    return 0, 0


@pytest.mark.slow
def test_seeded_lazy_continuation_fuzz_agrees_with_pandoc() -> None:
    rng = random.Random(223)  # noqa: S311 - reproducible fuzz input
    for _ in range(150):
        source = _fuzz_document(rng)
        approved = validate_markdown(source)
        completed = subprocess.run(
            [
                "pandoc",
                *pandoc_module.pandoc_heap_arguments(SAFE_HEAP),
                f"--from={PANDOC_READER}",
                "--to=json",
            ],
            input=approved.text,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        assert completed.returncode == 0, repr(source)
        blocks = json.loads(completed.stdout)["blocks"]
        top, nested = _note_counts(blocks)
        scan = scan_footnotes(source)
        # No live reference stays inside a note, every top-level copy of the
        # note is one the expansion budget counted, and no note holds more
        # text than the budget assumed for it.
        assert nested == 0, repr(source)
        assert top <= max(scan.counted_references, 1), repr(source)
        assert max(_note_sizes(blocks), default=0) <= scan.largest_note_bytes, repr(
            source
        )
