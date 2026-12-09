---
ticket: T231
linear_id: G1L-1007
linear_url: https://linear.app/g1lom/issue/G1L-1007/t231-align-browser-image-discovery-and-late-ast-rejections-with-t221
status: In Progress
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T231 - Align browser image discovery and late AST rejections with T221 block divergences

## Objective

T221 (PR #470) lets documents convert when markdown-it and Pandoc disagree on block boundaries. Two gaps remain.

1. Automatic browser ZIP packaging can omit images inside some of these blocks, because the client parser (`web/src/conversion/packaging.ts:179-271`) still reads the blocks the old way. The server then refuses with a located `markdown_image` error, but its advice "Attach the folder" misleads a user who already dropped the folder. A prepared ZIP works.
2. A few rare shapes are rejected late by the Pandoc AST guard with an unlocated message, for example `"   ii. x\n\t> <b>x</b>\n"` and `"\t1. * * *\n  2. ?>\n\t</pre>\n"`. The same class already exists on `main` for bullet and numbered lists.

## Acceptance criteria

* The client packager discovers images in the T221 divergent shapes like the service, or the error message explains the real cause and remedy when they diverge.
* Late AST rejections in these shapes carry a source location, or the shapes convert. Raw HTML never reaches the output.
* Web and Python tests cover each shape; linear-time guarantees are preserved.

## Dependencies

* T221 - Reduce sanitizer rejections from Pandoc and markdown-it block divergence (PR #470)

## Source

T221 security review round 1, findings F1 and F2.

## Progress

* 2026-12-09: The browser packager ports the service's T221 block-boundary rules
  (`web/src/conversion/markdown-block-boundaries.ts`): spaced bullets, fancy list markers,
  definition lists (port of mdit-py-plugins 0.7.0), spaced footnote labels, and outdented HTML.
  The service-generated parity fixture covers every T221 shape with `<img>` and native images.
  The only single-marker differences left come from Unicode versions (Python 3.14 uses Unicode
  16.0, Node 24 uses Unicode 17.0).
* 2026-12-09: Both sides stop a rule that can end a paragraph from starting a block on a lazy
  continuation line: a line code-indented relative to the parent of the current list item, or a
  lazy line of an enclosing quotation. The F2 shapes and their bullet and numbered variants now
  convert; integration tests check the Pandoc AST has no raw node. A seeded T221 fuzz run went
  from 31 to 9 late rejections. The remaining shapes, such as `>` continuation markers indented
  by four or more columns inside deep nests, still fail closed with the unlocated AST message.

