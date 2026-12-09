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
    # Boundaries: empty items, three-space indentation and longer fences.
    "empty-bullet-item": ("-\n  Item[^note]\n", ["BulletList"]),
    "empty-ordered-item": ("1.\n   Item[^note]\n", ["OrderedList"]),
    "nine-digit-ordered-list": ("123456789. Item[^note]\n", ["OrderedList"]),
    "indented-backtick-fence": (
        "   ```\nLiteral [^note]\n```\nAfter[^note]\n",
        ["CodeBlock", "Para"],
    ),
    "indented-tilde-fence": (
        "   ~~~\nLiteral [^note]\n~~~\nAfter[^note]\n",
        ["CodeBlock", "Para"],
    ),
    "long-backtick-fence": (
        "````\nLiteral [^note]\n````\nAfter[^note]\n",
        ["CodeBlock", "Para"],
    ),
    "long-tilde-fence": (
        "~~~~\nLiteral [^note]\n~~~~\nAfter[^note]\n",
        ["CodeBlock", "Para"],
    ),
    "indented-bullet-list": ("   - Item[^note]\n", ["BulletList"]),
    "indented-ordered-list": ("   2) Item[^note]\n", ["OrderedList"]),
    "indented-blockquote": ("   > Quote[^note]\n", ["BlockQuote"]),
}

# Lines that Pandoc keeps inside the open note. A reference at their end is
# nested, so validation must escape it. Each entry is a definition prefix and
# the continuation lines that follow the definition.
BLOCKS_INSIDE_FOOTNOTE = {
    "heading-lookalike": ("[^outer]:", "#Missing space"),
    "long-heading-marker": ("[^outer]:", "####### Too many hashes"),
    "invalid-backtick-fence": ("[^outer]:", "```bad`info"),
    "tab-indentation": ("[^outer]:", "   \t- Indented item"),
    "space-indentation": ("[^outer]:", "    > Indented quote"),
    "quoted-continuation": ("> [^outer]:", ">     # Quoted heading"),
    "list-continuation": ("- [^outer]:", "      ~~~\n      In code"),
    # Boundaries: four columns of indentation and ten-digit ordered markers.
    "four-space-heading": ("[^outer]:", "    ## Heading"),
    "four-space-backtick-fence": ("[^outer]:", "    ```"),
    "four-space-tilde-fence": ("[^outer]:", "    ~~~"),
    "four-space-bullet-list": ("[^outer]:", "    - Item"),
    "four-space-ordered-list": ("[^outer]:", "    2) Item"),
    "ten-digit-ordered-marker": ("[^outer]:", "1234567890. Item"),
    "ten-digit-paren-marker": ("[^outer]:", "1234567890) Item"),
}


def block_inside_footnote(definition: str, continuation: str) -> str:
    """Return a note whose continuation ends with a nested ``[^other]``."""

    return (
        "Text[^outer].\n\n[^other]: Other note.\n\n"
        f"{definition} Note.\n{continuation}[^other]\n"
    )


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


