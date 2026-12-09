"""Linear footnote reference rule: parity with mdit-py-plugins and bounded time (T225)."""

from __future__ import annotations

import importlib
import json
import pkgutil
import random
import subprocess
import sys
from collections.abc import Callable, MutableMapping
from functools import partial
from pathlib import Path
from time import process_time
from typing import Any

import pytest
from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline
from mdit_py_plugins.footnote import footnote_plugin
from mdit_py_plugins.footnote.index import footnote_ref

import markweave
from markweave.conversion.markdown_footnote_ref import (
    footnote_ref_linear,
    linear_footnote_plugin,
)
from tests.footnote_corpus import (
    BLOCKS_AFTER_FOOTNOTE,
    BLOCKS_INSIDE_FOOTNOTE,
    BRACKET_LABEL_NOTES,
    LAZY_DEFINITION_CYCLES,
    NESTED_REFERENCE_BYPASSES,
    ORDINARY_FOOTNOTE_DOCUMENTS,
    REFERENCE_RUN_UNITS,
    block_inside_footnote,
    lazy_definition_document,
    reference_run,
)

pytestmark = pytest.mark.unit

_REPOSITORY = Path(__file__).resolve().parents[3]
_FUZZ_FRAGMENTS = (
    "[",
    "]",
    "^",
    "\\",
    " ",
    "\n",
    "\n\n",
    "a",
    "1",
    "[^",
    "^[",
    "[^1]",
    "[^a]",
    "\\[",
    "\\]",
    "\\\\",
    "[^1]: ",
    "[^a[b]: ",
    "`",
    "*",
    "(u)",
    ":",
    "<b>",
)
_FUZZ_DEFINITIONS = "[^1]: x\n[^a]: y\n[^a[b]: z\n[^a\\[b]: w\n[^\\]: v\n\n"


def _stock(*, always_match: bool = False) -> MarkdownIt:
    return MarkdownIt("commonmark").use(footnote_plugin, always_match_refs=always_match)


def _linear(*, always_match: bool = False) -> MarkdownIt:
    return MarkdownIt("commonmark").use(
        linear_footnote_plugin, always_match_refs=always_match
    )


def _has_unescaped_bracket(label: str) -> bool:
    escaped = False
    for char in label:
        if char == "[" and not escaped:
            return True
        escaped = char == "\\" and not escaped
    return False


def _bracket_free_reference(
    state: StateInline, silent: bool, *, always_match: bool = False
) -> bool:
    """Apply mdit-py-plugins' rule, then reject a label with an unescaped ``[``."""
    start = state.pos
    if not footnote_ref(state, True, always_match=always_match):
        return False
    label = state.src[start + 2 : state.pos - 1]
    state.pos = start
    if _has_unescaped_bracket(label):
        return False
    return footnote_ref(state, silent, always_match=always_match)


def _oracle(*, always_match: bool = False) -> MarkdownIt:
    parser = _stock(always_match=always_match)
    parser.inline.ruler.at(
        "footnote_ref", partial(_bracket_free_reference, always_match=always_match)
    )
    return parser


def _parse(
    parser: MarkdownIt, source: str
) -> tuple[list[MutableMapping[str, Any]], str]:
    env: dict[str, Any] = {}
    tokens = [token.as_dict() for token in parser.parse(source, env)]
    return tokens, repr(env)


def _references(parser: MarkdownIt, source: str) -> list[str]:
    """Return the label of each reference, or ``^[]`` for an inline note."""
    return [
        child.meta.get("label", "^[]")
        for token in parser.parse(source)
        for child in token.children or []
        if child.type == "footnote_ref"
    ]


def _corpus() -> dict[str, str]:
    documents = dict(ORDINARY_FOOTNOTE_DOCUMENTS)
    documents.update(
        (f"after:{name}", f"Text[^note].\n\n[^note]: Note.\n{block}")
        for name, (block, _) in BLOCKS_AFTER_FOOTNOTE.items()
    )
    documents.update(
        (f"inside:{name}", block_inside_footnote(*parts))
        for name, parts in BLOCKS_INSIDE_FOOTNOTE.items()
    )
    documents.update(
        (f"lazy:{name}", lazy_definition_document(form))
        for name, form in LAZY_DEFINITION_CYCLES.items()
    )
    documents.update(
        (f"bypass:{name}", source) for name, source in NESTED_REFERENCE_BYPASSES.items()
    )
    for root in ("docs", "tests/corpus", "examples"):
        for path in sorted((_REPOSITORY / root).rglob("*.md")):
            text = path.read_text(encoding="utf-8")
            if "[^" in text:
                documents[str(path.relative_to(_REPOSITORY))] = text
    return documents


_CORPUS = _corpus()


