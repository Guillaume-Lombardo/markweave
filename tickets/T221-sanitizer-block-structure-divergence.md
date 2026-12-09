---
ticket: T221
linear_id: G1L-994
linear_url: https://linear.app/g1lom/issue/G1L-994/t221-reduce-sanitizer-rejections-from-pandoc-and-markdown-it-block
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T221 - Reduce sanitizer rejections from Pandoc and markdown-it block divergence

## Objective

The inline HTML sanitizer reads block structure with markdown-it, while Pandoc renders the document.
Round 2 of the review of PR #445 (T205, R2-2) found inputs where the two disagree on block
boundaries, for example `- - -` and a footnote definition after a block quote. The sanitizer then
fails closed and rejects some legitimate documents.

## Acceptance criteria

- The known divergent shapes are listed with their markdown-it and Pandoc readings and pinned by
  tests.
- Legitimate documents with these shapes convert, or are rejected with an actionable located error
  that names the shape. No change lets raw HTML reach the output.
- Unit and security tests, the HTML policy corpus, and Pandoc integration tests that inspect the
  DOCX OpenXML cover each shape; linear-time guarantees are preserved.

## Dependencies

- T205 - Fix the remaining inline HTML sanitizer over-escaping and fail-closed rejections (Done)

## Source

Review round 2 of PR #445, remark R2-2.

## Reader differences

The [HTML policy corpus](../tests/corpus/html-policy/block-boundaries/) and its tests pin
the original markdown-it reading, the Pandoc 3.10.2 AST, and the final DOCX.

| Shape | markdown-it reading | Pandoc reading |
| --- | --- | --- |
| `- - -` followed by an indented continuation | Thematic break, then indented code | Nested bullet items with a paragraph |
| Quoted `* ***` followed by indented content | Thematic break and indented code inside the quote | A list containing a thematic break and a paragraph |
| An unquoted footnote definition directly after a quote | The definition lazily continues the quoted paragraph and can sit inside a code span | The definition ends the quote and holds its own paragraphs |
| A footnote label with spaces followed by an indented paragraph | The plugin has no definition and the indented paragraph appears as code | The indentation continues the footnote |
| A type-6 HTML block that drops an item prefix inside a quote | HTML-enabled markdown-it ends the item. The original sanitizer projection disables HTML blocks and can absorb the tag into a code span | The tag starts an HTML block outside the item |
| A standalone type-7 tag that drops a quote or list prefix | The tag lazily continues a paragraph and can sit inside a code span | The tag starts an HTML block outside the container |
| Roman or parenthesized ordered markers such as `IV)` and `(a)` | An ordinary paragraph followed by indented code | Ordered list items with a continuation paragraph |
| A term and its `: definition` followed by indented content | An ordinary paragraph followed by indented code | A definition list with a continuation paragraph |

Both readers agree on ordinary setext headings, contiguous thematic breaks after quotes, and
standard indented code within bullet lists. The tests keep HTML-looking code literal in these
cases and when a multiline code span keeps its list or quote prefixes.

## Progress

- 2026-12-08: Created in Linear (G1L-994) from the 2026-12-08 review and CI follow-up list.
- 2026-12-08: Started T221 on `fix/t221-sanitizer-block-divergence` from `origin/main`.
- 2026-12-08: Aligned the sanitizer on the corpus shapes. The Markdown reparse and Pandoc AST
  guards still reject raw HTML. Added located security cases, scaling tests, DOCX OpenXML
  assertions and a rootless service workflow.
- 2026-12-08: Review round 1 added coverage for non-ASCII ordered markers and consecutive
  definitions with different indentation. [T231](T231-align-browser-images-and-late-ast-rejections.md)
  tracks browser image discovery and remaining late AST rejections.
- 2026-12-09: Merged in PR #470 (`b947b148`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-994.
