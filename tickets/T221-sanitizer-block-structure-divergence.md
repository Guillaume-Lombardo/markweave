---
ticket: T221
linear_id: G1L-994
linear_url: https://linear.app/g1lom/issue/G1L-994/t221-reduce-sanitizer-rejections-from-pandoc-and-markdown-it-block
status: Backlog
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

## Progress

- 2026-12-08: Created in Linear (G1L-994) from the 2026-12-08 review and CI follow-up list.
  Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-994.
