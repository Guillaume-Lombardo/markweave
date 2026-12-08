---
ticket: T205
linear_id: G1L-977
linear_url: https://linear.app/g1lom/issue/G1L-977/t205-fix-the-remaining-inline-html-sanitizer-over-escaping-and-fail
status: Done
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
- 2026-12-08: Implemented on `fix/t205-inline-html-sanitizer-limits`.
  - Incomplete tags, quoted or unquoted, are escaped with an `html_literal` warning. Attribute
    validation now runs only on a tag that markdown-it or the sanitizer closes with `>`, so a
    complete tag with an event handler, a prohibited URI, or an active name stays rejected.
    Active tag names (`script`, `iframe`, ...) stay rejected even when unfinished, as a
    conservative choice.
  - Tags are read from the projected paragraph text, never across a block boundary. The joined
    math angle check stops at the equation's block end, and an unmapped newline (a removed
    comment-only line) maps to the next surviving offset. This removes the cross-block
    over-escaping and the later-block `=` plus quoted value case.
  - S17/S19 are not defined in any T176 record (ticket, PR #417, Linear). They were interpreted
    as cross-block over-escaping and pinned with these inputs:
    - S17: `$$a<<!---->b-1$$` followed by a blank line and `Answer =` / `> "yes"` (with a
      no-break space), where a later block's `=` and quoted value escaped the joined math angle
      (`test_projected_math_paragraphs_are_not_over_escaped`).
    - S19: `$a<x- onclick=sample$ <!` followed by a line holding `>`, and `a <b`, a blank line,
      `onclick=sample>`, where a tag was read across a block boundary
      (`test_a_tag_after_math_cannot_end_in_a_later_block` and
      `test_unfinished_tags_with_active_attributes_are_escaped`).
    The owner should confirm this reading if the original review text exists elsewhere.
  - Known limits fixed: a comment-only line in quoted math; a quote marker on a paragraph line
    after the equation; a comment between backticks in display math (the runs stay apart); `](`
    destinations and HTML block starts inside a paragraph or a setext heading (a multi-line
    comment) are now escaped by the first layer; a no-break space in an unquoted value is part
    of the value, as in markdown-it.
  - Known limits kept: a comment inside a code span inside math stays literal TeX text (Pandoc
    reads math and markdown-it reads code, so neither reads HTML); a code span that crosses a
    line starting an HTML block shows the escaped `&lt;` literally; a bare `on*` name after a
    no-break space inside an unquoted value is part of that value and inert.
  - Tests: unit and security cases, linearity tests for every new scan, the HTML policy corpus
    and golden, Pandoc integration tests that inspect the DOCX OpenXML, and a final-image E2E
    scenario.
  - Security review round 1 fixes:
    - A leading line is skipped with markdown-it's own trim set (`MD_TRIM_CHARS`), not
      Python's `isspace`. U+001C to U+001F and U+0085 stay in the paragraph text.
    - Setext headings use the same line projection as paragraphs.
    - Pandoc 3.10 still reads HTML into RawInline and RawBlock despite `-raw_html`.
      `validate_pandoc_ast` is the guard, and an integration test pins it.
    - The cyclic footnote memory issue found during the review predates this work and is
      tracked separately.
- 2026-12-08: Merged in PR #445 (`883c9e50`) after required checks; Done in Linear. The escaping
  decision for unfinished active constructs (review finding F3) is tracked in T220, and the
  block-structure divergence rejections (R2-2) in T221.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-977.
