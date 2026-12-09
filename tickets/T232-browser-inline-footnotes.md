---
ticket: T232
linear_id: G1L-1008
linear_url: https://linear.app/g1lom/issue/G1L-1008/t232-fix-the-browser-inline-footnote-rule-quadratic-runs-and-nested
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T232 - Fix the browser inline footnote rule: quadratic runs and nested note images

## Objective

The T230 review (PR #471) found two pre-existing problems in markdown-it-footnote 4.0.0's inline
footnote support, installed by the web client packager (`web/src/conversion/packaging.ts`).

1. A space-free run of `[x][^` (also `[^1][^` or `[^1][x][^`) parses in quadratic time in the
   browser, with or without a footnote definition. With `footnote_inline` disabled the same input
   takes 26 ms. The service (markdown-it-py) stays linear on the same inputs.
2. `footnote_inline` allocates `footnoteId = list.length` before parsing the note content, so a
   nested `^[…]` reuses the id and is overwritten. In `^[a ^[![j](q.png)] b]`, the service
   validates `q.png` but the browser finds no image, so automatic packaging omits it.

The effect stays in the user's own tab and file; the service remains the authority.

## Acceptance criteria

- Client parsing of these run shapes stays linear at every admitted size, with a growth-ratio
  test like T230's.
- The browser discovers images inside nested inline notes like the service, or the divergence is
  recorded in the parity fixture and pinned by a web test.
- Existing parity and T230 tests stay green.

## Dependencies

- T230 - Bound footnote reference parsing time in the web client (PR #471)

## Source

T230 review round 1, findings 1 and 2.

## Progress

- 2026-12-09: Created in Linear (G1L-1008) from the T230 review, round 1.
- 2026-12-09: Started implementation from `main` after T230 and T231 merged.
- 2026-12-09: Profiling showed that the quadratic time is in the plugin's `footnote_tail`, not in
  `parseLinkLabel`: each repetition of these runs holds one inline note such as `^[x]` or
  `^[^1]`, and the tail appends every note with `state.tokens = state.tokens.concat(...)`, which
  copies the whole token list once per note. Rule calls stay linear, as in the service, whose
  tail appends in place. Added `web/src/conversion/markdown-footnote-inline.ts`, installed in
  every packaging parser: an inline note rule that reserves the note id before parsing the
  content, as mdit-py-plugins 0.7.0 does, and a tail that appends in place. Measured with
  `imageReferences`: `[x][^` runs take 29 ms at 16 KB, 71 ms at 64 KB, and 264 ms at 256 KB
  (the plugin took 155 ms and 3.3 s at 16 KB and 64 KB). The browser now finds the images of
  nested inline notes like the service, so no divergence remains. Web tests: a literal check of
  the plugin's verified inline rule, tail, and registrations; token parity with the plugin on the
  ordinary and repository footnote documents; a seeded fuzz of the tail against the plugin's
  tail, and of the inline rule against the plugin wherever the plugin does not reuse an id;
  nested note and image cases; and growth-ratio tests (16 KB and 64 KB, best of three) for four
  run shapes, with and without a definition, at the parser and packaging levels. With the
  plugin's rules restored, 19 of these tests fail. The service-generated parity fixture gains
  five nested-note and run cases. Service behavior is unchanged.
- 2026-12-09: Merged in PR #473 (`c5080bed`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-1008.