def test_corpus_holds_repository_footnote_documents() -> None:
    assert "tests/corpus/markdown-structures/document.md" in _CORPUS
    assert "docs/api-guide.md" in _CORPUS
    assert any(_references(_stock(), source) for source in _CORPUS.values())


@pytest.mark.parametrize("always_match", [False, True])
@pytest.mark.parametrize("name", sorted(_CORPUS))
def test_linear_rule_reads_ordinary_documents_like_mdit_py_plugins(
    name: str, always_match: bool
) -> None:
    source = _CORPUS[name]
    stock = _stock(always_match=always_match)
    linear = _linear(always_match=always_match)
    assert _parse(linear, source) == _parse(stock, source)


@pytest.mark.parametrize("always_match", [False, True])
def test_linear_rule_matches_the_bracket_free_oracle_on_seeded_fuzz(
    always_match: bool,
) -> None:
    generator = random.Random(225)  # noqa: S311 - reproducible fuzz input
    linear = _linear(always_match=always_match)
    oracle = _oracle(always_match=always_match)
    stock = _stock(always_match=always_match)
    differences = 0
    for _ in range(4_000):
        body = "".join(generator.choices(_FUZZ_FRAGMENTS, k=generator.randint(1, 24)))
        source = (_FUZZ_DEFINITIONS if generator.random() < 0.7 else "") + body
        expected = _parse(oracle, source)
        assert _parse(linear, source) == expected, repr(source)
        differences += expected != _parse(stock, source)
    # The fuzz reaches the labels where the rule deliberately differs.
    assert differences


@pytest.mark.parametrize(
    ("source", "labels"),
    [
        ("a[^1]\n\n[^1]: x\n", ["1"]),
        ("a[^x\\[y]\n\n[^x\\[y]: n\n", ["x\\[y"]),
        ("a[^x\\\\\\[y]\n\n[^x\\\\\\[y]: n\n", ["x\\\\\\[y"]),
        ("a[^x\\]\n\n[^x\\]: n\n", ["x\\"]),
        ("a[^x[^y]]\n\n[^y]: n\n", ["y"]),
        # The last "^[^y]" is an inline note, as in mdit-py-plugins and Pandoc.
        ("a[^[^[^y]\n\n[^y]: n\n", ["^[]"]),
        ("a[^\\[^\\[^y]\n\n[^\\[^\\[^y]: n\n", ["\\[^\\[^y"]),
        # Pandoc reads no reference here; mdit-py-plugins read one.
        ("a[^x[y]\n\n[^x[y]: n\n", []),
        ("a[^x\\\\[y]\n\n[^x\\\\[y]: n\n", []),
        ("a[^x[y z]\n\n[^x[y]: n\n", []),
        ("a[^]\n\n[^1]: n\n", []),
        ("a[^1\n\n[^1]: n\n", []),
    ],
)
def test_linear_rule_stops_only_at_an_unescaped_bracket(
    source: str, labels: list[str]
) -> None:
    assert _references(_linear(), source) == labels


@pytest.mark.parametrize(
    ("name", "case"), list(BRACKET_LABEL_NOTES.items()), ids=list(BRACKET_LABEL_NOTES)
)
def test_linear_rule_reads_as_many_bracket_labels_as_pandoc(
    name: str, case: tuple[str, int]
) -> None:
    # tests/integration/document_engines/test_footnote_reference_rule.py checks
    # each note count against Pandoc itself.
    source, notes = case
    assert len(_references(_linear(), source)) == notes, name


def test_silent_scan_reports_a_match_without_tokens() -> None:
    parser = _linear()
    env: dict[str, Any] = {"footnotes": {"refs": {":1": -1}, "list": {}}}
    state = StateInline("[^1] tail", parser, env, [])
    assert footnote_ref_linear(state, True)
    assert state.pos == len("[^1]")
    assert state.tokens == []
    assert env["footnotes"]["list"] == {}
    state.pos = 1
    assert not footnote_ref_linear(state, True)


def _module_parsers() -> list[tuple[str, MarkdownIt]]:
    parsers = []
    for module in pkgutil.walk_packages(markweave.__path__, "markweave."):
        if ".migrations" in module.name:
            continue
        namespace = vars(importlib.import_module(module.name))
        parsers.extend(
            (f"{module.name}.{name}", value)
            for name, value in namespace.items()
            if isinstance(value, MarkdownIt)
        )
    return parsers


def _reference_rules(parser: MarkdownIt) -> list[Callable[..., bool]]:
    return [
        getattr(rule, "func", rule)
        for rule in parser.inline.ruler.getRules("")
        if getattr(rule, "func", rule) in (footnote_ref, footnote_ref_linear)
    ]


