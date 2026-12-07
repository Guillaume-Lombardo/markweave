---
ticket: T205
linear_id: G1L-977
linear_url: https://linear.app/g1lom/issue/G1L-977/t205-fix-the-remaining-inline-html-sanitizer-over-escaping-and-fail
status: Backlog
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T205 - Fix the remaining inline HTML sanitizer over-escaping and fail-closed rejections

## Objective

T176 fixed the reported inline HTML sanitizer false rejections and recorded known limits. They fail
closed (rejection or extra escaping with a warning), so they are not security issues, but users get
errors or noisy output on valid Markdown.

## Acceptance criteria

- An incomplete tag, quoted or unquoted, is escaped with a warning through the linear design instead
  of rejected.
- An unquoted attribute value that spans a removed comment-only line inside quoted content is mapped
  correctly (an unmapped newline maps to the next surviving offset).
- Cross-block over-escaping (review cases S17/S19) is removed by projecting text per paragraph.
- The T176 known limits are fixed or explicitly kept with a reason: a comment-only line inside
  quoted math, a quote marker on a paragraph line after the equation, backticks in display math,
  unbalanced `](` destinations and multi-line comments caught only by the second layer, an unquoted
  attribute value containing a no-break space, and a joined math angle escaped when a later block
  holds `=` and a quoted value across a quote marker.
- Active markup and unsafe attributes in the same contexts stay rejected; security, linearity, and
  unit tests cover each case; golden and Pandoc integration tests cover the changed output; a
  final-image E2E conversion covers the fixed cases.
- Canonical checks pass.

## Dependencies

- T176 - Fix the remaining inline HTML sanitizer false rejections

## Blocking points

- None.

## Implementation notes

Source: T176 progress notes and the 2026-12-07 follow-up list. Code:
`src/markweave/conversion/markdown_html.py` and the HTML policy sanitizer.

## Progress

- 2026-12-07: Created in Linear (G1L-977) from the 2026-12-07 owner-decision and follow-up
  tracking sync. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-977.
