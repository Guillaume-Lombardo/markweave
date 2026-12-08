---
ticket: T220
linear_id: G1L-993
linear_url: https://linear.app/g1lom/issue/G1L-993/t220-decide-whether-to-escape-unfinished-active-html-constructs
status: Backlog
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

## Decision needed

The owner chooses one option:

1. Keep rejecting unfinished active constructs (current behavior) and document the reason.
2. Escape them as literal text with an `html_literal` warning, like other unfinished tags.

## Acceptance criteria

- The owner decision is recorded in this ticket and in the D3 section of the product specification
  if the policy changes.
- Option 2: the sanitizer escapes each listed construct; complete active tags stay rejected. Unit
  and security tests cover every construct, the HTML policy corpus and golden files are updated, and
  a Pandoc integration test inspects the DOCX OpenXML to confirm the text is literal.
- Linear-time guarantees for the sanitizer scans are preserved and tested.

## Dependencies

- T205 - Fix the remaining inline HTML sanitizer over-escaping and fail-closed rejections (Done)

## Blocking points

- Owner decision required (D3 raw HTML policy).

## Source

Review round 1 of PR #445, finding F3.

## Progress

- 2026-12-08: Created in Linear (G1L-993) from the 2026-12-08 review and CI follow-up list.
  Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-993.
