---
ticket: T197
linear_id: G1L-969
linear_url: https://linear.app/g1lom/issue/G1L-969/t197-remove-markdown-it-open-tag-backtracking-from-the-web-client
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T197 - Remove markdown-it open-tag backtracking from the web client

## Objective

The browser packages a selected Markdown file with its images (D2) by parsing it with markdown-it
15.0.3 and `html: true` in `imageReferences`, which `prepareSelection` runs on the main thread.
markdown-it's `open_tag` pattern backtracks the same way as the one T174 removed from the service:
JavaScript's `\s` also accepts U+00A0 and U+3000. T183 measured about 0.2 s at n=20 and 0.7 s at
n=22 units, about fourfold for every two more units, so a crafted file can freeze the user's own
tab. The service is not affected.

## Acceptance criteria

- `html_inline` and `html_block` (type 7) in the web client no longer use markdown-it's backtracking
  `open_tag` pattern; a linear matcher (for example the client's own `parseHtmlTag`) replaces it.
- Token parity: image references found by the client match the service-generated parity fixture,
  plus new cases for tags with no-break and ideographic spaces.
- A time-bounded Vitest test covers the T183 inline and block payloads with U+00A0 and U+3000 at
  sizes that took seconds before the fix.
- A final-image browser E2E test selects a Markdown file with such a payload together with an image
  and packages it without stalling.
- Web checks and canonical checks pass.

## Dependencies

- T183 - Guard the linear markdown-it HTML rules against upstream drift (evaluation)
- T174 - Replace markdown-it open-tag regex to remove exponential backtracking (server fix)
- T104 - Accept Markdown with local images without a hand-built ZIP (D2)

## Blocking points

- None.

## Implementation notes

Source: T183 / PR #428 web-client evaluation and the 2026-12-07 follow-up list. Code:
`web/src/conversion/packaging.ts`. The upstream report for markdown-it (JavaScript) is tracked in
T182.

## Progress

- 2026-12-07: Created in Linear (G1L-969) from the 2026-12-07 owner-decision and follow-up
  tracking sync. Not started.
- 2026-12-07: Implemented on `fix/t197-web-open-tag-backtracking`.
  `web/src/conversion/markdown-html.ts` ports the service's T174 automaton: it replaces
  `html_inline` for tags that start with a letter and the type-7 start condition of `html_block`,
  keeps markdown-it's own matching for closing tags, comments, processing instructions,
  declarations, CDATA, and the earlier block conditions, and keeps the block termination chains.
  Every packaging parser (`resourceParser`) uses it. `web/tests/markdown-html.test.ts` checks token
  parity with stock markdown-it on listed cases and seeded fuzz, the automaton against the
  `open_tag` pattern, link levels, disabled HTML, and the rule chains; it fails when the installed
  markdown-it version, `open_tag`, `close_tag`, block names, or the HTML rule sources differ from
  the verified 15.0.3 literals. Time-bounded tests run `imageReferences` on the inline, block,
  link-label, and metadata payloads at n=26 with U+00A0 and U+3000; each stays under the 1 s bound. The service-generated parity fixture gained
  ten tags with no-break and ideographic spaces. The final-image local-images browser E2E packages
  and converts a Markdown file with n=28 payloads and an image within 15 s.
- 2026-12-08: Merged in PR #436 (`18a6f4bc`) after required checks; Done in Linear. The client and
  service whitespace divergences found in the security review are tracked in T216.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-969.