# T223 security review R1 reproducers. A definition-shaped line indented four
# or more columns directly after a text line may continue that paragraph
# lazily. Pandoc then reads its label as a live reference, and each form once
# let a note reference itself. ``lazy_definition_document`` adds the reference.
LAZY_DEFINITION_CYCLES = {
    "after-quoted-note": "> [^a]: x\n    [^a]: y",
    "tab-after-quoted-note": "> [^a]: x\n\t[^a]: y",
    "after-quoted-continuation": "> [^a]: x\n> more\n    [^a]: y",
    "after-nested-quote": "> > [^a]: x\n    [^a]: y",
    "list-marker": "> [^a]: x\n    - [^a]: y",
    "quote-marker": "> [^a]: x\n    > [^a]: y",
    "empty-definition": "> [^a]: x\n    [^a]:",
    "wide-ordered-item": "123456789. [^a]: x\n    [^a]: y",
    "quote-inside-note": "[^a]: x\n\n    > q\n        [^a]: y",
    "quoted-indented": "> [^a]: x\n>     [^a]: y",
    "indented-after-note": "[^a]: x\n    [^a]: y",
    # T223 security review R2: a ">" indented four or more columns is
    # paragraph text, so the line holding it is not blank.
    "indented-gt-line": "> [^a]: x\n    >\n    [^a]: y",
    "tab-gt-line": "> [^a]: x\n\t>\n\t[^a]: y",
    "indented-double-gt-line": "> [^a]: x\n    >>\n    [^a]: y",
    "gt-line-after-nested-quote": "> > [^a]: x\n    >\n    [^a]: y",
    "gt-line-in-wide-ordered-item": "123456789. [^a]: x\n    >\n    [^a]: y",
}
# Pandoc 3.10.2 reads the last line of these forms as a definition, not as
# text. Escaping its label there is a deliberate, safe over-approximation.
LAZY_DEFINITION_OVER_MATCHES = frozenset({"quoted-indented", "indented-after-note"})


# Indented definitions that no text line can continue lazily. Pandoc reads
# each "[^2]:" as a definition, and the scanner must keep it one.
INDENTED_DEFINITIONS = {
    "after-blank": "a[^2]\n\n[^1]: x\n\n    [^2]: b[^2]\n",
    "after-quoted-blank": "a[^2]\n\n> - x\n>\n>     [^2]: b[^2]\n",
    "three-columns": "a[^2]\n\nx\n  [^2]: b[^2]\n",
    # An ordered list starting at 1 interrupts the paragraph, even as "01.".
    "ordered-one-after-text": "a[^2]\n\nx\n01. [^2]: b[^2]\n",
}


def lazy_definition_document(form: str, label: str = "a") -> str:
    """Return a top-level reference to ``[^a]`` and a lazy-definition form.

    With ``label`` other than ``a``, the lazy line names that label instead,
    which removes the cycle so Pandoc can show how it reads the line.
    """

    references = "[^a]" if label == "a" else f"[^a] [^{label}]"
    head, _, tail = form.rpartition("[^a]")
    return f"Text {references}\n\n{head}[^{label}]{tail}\n"


# T223 security review R2: an indented ">" line inside a quoted note is text,
# so it cannot end the note before an unindented lazy line.
QUOTED_REGION_CYCLES = {
    "indented-gt-line": "> [^a]: Dad\n    >\nx [^a]\n",
    "tab-gt-line": "> [^a]: Dad\n\t>\nx [^a]\n",
    "five-space-gt-line": "> [^a]: Dad\n     >\nx [^a]\n",
    "nbsp-then-lazy-definition": "> [^a]: Dad\n     >>\n\xa0   1.\n\t\t[^a]: y\n",
}

# T223 security review R3: Pandoc reads footnote labels of any length, while
# the scanner once stopped at 999 characters and so saw no definition.
LONG_LABEL_LENGTHS = (1_000, 50_000)


def long_label_cycle(length: int = 1_000) -> str:
    """Return a note whose long label references the note itself."""

    label = "a" * length
    return f"Text [^{label}]\n\n[^{label}]: Dad [^{label}]\n"


def long_label_bomb(length: int = 1_000, references: int = 100) -> str:
    """Return about 200 KB whose long-label references copy a 100 KB note.

    The copies add about 10 MB, above the default 8 MiB budget.
    """

    label = "a" * length
    note = "word " * 20_000
    paragraphs = f"p [^{label}]\n\n" * references
    return f"Start [^{label}]\n\n[^{label}]: {note}\n\n{paragraphs}"


