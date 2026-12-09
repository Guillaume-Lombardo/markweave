"""Service-generated parity corpus for Markdown image references.

The service parser in ``markweave.conversion.image_references`` is authoritative.
This module builds the checked-in fixture from it; a Python test requires the file
to match and the browser packager's test consumes the same file. Regenerate with:

    uv run python -m tests.markdown_image_references
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any

from markweave.conversion.errors import ConversionError
from markweave.conversion.html_block_boundaries import fancy_list_marker
from markweave.conversion.image_references import (
    MARKDOWN,
    image_destinations,
    is_remote_destination,
    resolve_local_image_path,
    walk,
)
from markweave.conversion.markdown_html import open_tag_end

SPACE = re.compile(r"\s")
FIXTURE = Path(__file__).parent / "fixtures" / "markdown-image-references.json"
ENTRYPOINT = PurePosixPath("document.md")

MARKDOWN_CASES = (
    # Inline images, titles, and angle-bracket destinations.
    "![a](img/a.png)",
    '![a](<my file.png> "t")',
    "![a](x.png 'title')",
    "![a](x.png (title))",
    "![a]( spaced.png )",
    "![a](\n  next-line.png\n)",
    "![a](\n\nblank.png)",
    "![a](<unterminated.png)",
    "![a](<a\\>b.png>)",
    "![a](open.png 'title)",
    "![a](trailing.png junk)",
    "![a](p(1).png)",
    "![a](p(1.png)",
    "![a [b] c](n.png)",
    "![never closed",
    "![a\n\nb](split.png)",
    "[![a](in.png)](https://example.com)",
    "![x](a.png\x01)",
    "![a](caf\u00e9.png)",
    "line\r\n![a](crlf.png)\r\n",
    # Reference images and definitions, including multiline and container ones.
    "![a][r]\n\n[r]: x.png",
    "![R]\n\n[r]: <y z.png>",
    "![a][]\n\n[a]: c.png",
    "![a][missing]\n",
    "![logo][ref]\n\n[ref]:\n  assets/logo.png\n",
    '![logo][ref]\n\n[ref]:\n  assets/logo.png\n  "Title"\n',
    "![logo][ref]\n\n> [ref]: assets/quoted.png\n",
    "![logo][ref]\n\n- [ref]: assets/listed.png\n",
    "> ![q][ref]\n>\n> [ref]: assets/inner.png\n",
    "![a][R  E F]\n\n[r e f]: spaced-label.png",
    "![a][r]\n\n[r]: first.png\n[r]: second.png",
    "[r]:\n![r]",
    "[r]: <broken\n![r]",
    # Code is never an image.
    "`![a](no.png)`",
    "text ``![x](d.png)`` more",
    "``unclosed ![a](unclosed-code.png)",
    "\\`![a](after-escaped-tick.png)`",
    "```\n![a](no.png)\n```",
    "````md\n```\n![a](no.png)\n````",
    "~~~\n![x](t.png)\n~~~",
    "- item\n  ```\n  ![a](fenced.png)\n  ```\n",
    "    ![a](code.png)",
    "para\n    ![a](lazy.png)",
    "- item\n\n    ![a](list.png)",
    "- list\n\n      ![literal](missing.png)",
    "1. list\n\n       ![literal](numbered-code.png)",
    "- item\n\nback\n\n    ![a](after-list.png)",
    "> quote\n>\n>     ![a](quoted-code.png)",
    # Escapes and entities.
    "\\![a](esc.png)",
    "![a](a\\_b.png)",
    "![a](a\\b.png)",
    "![a](&amp;.png)",
    "![logo](assets/&copy;.png)",
    "![e](&eacute;t&eacute;.png)",
    "![n](&#x41;&#66;.png)",
    "![n](&CounterClockwiseContourIntegral;.png)",
    "![n](&notanentity;.png)",
    "![n](&#0;.png)",
    # Containers, footnotes, raw HTML, links.
    "> ![q](quote.png)",
    "Text[^1]\n\n[^1]: ![f](footnote.png)",
    # A footnote label ends at an unescaped "[" (T225, T230), so a definition
    # such as "[^a![x]:" never hides the image of a matching reference.
    "[^a![x]: n\n\nText [^a![x](hidden-label.png) end\n",
    "[^a[x]: n\n\nT [^a[x](u) ![i](after-label.png)\n",
    "[^a\\[x]: ![d](escaped-definition.png)\n\nText [^a\\[x] ![e](after-escaped.png)\n",
    "a[^x[^y]]\n\n[^y]: ![n](nested-note.png)\n",
    # The last "^[^y]" is an inline note, so no reference keeps the definition.
    "a[^[^[^y]\n\n[^y]: ![n](run-note.png)\n",
    "[^1]: x\n\n" + "[^" * 64 + "![r](after-run.png)\n",
    # An inline note nested in another keeps its own id and image (T232).
    "^[a ^[![j](nested-inline.png)] b]\n",
    "^[a ^[b ^[![j](deep-inline.png)]] ^[![k](sibling-inline.png)] [^1]]\n\n"
    "[^1]: ![d](inline-reference.png)\n",
    # Space-free runs of inline notes (T232).
    "[^1]: x\n\n" + "[x][^" * 64 + "![r](after-inline-run.png)\n",
    "[^1]: x\n\n" + "[^1][^" * 64 + "![r](after-ref-run.png)\n",
    "[^1][x][^" * 64 + "![r](after-undefined-run.png)\n",
    '<img src="html.png">',
    '<p align="center"><img src="assets/logo.png" width=320></p>',
    '<div>\n<img src="assets/a&amp;b.png" alt="Logo">\n</div>',
    "---\nlogo: '<img src=\"cover.png\">'\n---\n\n# Title",
    '--- \n \t \n<img src="after-rule.png">\n\n---\n',
    "---\n\n![a](after-rule.png)\n\n---\n",
    # Not blank for CommonMark, so the block stays YAML for both parsers.
    '---\n\v\ntitle: <img src="meta.png">\n---\n\n![b](body.png)\n',
    '---\n\xa0\ntitle: <img src="meta.png">\n---\n\n![b](body.png)\n',
    'A <img src="visible.png"> and `<img src="example.png">`.',
    '<!-- <img src="hidden.png"> -->\n\n<img src="visible.png">',
    "<script\n![Chart](chart.png)",
    "<script>sample</script>\n\n![Chart](chart.png)",
    "<?php\n![Chart](chart.png)",
    "<!DOCTYPE\n![Chart](chart.png)",
    "<![CDATA[\n![Chart](chart.png)",
    "<?xml?>\n![Chart](chart.png)",
    "[a](<script ![](img.png?v=1)",
    "[a](<!DOCTYPE ![](img.png?v=1)",
    "> <!DOCTYPE\n> ![Chart](chart.png)",
    '- <iframe\n  ![Chart](chart.png) <img src="local.png">',
    "Text\n<script\n\n![Chart](chart.png)",
    "Text `literal\n<script\ncontinued`\n\n![Chart](chart.png)",
    "Text `literal\n<?xml\ncontinued`\n===\n\n![Chart](chart.png)",
    '<img src="ignored.png" class="not-approved">',
    '<img src="ignored.png" width="wide">',
    '<img src="first.png" src="another.png">',
    '<code><img src="literal.png"></code>',
    "`one`<span></span>``two`` ![Flow](flow.png) ```tail```\ncontinued",
    '`one`<span\nclass="hint"></span>``two`` ![Flow](flow.png) ```tail```\ncontinued',
    "Limit <<!-- editor note -->threshold and ![chart](chart.png)",
    "Label <<!-- editor note -->123@example.test> and ![chart](chart.png)",
    "Label <<!-- editor note -->123<!-- contact -->@example.test> and ![chart](chart.png)",
    "Label <123<!-- contact -->@example.test> and ![chart](chart.png)",
    "| Details | Preview |\n| --- | --- |\n"
    '| <span>Size \\| Status</span> | <img src="diagram.png" alt="Width \\| Height"> |',
    '| Formula | Chart |\n| --- | --- |\n| $x<<!-- note -->2$ | <img src="chart.png"> |',
    '| Formula | Chart |\n| --- | --- |\n| $x<<!-- note -->y$ | <img src="chart.png"> |',
    "> <!-- note -->    ![Chart](chart.png)",
    ">   <!-- note -->  ![Chart](chart.png)",
    "- <!-- note -->\t![Chart](chart.png)",
    "<!-- note -->    ![Chart](chart.png)",
    "  <!-- note -->  ![Chart](chart.png)",
    '  <span\n title="note">  ![Chart](chart.png)</span>',
    "-   <!-- note -->  ![Chart](chart.png)",
    '-   <span\n title="note">  ![Chart](chart.png)</span>',
    '<div>\n<!--\n<img src="hidden.png">\n-->\n<img src="visible.png">\n</div>',
    "<div>\n![Logo](logo.png)\n</div>",
    "<div>\n![Logo][logo]\n</div>\n\n[logo]: assets/logo.png",
    "<div>[logo]: assets/logo.png\n</div>\n\n![Logo][logo]",
    'Code example <code> and <img src="visible.png">',
    '<code>example\n\n<img src="visible.png">\n\n</code>',
    '| One | Two |\n| --- | --- |\n| <kbd>one | <img src="visible.png"></kbd> |',
    '<img src="assets/a&ampb&#46png" width="&#50">',
    '<img src="assets/a&#127;b.png">',
    '<code>sample ^[<img src="visible.png"></code>]',
    '<kbd>sample [<img src="visible.png"></kbd>](#anchor)',
    "<details>\n    <summary>![Logo](summary.png)</summary>\n</details>",
    "> <details>\n>     <summary>![Logo](summary.png)</summary>\n> </details>",
    "- <details>\n\t  <summary>![Logo](summary.png)</summary>\n  </details>",
    "> > 1. <details>\n> >   \t <summary>![Logo](summary.png)</summary>\n> >    </details>",
    "-    <details>\n\t\t <summary>![Logo](summary.png)</summary>\n     </details>",
    "-    <details>\n       <summary>![Logo](summary.png)</summary>\n     </details>",
    "-    <details>\n       <!-- note --> <summary>![Logo](summary.png)</summary>\n     </details>",
    "-    <details>\n       <!-- note\n       continued -->\n       <summary>![Logo](summary.png)</summary>\n     </details>",
    "-    <details>\n       <div>\n\t\t <summary>![Logo](summary.png)</summary>\n"
    "       </div>\n     </details>",
    "-    <details>\n       <!-- note\n\n       continued -->\n"
    "         <summary>![Logo](summary.png)</summary>\n     </details>",
    "> -    <details>\n>        <!-- note\n>\n>        continued -->\n"
    ">          <summary>![Logo](summary.png)</summary>\n>      </details>",
    "> - Item\n>   <!-- note\n>\n>   continued --> <summary>![Logo](summary.png)</summary>\n"
    ">\n>       sample()",
    "> - Item\n>   <!-- note\n>\n>   continued --> ![Logo](summary.png)\n"
    ">\n>       sample()",
    "> - <!-- note\n>\n>   continued --> <summary>![Logo](summary.png)</summary>\n"
    ">\n>       sample()",
    "> - Item\n>   <!-- note\n>\n>   - continued --> <summary>![Logo](summary.png)</summary>\n"
    ">\n>       sample()",
    "<details>\n\n    <summary>![Literal](hidden.png)</summary>\n</details>",
    '<code>example <img src="visible.png" title="Example </code> end">',
    'Text ^[<img src="footnote.png">]',
    "<https://example.com/a.png>",
    "![a](https://example.com/remote.png)",
    "| a |\n| - |\n| ![t](table.png) |",
    # Pandoc block boundaries that markdown-it reads differently (T221, T231).
    '- - -\n\n    <img src="spaced-bullet.png">',
    "- - -\n\n    ![a](spaced-bullet-native.png)",
    '> * ***\n>\n>     <img src="quoted-spaced-bullet.png">',
    '> Quotation `\n[^n]: <img src="note-after-quote.png">\ncontinued`\n\nRead[^n].',
    "> Quotation `\n[^n]: ![n](native-note-after-quote.png)\ncontinued`\n\nRead[^n].",
    'Read[^a b].\n\n[^a b]:\n\n    <img src="spaced-label.png">\n',
    '> - Quoted list `\n> <div>\n> <img src="type-six.png">\n> </div>\n> ending`',
    '> Quotation `\n<img src="type-seven.png">\nend`',
    '> - Quoted list `\n> <img src="type-seven-in-list.png">\n> end`',
    'IV) Roman numeral\nV) Following\n\n    <img src="roman.png">',
    "IV) Roman numeral\n\n    ![r](roman-native.png)",
    '(a) Letter\n\n    <img src="parenthesized.png">',
    "\u03b1) Greek\n\n    ![g](greek.png)",
    "A. Ordinary text\n\n    ![c](upper-period-code.png)",
    "Iv) Ordinary text\n\n    ![c](mixed-case-code.png)",
    "\u7532) Ordinary text\n\n    ![c](uncased-code.png)",
    "Title\n---\n\n    ![c](setext-code.png)",
    "> Quote\n---\n\n    ![c](rule-code.png)",
    'Term\n:   Definition\n\n      <img src="definition.png">',
    "Term\n: Narrow\n\n    ![n](narrow.png)\n\n      ![c](narrow-code.png)",
    "Term\n~ Tilde ![t](tilde.png)\n\n# After\n\n    ![c](after-list-code.png)",
    '   ii. x\n\t> <img src="lazy-roman.png">',
    "   - x\n\t> ![l](lazy-bullet.png) <b>x</b>",
    "   1. x\n\t> - ![l](lazy-number.png)",
    '> > a\n    - <img src="lazy-nested-quote.png">',
    '\t1. code\n  2. item\n\t<img src="lazy-tag.png">',
    "   1. x\n  > ![q](interrupting-quote.png)",
    'Term <img src="term.png">\n: Definition <img src="definition-line.png">',
    "Term\n\n:\t![t](tab-definition.png)\n\n\t  ![c](tab-continuation.png)",
    'IV)\t<img src="tab-marker.png">\n\n\t <img src="tab-marker-continuation.png">',
    "(a)\n\n    ![e](empty-item.png)",
    "\u2173) Roman numeral character\n\n    ![n](number-letter.png)",
    "\u2460) Circled digit\n\n    ![n](circled-digit-code.png)",
    "\u01c5) Titlecase letter\n\n    ![n](titlecase-code.png)",
    "\U0001d41a) Mathematical letter\n\n    ![n](astral-letter.png)",
    "B.  Wide padding\n\n     ![b](wide-upper.png)",
    "1. Item\n   ii. Nested roman\n\n       ![n](nested-roman.png)",
    "> Quotation\n<div>\n![d](after-outdented-div.png)\n</div>",
    "Paragraph\n[^a b]: ![s](spaced-definition.png)\n\nRead[^a b].",
    "> > a\n    [^n]: ![n](lazy-note.png)\n\nRead[^n].",
    "> > a\n[^n]: ![n](note-after-nested-quote.png)\n\nRead[^n].",
    # Tags with no-break and ideographic spaces (T197).
    "<span\u00a0title=x>![a](nbsp-inline.png)</span>",
    "<span title=x\u3000y>![a](ideographic-inline.png)</span>",
    '<img\u00a0src="nbsp-tag.png">',
    '<img src="ideographic-tag.png"\u3000width="10">',
    "t <b a=x\u00a0y a=x\u00a0y zz=foo=bar> ![a](after-nbsp.png)",
    "t <b a=x\u3000y a=x\u3000y zz=foo=bar> ![a](after-ideographic.png)",
    "<b a=x\u00a0y\u00a0>\n![a](nbsp-block.png)\n\n![b](after-nbsp-block.png)",
    "<b a=x\u3000y=\n![a](ideographic-paragraph.png)",
    "[<b a=x\u00a0y zz=foo=bar>](u) ![a](nbsp-label.png)",
    "---\nlogo: '<b a=x\u3000y zz=foo=bar> ![m](ideographic-meta.png)'\n---\n",
    # Front matter scalars are validated as Markdown too.
    "---\nimage: ![x](meta.png)\n---\n# t",
    "---\nnested:\n    deep: ![x](deep.png)\n---\n",
    '---\nquoted: "![x](quoted.png)"\nlist:\n  - ![y](item.png)\n---\nbody ![z](body.png)\n',
    "---\nblock: |\n  ![x](block.png)\n---\n",
    "---\nnot: closed\n![x](unclosed-front.png)\n",
    "---\nshared: &a '![s](s.png)'\nagain: *a\nlist: [*a, '![t](t.png)']\n---\n",
    "---\ntagged: !custom '![c](tag.png)'\nplain: '![p](plain.png)'\n---\n",
    "---\ndup: '![a](one.png)'\ndup: '![b](two.png)'\n'![k](key.png)': 1\n---\n",
    "---\na: [\n---\n![x](after-invalid.png)\n",
    # A first list item or block quote never opens front matter (T233).
    "- a--b ![x](list-item.png)\nnext line\n",
    "-\ta--b ![x](tab-item.png)\nnext line\n",
    "- > a--b ![x](quoted-item.png)\nnext line\n",
    "- - a--b ![x](nested-item.png)\nnext line\n",
    "- ---\n  logo: ![x](item-break.png)\n  ---\n",
    # Review round 2: multiline Markdown inside YAML block, folded, quoted, and
    # escaped scalars, next to tags the browser's YAML 1.2 parser rejects.
    "---\nlogo: |\n  ![l][ref]\n\n  [ref]: logo.png\nother: ![t](tag.png)\n---\n",
    "---\nlogo: |\n  ![l][ref]\n\n  [ref]: block-ref.png\n---\n# Title\n",
    "---\nfolded: >\n  ![f](\n  folded.png)\n---\n",
    "---\nsingle: '![s](single.png)'\ndouble: \"![d](\\\n  double.png)\"\n---\n",
    '---\nescaped: "\\x21[e](escaped.png)"\nunicode: "\\u0021[u](unicode.png)"\n---\n',
    "---\nlogo: \"First\\r<img src='summary.png'>\\rThird\"\n---\n",
    "---\nlist:\n  - ![y](tagged-item.png)\n  - '![z](quoted-item.png)'\n---\n",
    "---\nkeep: |+\n  ![k](keep.png)\n\nstrip: >-\n  ![s](strip.png)\n---\n",
)

RESOLUTION_CASES = (
    "assets/a.png",
    "./assets/a.png",
    "assets/../a.png",
    "assets/./b.png",
    "assets//c.png",
    "my%20file.png",
    "100%25.png",
    "caf%C3%A9.png",
    "assets/%C2%A9.png",
    "../a.png",
    "assets/../../a.png",
    "/etc/a.png",
    "a.png?x=1",
    "a.png#frag",
    "a.png?",
    "%2e%2e/a.png",
    "a%2fb.png",
    "a%5Cb.png",
    "a%2520b.png",
    "a%ff.png",
    "1:a.png",
    "x%00.png",
    ".",
    "./",
    "a/..",
    "https://example.com/a.png",
    "//example.com/a.png",
    "data:image/png,x",
    "%2f%2fx",
    "c:/a.png",
    "%252f%252fx",
)


# JavaScript's \s, which the browser's HTML tag matching uses: the ECMAScript
# WhiteSpace and LineTerminator code points. The web parity test compares this
# list with the browser's own \s, and the service side is computed below.
CLIENT_WHITESPACE = tuple(
    map(
        chr,
        (
            *range(0x09, 0x0E),
            0x20,
            0xA0,
            0x1680,
            *range(0x2000, 0x200B),
            0x2028,
            0x2029,
            0x202F,
            0x205F,
            0x3000,
            0xFEFF,
        ),
    )
)

# Known whitespace divergences in HTML tag matching (T216). Python's \s and
# str.isspace, which the service uses, also accept the information separators
# and NEXT LINE; JavaScript's \s also accepts ZERO WIDTH NO-BREAK SPACE. Each
# value names the only side that treats the character as tag whitespace. Both
# directions fail safe: the service stays the authority and validates every
# image it reads. Any other divergence makes the generator fail until it is
# recorded here.
WHITESPACE_DIVERGENCES = {
    "\x1c": "service",
    "\x1d": "service",
    "\x1e": "service",
    "\x1f": "service",
    "\x85": "service",
    chr(0xFEFF): "client",
}

# Markdown whose image destinations depend on the separator, as (template,
# source). Each template's ``{c}`` is replaced by the divergent character.
DIVERGENCE_CASES = (
    ('<img{c}src="{source}">', "separated-tag.png"),
    ('<img src="{source}"{c}width="10">', "separated-attribute.png"),
)


# Known single-letter list-marker divergences (T231). A letter followed by ")"
# or "." is a Pandoc list marker when it is cased; each side reads the case
# from its own Unicode tables. The service uses Python's, pinned here, and
# Pandoc agrees with it. The browser uses its JavaScript engine's: Node 24
# implements Unicode 17.0, which adds cased letters and makes U+0295 uncased.
# Each value names the only side that reads the character as a marker. Both
# directions fail safe: the browser only chooses which selected images to
# package, and the service validates every image it reads. A change of Python's
# Unicode version makes the generator fail until the divergences are recorded
# again; the web test fails when the browser's set changes.
LIST_MARKER_UNICODE = "16.0.0"
LIST_MARKER_DIVERGENCES = {
    "\u0295": "service",
    **dict.fromkeys(
        map(
            chr,
            (
                0xA7CE,
                0xA7CF,
                0xA7D2,
                0xA7D4,
                0xA7F1,
                *range(0x16EA0, 0x16EB9),
                *range(0x16EBB, 0x16ED4),
            ),
        ),
        "client",
    ),
}

# Indented text after a list item belongs to the item and is code otherwise.
LIST_MARKER_CASE = "{c}) item\n\n    ![marker](list-marker.png)\n"


def _code_point(character: str) -> str:
    return f"U+{ord(character):04X}"


def _code_point_ranges(characters: tuple[str, ...]) -> list[str]:
    ranges: list[list[int]] = []
    for code in map(ord, characters):
        if ranges and code == ranges[-1][1] + 1:
            ranges[-1][1] = code
        else:
            ranges.append([code, code])
    return [
        _code_point(chr(first))
        if first == last
        else f"{_code_point(chr(first))}..{_code_point(chr(last))}"
        for first, last in ranges
    ]


@cache
def _service_whitespace(matcher: Callable[[str, int], int | None]) -> tuple[str, ...]:
    # Probe the service's own open-tag matcher, not str.isspace, so a matching
    # change on any code point, divergent or shared, changes the fixture.
    separators = tuple(
        character
        for character in map(chr, range(0x110000))
        if matcher(tag := f"<b{character}a=x>", 0) == len(tag)
    )
    # The service's other HTML patterns use re's \s, which must agree.
    if separators != tuple(
        character for character in map(chr, range(0x110000)) if SPACE.match(character)
    ):
        message = "The service's tag whitespace no longer matches re's \\s."
        raise RuntimeError(message)
    return separators


def _divergence(character: str) -> dict[str, Any]:
    client = WHITESPACE_DIVERGENCES[character] == "client"
    tag = f"<b{character}a=x>"
    return {
        "character": _code_point(character),
        "tag_whitespace": {"service": not client, "client": client},
        "tag": {
            "source": tag,
            "service_end": open_tag_end(tag, 0),
            "client_end": len(tag) if client else None,
        },
        "cases": [
            {
                "markdown": (markdown := template.format(c=character, source=source)),
                "service_destinations": list(image_destinations(markdown)),
                "client_destinations": [source] if client else [],
            }
            for template, source in DIVERGENCE_CASES
        ],
    }


def _whitespace() -> dict[str, Any]:
    service = _service_whitespace(open_tag_end)
    divergent = {
        **dict.fromkeys(sorted(set(service) - set(CLIENT_WHITESPACE)), "service"),
        **dict.fromkeys(sorted(set(CLIENT_WHITESPACE) - set(service)), "client"),
    }
    if divergent != WHITESPACE_DIVERGENCES:
        message = "Client and service whitespace changed; record the divergences."
        raise RuntimeError(message)
    return {
        "service": [_code_point(character) for character in service],
        "client": [_code_point(character) for character in CLIENT_WHITESPACE],
        "divergences": [
            _divergence(character) for character in sorted(WHITESPACE_DIVERGENCES)
        ],
    }


def _list_marker_divergence(character: str) -> dict[str, Any]:
    client = LIST_MARKER_DIVERGENCES[character] == "client"
    markdown = LIST_MARKER_CASE.format(c=character)
    service_destinations = list(image_destinations(markdown))
    return {
        "character": _code_point(character),
        "list_marker": {"service": not client, "client": client},
        "case": {
            "markdown": markdown,
            "service_destinations": service_destinations,
            "client_destinations": [] if service_destinations else ["list-marker.png"],
        },
    }


def _list_markers() -> dict[str, Any]:
    if unicodedata.unidata_version != LIST_MARKER_UNICODE:
        message = (
            "Python's Unicode version changed; record the list-marker divergences."
        )
        raise RuntimeError(message)
    service = tuple(
        character
        for character in map(chr, range(0x110000))
        if fancy_list_marker(f"{character})")
    )
    for character, side in LIST_MARKER_DIVERGENCES.items():
        if (character in service) != (side == "service"):
            message = f"{_code_point(character)} no longer diverges as recorded."
            raise RuntimeError(message)
    return {
        "service_unicode": LIST_MARKER_UNICODE,
        "service": _code_point_ranges(service),
        "divergences": [
            _list_marker_divergence(character)
            for character in sorted(LIST_MARKER_DIVERGENCES)
        ],
    }


def _resolution(destination: str) -> dict[str, Any]:
    if is_remote_destination(destination):
        return {"destination": destination, "remote": True}
    try:
        path = resolve_local_image_path(destination, ENTRYPOINT)
    except ConversionError as error:
        return {"destination": destination, "error": str(error)}
    return {"destination": destination, "path": path.as_posix() if path.parts else ""}


def _destinations(markdown: str) -> dict[str, Any]:
    try:
        return {
            "markdown": markdown,
            "destinations": list(image_destinations(markdown)),
        }
    except ConversionError as error:
        # The service rejects the metadata; the browser keeps only body images.
        body = [
            str(token.attrGet("src"))
            for token in walk(MARKDOWN.parse(markdown))
            if token.type == "image"
        ]
        return {"markdown": markdown, "error": str(error), "body_destinations": body}


def build() -> dict[str, Any]:
    """Return the corpus with the service parser's answers."""

    return {
        "generator": "uv run python -m tests.markdown_image_references",
        "markdown": [_destinations(markdown) for markdown in MARKDOWN_CASES],
        "resolutions": [_resolution(value) for value in RESOLUTION_CASES],
        "whitespace": _whitespace(),
        "list_markers": _list_markers(),
    }


def escape_invisible(text: str) -> str:
    """Write control, format, and unassigned characters as JSON escapes, except newlines.

    ``json.dumps`` of one character yields its escape, as a surrogate pair
    outside the Basic Multilingual Plane.
    """
    return "".join(
        json.dumps(character)[1:-1]
        if unicodedata.category(character) in {"Cc", "Cf", "Cn"} and character != "\n"
        else character
        for character in text
    )


def render() -> str:
    # Keep invisible control and format characters readable as escapes.
    return escape_invisible(json.dumps(build(), indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    FIXTURE.write_text(render(), encoding="utf-8")
