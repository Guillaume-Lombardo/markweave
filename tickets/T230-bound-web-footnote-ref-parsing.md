---
ticket: T230
linear_id: G1L-1006
linear_url: https://linear.app/g1lom/issue/G1L-1006/t230-bound-footnote-reference-parsing-time-in-the-web-client
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T230 - Bound footnote reference parsing time in the web client

## Objective

The web client parses Markdown with markdown-it-footnote 4.0.0. Its `footnote_ref` rule has the
same quadratic behavior that T225 fixed in the service: a run of `[^[^[^…` with a footnote
definition takes about 32 s for 160 KB, and about 20 minutes for 1 MB. The effect stays in the
user's own browser tab and their own file, but the tab freezes.

T225 also changes how the service reads labels that contain an unescaped `[`, such as `[^a[b]`.
The client still reads them the upstream way, so the two sides now disagree on these labels.

## Acceptance criteria

- Client parsing of `[^[^[^…` runs stays linear at every admitted source size, with or without a
  definition.
- The client reads labels containing an unescaped `[` like the service (T225), or the remaining
  divergence is recorded in the parity fixture and pinned by a web test.
- Web unit tests cover the run shapes with a linear-time check; the existing parity tests stay
  green.

## Dependencies

- T225 - Bound markdown-it footnote reference parsing time in validation (PR #468)

## Source

T225 security review round 1, finding 3.

## Progress

- 2026-12-08: Created in Linear (G1L-1006) from the T225 security review, round 1. Not started.
- 2026-12-09: Started implementation from `main` after T225 merged.
- 2026-12-09: Added `web/src/conversion/markdown-footnote-ref.ts`, the browser port of the
  service's `markdown_footnote_ref` rule, and installed it in place of markdown-it-footnote's
  `footnote_ref` rule in every packaging parser. The rule stops a label at an unescaped `[`, so
  the client now reads bracketed labels like the service and no divergence remains. Its other
  behavior matches the plugin. The packager's token walk no longer spreads a line's inline tokens
  as call arguments, which overflowed the stack on a 1 MB run of `[^a[^1]`. Measured with
  `imageReferences`: a 160 KB caret run takes about 0.12 s (the plugin's rule took 0.25 s at
  16 KB and grows quadratically). Web tests: a literal check of the plugin's verified rule source
  and registration, token parity with the plugin on the ordinary footnote documents and the
  repository's footnote documents, a seeded 4,000-document fuzz against the plugin's rule
  restricted to bracket-free labels, the service's bracket-label cases and Pandoc note counts,
  linear-time tests on seven run shapes with and without a definition, packaging growth-ratio
  tests, and a 1 MB packaging run for stack safety.
  The service-generated parity fixture gains seven bracket-label and run cases; the hidden-label
  case fails with the plugin's rule restored, as do the fuzz, bracket-label, and linear-time
  tests. Service behavior is unchanged.
- 2026-12-09: CI `light` failed on PR #471: under coverage instrumentation, two 1 MB packaging
  runs took 5.4 s and 5.6 s against an absolute 5-second bound. The packaging tests now compare
  growth over four times the input (16 KB and 64 KB, best of three runs); the plugin's rule fails
  them for the five quadratic shapes. The 1 MB run keeps only the stack-safety check, on a shape
  the plugin's rule also reads in linear time.
- 2026-12-09: Merged in PR #471 (`00d16330`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-1006.