# Paragraphs whose last line Pandoc reads as text with a live "[^a]"
# reference, although it looks like a definition.
LAZY_REFERENCE_PARAGRAPHS = {
    "indented": "p\n    [^a]: y",
    "quoted-indented": "> p\n    [^a]: y",
    # Review R2: an indented ">" line is text, not a blank line.
    "indented-gt-line": "p\n    >\n    [^a]: y",
    # Review R2: only an ordered list starting at 1 interrupts a paragraph.
    "ordered-two": "p\n2. [^a]: y",
    "ordered-zero": "p\n0. [^a]: y",
    "ordered-ten-paren": "p\n10) [^a]: y",
    "listed-ordered-two": "- p\n  2. [^a]: y",
}


def lazy_reference_bomb(
    paragraph: str, references: int = 3_000, note_words: int = 4_000
) -> str:
    """Return a 20 KB note referenced lazily from ``references`` paragraphs.

    Pandoc reads every lazy line as a live reference, copies the note for each
    and exhausts its heap. The scanner once counted none of them.
    """

    note = "word " * note_words
    return f"Start [^a]\n\n[^a]: {note}\n\n" + f"{paragraph}\n\n" * references


def lazy_definition_bomb(quote: str = "", references: int = 3_000) -> str:
    """Return about 65 KB of lazy references that once copied nothing (R1)."""

    return lazy_reference_bomb(f"{quote}p\n    [^a]: y", references)


# Quoted lazy lines open a quoted note region that the next quoted paragraph
# continues, so the scanner escapes every later lazy reference instead of
# counting it. Either way Pandoc copies no note.
QUOTED_LAZY_REFERENCE_PARAGRAPHS = {
    # Review R2: inside a quote, an indented ">" line is text as well.
    "quoted-gt-line": "> p\n>     >\n>     [^a]: y",
    "quoted-ordered-two": "> p\n> 2. [^a]: y",
}


# T225: markdown-it's footnote reference rule once scanned past "[" to the next
# "]", space or line feed, so each "[^" of a space-free run rescanned the rest
# of the run. Each unit repeats into a run; the definition enables the rule.
REFERENCE_RUN_UNITS = {
    "caret-run": "[^",
    "label-run": "[^a",
    "inline-note-run": "^[",
    "escaped-bracket-run": "[^\\[",
    "escaped-start-run": "\\[^",
    "escaped-backslash-run": "[^\\\\",
    "closed-run": "[^a[^1]",
}


