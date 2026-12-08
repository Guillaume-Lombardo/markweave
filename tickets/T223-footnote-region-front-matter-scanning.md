---
ticket: T223
linear_id: G1L-996
linear_url: https://linear.app/g1lom/issue/G1L-996/t223-align-footnote-region-and-front-matter-scanning-with-pandoc
status: In Progress
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T223 - Align footnote region and front matter scanning with Pandoc

## Objective

T210 scans footnote definitions to neutralize nested references before Pandoc runs. Two review
remarks on PR #448 were deferred:

1. Round 2, finding F3: a footnote region swallows a following top-level block (an ATX heading, a
   fence, a list, or a block quote) that is not separated by a blank line. Pandoc ends the note
   there. The scanner can then count or rewrite references that Pandoc reads outside the note.
2. Round 4 nit: a document that starts with `---` followed by a blank line is refused as
   unterminated front matter. Pandoc reads it as a thematic break.

The Pandoc heap cap still bounds memory in both cases, so this is an accuracy fix, not a security
gap.

## Acceptance criteria

- The scanner ends a footnote region where Pandoc does, or the remaining difference is documented in
  the scanner and in the user documentation.
- A document starting with `---` and a blank line converts like Pandoc reads it.
- Unit tests and real Pandoc integration tests cover each shape; nested-reference neutralization and
  the expansion budget keep their existing coverage.

## Dependencies

- T210 - Bound Pandoc memory and neutralize nested footnote references (Done)

## Source

Review round 2 (finding F3) and round 4 (nit) of PR #448.

## Progress

- 2026-12-08: Created in Linear (G1L-996) from the 2026-12-08 review and CI follow-up list.
  Not started.
- 2026-12-08: Started implementation from `main` after T210 and the ticket mirror landed.
- 2026-12-08: Recognized adjacent headings, fences, lists, and quotes in the footnote scanner.
  Applied Pandoc's blank-line exception to the shared Markdown front matter rule and matched it
  in browser packaging. Covered both changes with Pandoc 3.10.2 comparisons and added a
  final-image DOCX regression. Documented the scanner's conservative handling of quoted notes
  and remaining block boundaries.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-996.
