"""Security regressions for the nested-footnote scanner bypasses of review R1 (T210).

The Pandoc differential for the same inputs runs under a 200 MiB heap cap in
``tests/integration/document_engines/test_pandoc_memory.py``.
"""

from __future__ import annotations

import pytest

from markweave.conversion.errors import ConversionError
from markweave.conversion.markdown_footnotes import (
    FOOTNOTE_EXPANSION_CATEGORY,
    FOOTNOTE_METADATA_CATEGORY,
    neutralize_nested_footnotes,
)
from markweave.conversion.validation import validate_markdown
from tests.footnote_corpus import (
    METADATA_CYCLES,
    NESTED_REFERENCE_BYPASSES,
    code_span_reference_bomb,
)

pytestmark = pytest.mark.unit
NESTED_WARNING = "A footnote reference inside a footnote was kept as text."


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