def reference_run(unit: str, size: int, *, definition: bool = True) -> str:
    """Return about ``size`` bytes of ``unit`` repeated on one line."""

    prefix = "[^1]: x\n\n" if definition else ""
    return prefix + unit * (size // len(unit)) + "\n"


# Ordinary footnote documents. The linear reference rule must read each one
# exactly as mdit-py-plugins does.
ORDINARY_FOOTNOTE_DOCUMENTS = {
    "single": "Text[^1].\n\n[^1]: Note.\n",
    "named": "A claim.[^source] Another.[^note-2]\n\n[^source]: S.\n[^note-2]: N.\n",
    "repeated": "a[^n] b[^n] c[^n]\n\n[^n]: Shared.\n",
    "undefined": "a[^missing] b[^1]\n\n[^1]: x\n",
    "multi-paragraph": (
        "Body[^long].\n\n[^long]: First.\n\n    Second paragraph.\n\n"
        "    ```\n    code\n    ```\n"
    ),
    "in-list": "- item[^1]\n- item two[^2]\n\n[^1]: one\n[^2]: two\n",
    "in-quote": "> quoted[^q]\n\n[^q]: note\n",
    "in-table": "| a | b |\n|---|---|\n| x[^t] | y |\n\n[^t]: cell\n",
    "with-emphasis": "*em[^1]* **strong[^1]**\n\n[^1]: x\n",
    "with-links": "[link](u)[^1] [ref][x] ![img](i.png)[^1]\n\n[^1]: n\n[x]: /y\n",
    "inline-note": "Inline^[an *inline* note] and ref[^1].\n\n[^1]: x\n",
    "nested-reference": "a[^1]\n\n[^1]: b[^2]\n[^2]: c\n",
    "code-span": "`[^1]` and [^1]\n\n[^1]: x\n",
    "escaped": "\\[^1] and [^1\\] and [^a\\_b]\n\n[^1]: x\n[^a\\_b]: y\n",
    "escaped-close": "a[^x\\]\n\n[^x\\]: kept as mdit-py-plugins reads it\n",
    "punctuation-labels": "a[^a.b] b[^a:b] c[^é] d[^1-2]\n\n"
    "[^a.b]: 1\n[^a:b]: 2\n[^é]: 3\n[^1-2]: 4\n",
    "adjacent": "a[^1][^2][^1]\n\n[^1]: x\n[^2]: y\n",
    "bracket-after": "a[^1][x] b[^1](u) c[^1]]\n\n[^1]: n\n[x]: /u\n",
    "caret-before": "a^[^1] b[[^1]] c[^^1]\n\n[^1]: n\n[^^1]: m\n",
    "empty-and-space": "a[^] b[^ 1] c[^1 ]\n\n[^1]: n\n",
    "html": "<span>a[^1]</span> <b>[^1]</b>\n\n[^1]: n\n",
    "math": "$a[^1]$ and $$b[^1]$$ and c[^1]\n\n[^1]: n\n",
    "crlf": "a[^1]\r\nb[^1]\r\n\r\n[^1]: n\r\n",
    "no-definition": "a[^1] b[^x]\n",
}

# Labels holding a bracket, with the number of notes Pandoc 3.10.2 reads.
# Pandoc never reads an unescaped "[" inside a label; mdit-py-plugins did.
BRACKET_LABEL_NOTES = {
    "escaped-open": ("a[^x\\[y]\n\n[^x\\[y]: n\n", 1),
    "unescaped-open": ("a[^x[y]\n\n[^x[y]: n\n", 0),
    "escaped-backslash-open": ("a[^x\\\\[y]\n\n[^x\\\\[y]: n\n", 0),
    "escaped-backslash-escaped-open": ("a[^x\\\\\\[y]\n\n[^x\\\\\\[y]: n\n", 1),
    "nested": ("a[^x[^y]]\n\n[^y]: n\n", 1),
    "run": ("a[^[^[^y]\n\n[^y]: n\n", 1),
    "escaped-run": ("a[^\\[^\\[^y]\n\n[^\\[^\\[^y]: n\n", 1),
    "trailing-open": ("a[^y][\n\n[^y]: n\n", 1),
    "caret-bracket": ("a^[^y]\n\n[^y]: n\n", 1),
}

# T225 review R1: mdit-py-plugins read an unescaped "[" inside a label, so a
# definition such as "[^a[x]:" let a matching reference swallow a link or
# image opener. Validation then never saw the destination, while Pandoc reads
# no such definition and renders the link or image. Each entry holds the
# source, the Pandoc element, and its target.
HIDDEN_LINK_LABELS = {
    "javascript-link": (
        "[^a[x]: n\n\nText [^a[x](javascript:alert(1)) end\n",
        "Link",
        "javascript:alert(1)",
    ),
    "file-url-link": (
        "[^a[x]: n\n\nT [^a[x](file:///etc/passwd)\n",
        "Link",
        "file:///etc/passwd",
    ),
    "relative-file-link": (
        "[^a[x]: n\n\nT [^a[x](../../secret.png)\n",
        "Link",
        "../../secret.png",
    ),
    "absolute-image": (
        "[^a![x]: n\n\nText [^a![x](/etc/passwd) end\n",
        "Image",
        "/etc/passwd",
    ),
    "escaping-image": (
        "[^a![x]: n\n\nText [^a![x](../../secret.png) end\n",
        "Image",
        "../../secret.png",
    ),
    "remote-image": (
        "[^a![x]: n\n\nText [^a![x](https://example.com/x.png) end\n",
        "Image",
        "https://example.com/x.png",
    ),
}
