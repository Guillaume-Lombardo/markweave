"""Shared Markdown inputs for the footnote expansion and Pandoc heap tests (T210)."""

# The final-image E2E deployment admits sources up to this many bytes: four
# times its 2,000,000-byte standard decompressed limit.
E2E_FOOTNOTE_EXPANSION_MAX_BYTES = 8_000_000

# Blocks that interrupt a note with no intervening blank line. The second
# element is the sequence of top-level Pandoc blocks after the first paragraph.
BLOCKS_AFTER_FOOTNOTE = {
    "atx-heading": ("   ## Heading[^note]\n", ["Header"]),
    "backtick-fence": (
        "```text\nLiteral [^note]\n```\nAfter[^note]\n",
        ["CodeBlock", "Para"],
    ),
    "tilde-fence": ("~~~\nLiteral [^note]\n~~~\nAfter[^note]\n", ["CodeBlock", "Para"]),
    "bullet-list": ("- Item[^note]\n", ["BulletList"]),
    "ordered-list": ("2) Item[^note]\n", ["OrderedList"]),
    "blockquote": ("> Quote[^note]\n", ["BlockQuote"]),
}


def repeated_long_note() -> str:
    """Return about 71 KB whose 100 references to one 70 KB note fit the E2E budget.

    The copies add about 6.9 MB, so validation accepts the document, but Pandoc
    3.10.2 needs about 1.15 GB of heap to write it as DOCX.
    """

    words = " ".join(f"word{index % 97}" for index in range(10_000))
    references = "".join(f"Paragraph {index}[^long].\n\n" for index in range(100))
    return f"# Repeated notes\n\n{references}[^long]: {words}\n"


# Review R1 reproducers. Each hid a nested reference from the first scanner,
# which then let Pandoc exhaust its heap. Validation must neutralize each one.
NESTED_REFERENCE_BYPASSES = {
    "list-items": "a[^1]\n\n[^1]: - `\n    - b[^1] `\n",
    "heading-then-paragraph": "a[^1]\n\n[^1]: # x `\n    b[^1] `\n",
    "setext-heading": "a[^1]\n\n[^1]: x `\n    ===\n    b[^1] `\n",
    "indented-code-then-paragraph": (
        "a[^1]\n\n[^1]: x\n\n            code `\n    b[^1] `\n"
    ),
    "pipe-table-cells": (
        "a[^1]\n\n[^1]: x\n\n    | `a | [^1] | b` |\n    |---|---|---|\n"
        "    | 1 | 2 | 3 |\n"
    ),
    "autolink": "a[^1]\n\n[^1]: <http://x/`> b[^1] `\n",
    "html-tag": 'a[^1]\n\n[^1]: <span title="`"> b[^1] `\n',
    "fence-in-html-block": "a[^1]\n\n<div>\n```\n</div>\n\n[^1]: b[^1]\n",
}

# YAML metadata scalars are parsed as Markdown with their own footnote scope.
METADATA_CYCLES = {
    "quoted-scalar": '---\nabstract: "a[^1]\\n\\n[^1]: b[^1]"\n---\n\nBody\n',
    "flow-sequence": '---\nabstract: [ "a[^1]\\n\\n[^1]: b[^1]" ]\n---\n\nBody\n',
}


def code_span_reference_bomb(references: int = 20_000) -> str:
    """Return list items whose backticks once hid every reference from the budget."""

    note = "Repeated note text. " * 500
    return "- `\n" + "- [^1]\n" * references + f"- `\n\n[^1]: {note}\n"


# Review R2 reproducers. Pandoc drops one leading U+FEFF; markdown-it and the
# scanner dropped none, so a BOM hid the first definition or the front matter.
BOM = "﻿"
BOM_NESTED_CYCLE = b"\xef\xbb\xbf\xef\xbb\xbf[^1]: b[^1]\n\na[^1]\n"
BOM_METADATA_CYCLE = BOM + '---\nabstract: "a[^1]\\n\\n[^1]: b[^1]"\n---\n\nBody\n'


def bom_expansion_bomb(references: int = 20_000) -> str:
    """Return a note bomb whose definition once hid behind a leading BOM."""

    note = "Repeated note text. " * 500
    return f"{BOM}[^1]: {note}\n\na" + "[^1]" * references + "\n"


def aliased_metadata_notes(aliases: int = 200) -> str:
    """Return front matter whose aliases make Pandoc copy one note many times."""

    note = "x" * 10_000
    scalar = "[^1]" * 100 + f"\\n\\n[^1]: {note}"
    references = ", ".join(["*a"] * aliases)
    return f'---\nx: &a "{scalar}"\ny: [{references}]\n---\n\nBody\n'


def nested_metadata_aliases(levels: int = 5, width: int = 10) -> str:
    """Return front matter that grows exponentially through nested aliases."""

    lines = [f"l0: &l0 {'v' * 200}"]
    for level in range(1, levels + 1):
        items = ", ".join([f"*l{level - 1}"] * width)
        lines.append(f"l{level}: &l{level} [{items}]")
    return "---\n" + "\n".join(lines) + "\n---\n\nBody\n"


# Review R3 reproducers. markdown-it ends front matter at an indented
# delimiter, while Pandoc keeps reading YAML up to a column-0 one.
INDENTED_CLOSE_PREFIX = "---\na: |\n  x\n  ---\n"
INDENTED_CLOSE_CYCLE = (
    INDENTED_CLOSE_PREFIX + 'abstract: "a[^1]\\n\\n[^1]: b[^1]"\n---\n\nBody\n'
)


def indented_close_aliases(levels: int = 5) -> str:
    """Return nested aliases that only Pandoc reads as metadata."""

    aliases = nested_metadata_aliases(levels).removeprefix("---\n")
    return INDENTED_CLOSE_PREFIX + aliases