def test_every_module_parser_uses_the_linear_reference_rule() -> None:
    parsers = dict(_module_parsers())
    footnote_parsers = {
        "markweave.conversion.image_references.MARKDOWN",
        "markweave.conversion.image_references.METADATA_MARKDOWN",
        "markweave.conversion.html_policy._SOURCE",
        "markweave.conversion.html_policy._SCALAR",
        "markweave.conversion.mermaid._MARKDOWN",
    }
    assert footnote_parsers <= set(parsers)
    for name, parser in parsers.items():
        # Other modules may re-export these parsers under another name.
        assert _reference_rules(parser) in ([], [footnote_ref_linear]), name
    for name in footnote_parsers:
        assert _reference_rules(parsers[name]) == [footnote_ref_linear], name


def _parse_seconds(parser: MarkdownIt, source: str) -> float:
    best = float("inf")
    for _ in range(3):
        started = process_time()
        parser.parse(source)
        best = min(best, process_time() - started)
    return best


@pytest.mark.parametrize("definition", [True, False], ids=["defined", "undefined"])
@pytest.mark.parametrize(
    "unit", REFERENCE_RUN_UNITS.values(), ids=list(REFERENCE_RUN_UNITS)
)
def test_linear_rule_parses_reference_runs_in_linear_time(
    unit: str, definition: bool
) -> None:
    parser = _linear()
    # Small sizes keep a reintroduced quadratic rule to seconds, not minutes.
    small = _parse_seconds(parser, reference_run(unit, 4_000, definition=definition))
    large = _parse_seconds(parser, reference_run(unit, 16_000, definition=definition))
    # Four times the input; mdit-py-plugins' rule took about fifteen times longer.
    assert large < max(small, 0.005) * 8


# Each case runs in one child process that the test can stop: a reintroduced
# quadratic rule must fail at the deadline, not hang the session.
_TIMING_SCRIPT = """
import json, sys, time
from contextlib import suppress
from markweave.conversion import html_policy, image_references, mermaid
from markweave.conversion.errors import ConversionError
from markweave.conversion.validation import validate_markdown

def guarded(function):
    def run(source):
        with suppress(ConversionError):
            function(source)
    return run

entries = {
    "validate_markdown": guarded(validate_markdown),
    "sanitize_html": guarded(html_policy.sanitize_html),
    "image_destinations": image_references.image_destinations,
    "METADATA_MARKDOWN": image_references.METADATA_MARKDOWN.parse,
    "mermaid": mermaid._MARKDOWN.parse,
}
for case, entry, source in json.load(sys.stdin):
    print(case, flush=True)
    started = time.perf_counter()
    entries[entry](source)
    print(case, time.perf_counter() - started, flush=True)
"""
_TIMING_DEADLINE_SECONDS = 150
# mdit-py-plugins' rule needed about a minute for the large validation input.
_SMALL_BYTES, _LARGE_BYTES = 8_000, 32_000
_LARGE_BOUND_SECONDS = 10.0
_ENTRY_POINTS = (
    "validate_markdown",
    "sanitize_html",
    "image_destinations",
    "METADATA_MARKDOWN",
    "mermaid",
)


def _timing_cases() -> list[tuple[str, str, str]]:
    cases = []
    for entry in _ENTRY_POINTS:
        units = REFERENCE_RUN_UNITS if entry == "validate_markdown" else {"caret-run"}
        for unit in units:
            for definition in (True, False):
                for size in (_SMALL_BYTES, _LARGE_BYTES):
                    source = reference_run(
                        REFERENCE_RUN_UNITS[unit], size, definition=definition
                    )
                    cases.append((f"{entry}:{unit}:{definition}:{size}", entry, source))
    return cases


@pytest.fixture(scope="module")
def run_seconds() -> dict[str, float]:
    try:
        result = subprocess.run(
            (sys.executable, "-I", "-c", _TIMING_SCRIPT),
            input=json.dumps(_timing_cases()),
            capture_output=True,
            check=False,
            text=True,
            timeout=_TIMING_DEADLINE_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        output = error.stdout or b""
        text = output.decode() if isinstance(output, bytes) else output
        # A line holding only a case name started without finishing.
        started = [line for line in text.splitlines() if len(line.split()) == 1]
        pytest.fail(f"reference runs did not finish; last started: {started[-1:]}")
    assert result.returncode == 0, result.stderr
    measured = (line.split() for line in result.stdout.splitlines())
    return {fields[0]: float(fields[1]) for fields in measured if len(fields) == 2}


@pytest.mark.slow
@pytest.mark.parametrize(
    "case",
    sorted({case.rsplit(":", 1)[0] for case, _, _ in _timing_cases()}),
)
def test_reference_runs_finish_in_linear_time(
    run_seconds: dict[str, float], case: str
) -> None:
    small = run_seconds[f"{case}:{_SMALL_BYTES}"]
    large = run_seconds[f"{case}:{_LARGE_BYTES}"]
    assert large < _LARGE_BOUND_SECONDS
    # Four times the input; mdit-py-plugins' rule took about sixteen times longer.
    assert large < small * 8 + 0.5
