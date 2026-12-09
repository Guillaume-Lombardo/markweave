---
ticket: T220
linear_id: G1L-993
linear_url: https://linear.app/g1lom/issue/G1L-993/t220-decide-whether-to-escape-unfinished-active-html-constructs
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T220 - Decide whether to escape unfinished active HTML constructs

## Objective

T205 escapes unfinished inline HTML tags with an `html_literal` warning, but it still rejects
unfinished active constructs as a conservative choice: `<script` and other active tag names, `<?`,
`<![CDATA[`, and `<!DOCTYPE`. Round 1 of the review of PR #445 (finding F3) noted that escaping them
could be safe too, because an unfinished construct never reaches the output as markup. This is an
owner decision on the D3 raw HTML policy.

## Decision

Option 2 is approved. In sanitize mode, escape the opening `<` of unfinished active tags,
processing instructions, DOCTYPE, and CDATA, and aggregate the edits under `html_literal`.
Reject complete forms, including malformed tags with a closing angle. Preserve reject-policy
and strict-mode behavior.

## Acceptance criteria

- The owner decision is recorded in this ticket and in the D3 section of the product specification
  if the policy changes.
- Option 2: the sanitizer escapes each listed construct; complete active tags stay rejected. Unit
  and security tests cover every construct, the HTML policy corpus and golden files are updated, and
  a Pandoc integration test inspects the DOCX OpenXML to confirm the text is literal.
- Linear-time guarantees for the sanitizer scans are preserved and tested.
- Preserve image discovery in browser packaging and Marp speaker notes. Verify output in DOCX,
  PPTX, and self-contained HTML, in ODT/PDF when engines are available, and through the final
  rootless image.

## Dependencies

- T205 - Fix the remaining inline HTML sanitizer over-escaping and fail-closed rejections (Done)

## Source

Review round 1 of PR #445, finding F3.

## Progress

- 2026-12-08: Created in Linear (G1L-993) from the 2026-12-08 review and CI follow-up list.
  Not started.
- 2026-12-08: Recorded the approved D3 decision and started implementation.
- 2026-12-08: Implemented paragraph-scoped escaping, browser image-reference parity, and Marp
  speaker-note preservation. Added sanitizer, writer, and rootless-image regressions.
- 2026-12-08: Merged in PR #459 (`0032899c`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-993.
