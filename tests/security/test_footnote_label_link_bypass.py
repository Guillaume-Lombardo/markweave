"""Security regressions for links hidden in footnote labels (T225 review R1).

mdit-py-plugins' footnote reference rule read an unescaped ``[`` inside a
label. With a definition such as ``[^a[x]: n``, the reference ``[^a[x](url)``
swallowed the link or image opener, so validation accepted any destination.
Pandoc reads no such definition and renders the link or image. The linear rule
ends a label at an unescaped ``[``, so validation applies the link and image
policy as it does to ``[x](url)``.

``tests/integration/document_engines/test_footnote_reference_rule.py`` shows
under a 200 MiB heap cap that Pandoc reads each link or image.
"""

from __future__ import annotations

import pytest

from markweave.conversion.errors import ConversionError
from markweave.conversion.image_references import image_destinations
from markweave.conversion.validation import validate_markdown
from tests.footnote_corpus import HIDDEN_LINK_LABELS

pytestmark = [pytest.mark.unit]

_REFUSED = {
    "javascript-link": ("markdown_link", (3, 9)),
    "file-url-link": ("markdown_link", (3, 6)),
    "absolute-image": ("markdown_image", (3, 9)),
    "escaping-image": ("markdown_image", (3, 9)),
}
_REWRITTEN = {
    "relative-file-link": "file_link_removed at 3:6: File link rendered as text.",
    "remote-image": (
        "remote_image_omitted at 3:9: Remote image replaced with its description."
    ),
}


def test_every_hidden_link_shape_has_an_expectation() -> None:
    assert set(HIDDEN_LINK_LABELS) == set(_REFUSED) | set(_REWRITTEN)


@pytest.mark.parametrize("name", sorted(_REFUSED))
def test_a_footnote_label_cannot_hide_a_refused_destination(name: str) -> None:
    source, _, _ = HIDDEN_LINK_LABELS[name]
    category, location = _REFUSED[name]
    with pytest.raises(ConversionError) as raised:
        validate_markdown(source)
    assert raised.value.category == category
    assert raised.value.location == location


@pytest.mark.parametrize("name", sorted(_REWRITTEN))
def test_a_footnote_label_cannot_hide_a_rewritten_destination(name: str) -> None:
    source, _, target = HIDDEN_LINK_LABELS[name]
    approved = validate_markdown(source)
    assert approved.warnings == (_REWRITTEN[name],)
    assert f"]({target})" not in approved.text


@pytest.mark.parametrize(
    "name", [name for name, case in HIDDEN_LINK_LABELS.items() if case[1] == "Image"]
)
def test_image_references_see_an_image_after_a_bracketed_label(name: str) -> None:
    source, _, target = HIDDEN_LINK_LABELS[name]
    assert image_destinations(source) == (target,)
