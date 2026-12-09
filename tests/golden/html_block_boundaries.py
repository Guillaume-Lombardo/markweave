"""Corpus and Word assertions shared by the engine and service tests."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring

_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_CORPUS = Path(__file__).parents[1] / "corpus" / "html-policy" / "block-boundaries"


@dataclass(frozen=True)
class BoundaryCase:
    name: str
    markdown_it: str
    pandoc: str
    raw_node: str
    text: tuple[str, ...]
    plain: bool = False
    part: str = "document"

    def source(self) -> str:
        return (_CORPUS / f"{self.name}.md").read_text(encoding="utf-8")

    def unsafe_source(self) -> tuple[str, int, int]:
        """Place an active attribute on the tag that exercises the boundary."""
        source = self.source()
        tag = (
            self.text[0]
            if self.plain
            else "<div>"
            if self.raw_node == "RawBlock"
            else "<b>"
        )
        offset = source.rindex(tag)
        line = source.count("\n", 0, offset) + 1
        column = offset - source.rfind("\n", 0, offset)
        closing_angle = offset + len(tag) - 1
        return (
            source[:closing_angle] + " onclick=sample" + source[closing_angle:],
            line,
            column,
        )


BOUNDARY_CASES = (
    BoundaryCase(
        "spaced-bullet",
        "code_block",
        "BulletList",
        "RawInline",
        ("Spaced bullet continuation",),
    ),
    BoundaryCase(
        "quoted-spaced-bullet",
        "code_block",
        "BulletList",
        "RawInline",
        ("Quoted bullet continuation",),
    ),
    BoundaryCase(
        "footnote-after-quote",
        "code_inline",
        "Note",
        "RawInline",
        ("Note after quotation",),
        part="footnotes",
    ),
    BoundaryCase(
        "footnote-space-label",
        "code_block",
        "Note",
        "RawInline",
        ("Note with a spaced label",),
        part="footnotes",
    ),
    BoundaryCase(
        "lazy-type-six",
        "html_block",
        "RawBlock",
        "RawBlock",
        ("Outdented container content",),
    ),
    BoundaryCase(
        "lazy-type-seven",
        "code_inline",
        "RawBlock",
        "RawBlock",
        ("<sample>",),
        plain=True,
    ),
    BoundaryCase(
        "lazy-type-seven-in-list",
        "code_inline",
        "RawBlock",
        "RawBlock",
        ("<list-sample>",),
        plain=True,
    ),
    BoundaryCase(
        "roman-list",
        "code_block",
        "OrderedList",
        "RawInline",
        ("Roman numeral continuation",),
    ),
    BoundaryCase(
        "parenthesized-list",
        "code_block",
        "OrderedList",
        "RawInline",
        ("Parenthesized list continuation",),
    ),
    BoundaryCase(
        "unicode-list",
        "code_block",
        "OrderedList",
        "RawInline",
        ("Greek marker continuation", "Accented marker continuation"),
    ),
    BoundaryCase(
        "definition-list",
        "code_block",
        "DefinitionList",
        "RawInline",
        ("Term in a definition list", "Definition list continuation"),
    ),
    # A line left of a list item and indented as code for the item's parent
    # cannot start a block. Pandoc continues the item's paragraph lazily (T231).
    BoundaryCase(
        "lazy-quote-after-bullet",
        "code_block",
        "BulletList",
        "RawInline",
        ("Lazy quote after a bullet item",),
    ),
    BoundaryCase(
        "lazy-quote-after-number",
        "code_block",
        "OrderedList",
        "RawInline",
        ("Lazy quote after a numbered item",),
    ),
    BoundaryCase(
        "lazy-quote-after-roman",
        "html_inline",
        "OrderedList",
        "RawInline",
        ("Lazy quote after a roman item",),
    ),
    BoundaryCase(
        "lazy-tag-after-item",
        "html_inline",
        "OrderedList",
        "RawInline",
        ("<item-sample>",),
        plain=True,
    ),
    # An outer quote's lazy line also continues the nested quote's paragraph.
    BoundaryCase(
        "lazy-nested-quote",
        "code_block",
        "BlockQuote",
        "RawInline",
        ("Lazy list marker in a nested quotation",),
    ),
)


# Review shapes that Pandoc reads as lazy paragraph continuations (T231).
LAZY_CONTINUATIONS = (
    ("   ii. x\n\t> <b>x</b>\n", "   ii. x\n\t> [x]{.markweave-html-strong}\n"),
    ("   1. x\n\t> <b>x</b>\n", "   1. x\n\t> [x]{.markweave-html-strong}\n"),
    ("   - x\n\t> <b>x</b>\n", "   - x\n\t> [x]{.markweave-html-strong}\n"),
    ("   - x\n\t> - <div>\n", "   - x\n\t> - \n"),
    ("\t1. * * *\n  2. ?>\n\t</pre>\n", "\t1. * * *\n  2. ?>\n\t&lt;/pre>\n"),
    (
        "IV) a\n   ii. <pre>\n \t> - <pre>\n",
        "IV) a\n   ii. &lt;pre>\n \t> - &lt;pre>\n",
    ),
    (
        "  ~ ===\n > > ===\n     IV) <span>z</span>\n      ii. <b>x</b>\n",
        "  ~ ===\n > > ===\n     IV) z\n      ii. [x]{.markweave-html-strong}\n",
    ),
    (
        "> > a\n    - <b>x</b>\n    # <i>y</i>\n",
        "> > a\n    - [x]{.markweave-html-strong}\n    # [y]{.markweave-html-emphasis}\n",
    ),
)


def assert_boundary_docx(content: bytes, cases: tuple[BoundaryCase, ...]) -> None:
    with ZipFile(BytesIO(content)) as archive:
        assert not any(name.endswith((".html", ".htm")) for name in archive.namelist())
        roots = {
            part: fromstring(archive.read(f"word/{part}.xml"))
            for part in {case.part for case in cases}
        }
    for case in cases:
        root = roots[case.part]
        assert root.find(f".//{_WORD}altChunk") is None
        for phrase in case.text:
            assert any(
                run.findtext(_WORD + "t") == phrase
                and (case.plain or run.find(f"{_WORD}rPr/{_WORD}b") is not None)
                for run in root.iter(_WORD + "r")
            ), (case.name, phrase)
