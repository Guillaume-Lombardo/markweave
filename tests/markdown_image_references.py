"""Service-generated parity corpus for Markdown image references.

The service parser in ``markweave.conversion.image_references`` is authoritative.
This module builds the checked-in fixture from it; a Python test requires the file
to match and the browser packager's test consumes the same file. Regenerate with:

    uv run python -m tests.markdown_image_references
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any

from markweave.conversion.errors import ConversionError
from markweave.conversion.image_references import (
    MARKDOWN,
    image_destinations,
    is_remote_destination,
    resolve_local_image_path,
    walk,
)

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
    }


def render() -> str:
    return json.dumps(build(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    FIXTURE.write_text(render(), encoding="utf-8")
