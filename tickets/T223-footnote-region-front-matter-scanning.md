---
ticket: T223
linear_id: G1L-996
linear_url: https://linear.app/g1lom/issue/G1L-996/t223-align-footnote-region-and-front-matter-scanning-with-pandoc
status: Done
priority: High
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

The Pandoc heap cap still bounds memory in both cases, so these two remarks are accuracy fixes.

The independent security review of PR #456 (round 1, finding 1, High) found a pre-existing gap in
the same scanner, present since PR #448: a definition-shaped line indented four or more columns
directly after a text line was always treated as a definition. Pandoc can read it as a lazy
paragraph continuation, so its label is a live reference. A 40-byte input then bypassed nested
reference neutralization, and a 65 KB input bypassed the expansion budget; only the heap cap
stopped Pandoc. T223 closes that gap too.

## Acceptance criteria

- The scanner ends a footnote region where Pandoc does, or the remaining difference is documented in
  the scanner and in the user documentation.
- A document starting with `---` and a blank line converts like Pandoc reads it.
- A definition-shaped line directly after a non-blank line keeps its label as a reference when
  it is indented four or more columns or holds an ordered marker other than 1: escaped inside a
  note region and counted outside one. A line holding only `>` counts as blank only when every
  `>` is a real quote marker. Every reproducer from the PR #456 security reviews is neutralized,
  and every expansion bomb either fails validation with `footnote_expansion` or has its lazy
  references escaped.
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
- 2026-12-08: Security review round 1 of PR #456 (score 6/10) found the lazy-definition bypass.
  The scanner now treats such lines as references while still sizing them as notes, with unit,
  security, and Pandoc 3.10.2 agreement tests for the 11 reproducer forms and both bombs. Two
  forms that Pandoc reads as definitions are escaped as a documented, safe over-approximation.
  Added the review's boundary tests (empty list items, ten-digit markers, three- versus
  four-column indentation, longer fences), pinned that a `\v` or NBSP line after `---` keeps the
  block YAML for both parsers, and guarded the private `_front_matter_rule` import, verified in
  mdit-py-plugins 0.5.0 through 0.7.0. Fixed the final-image E2E assertion for a job without
  warnings.
- 2026-12-08: Security review round 2 of PR #456 (score 6/10) found three more lazy-continuation
  gaps: `    >` or `\t>` lines counted as blank (new in round 1), ordered markers other than 1
  treated as interrupting a paragraph (since PR #448), and an indented `>` line closing a quoted
  note region (since T210). Blank quote lines now require real quote markers in both checks,
  and an ordered marker other than 1 makes a definition-shaped line lazy. Added every reproducer
  as a security test, real-Pandoc agreement tests, linear-time cases, and a seeded 150-document
  Pandoc differential fuzz test. Reworded the `footnote_nested` warning to cover definition
  labels.
- 2026-12-08: Security review round 3 of PR #456 (score 7/10) accepted the round 2 fixes and
  found that the scanner capped footnote labels at 999 characters, while Pandoc 3.10.2 reads
  labels of any length (since PR #448). Removed the cap. A regex search for uncapped labels is
  quadratic on runs such as `[^\[^\[^`, so references are now found by a linear scan that
  reuses each label run; it matches the regex on 20,000 random strings. Added long-label cycle
  and bomb tests with real-Pandoc cases, linear-time cases, and a note-size invariant and long
  labels in the seeded differential fuzz test.
- 2026-12-08: Merged in PR #456 (`f7e2eb99`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-996.
