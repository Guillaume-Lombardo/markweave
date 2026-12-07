---
ticket: T182
linear_id: G1L-953
linear_url: https://linear.app/g1lom/issue/G1L-953/t182-decide-whether-to-report-the-markdown-it-py-open-tag-backtracking
status: In Progress
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T182 - Decide whether to report the markdown-it-py open-tag backtracking upstream

## Objective

T174 removed an exponential-time backtracking issue in markdown-it-py's open-tag regex inside
Markweave. Its acceptance criteria included reporting the issue upstream, and an issue text is
prepared in the description of PR #398. Filing it would post on the owner's behalf in an external
project, so the owner decides.

**Owner decision needed.** Do not post anything upstream before that decision.

## Acceptance criteria

- The owner's decision is recorded in this ticket: file, file as a private security advisory, or
  do not file.
- If approved, the report is filed through the channel the owner chose, and its link is recorded
  here and in T174.
- If declined, the reason is recorded here and in T174.

## Dependencies

- T174 - Replace markdown-it open-tag regex to remove exponential backtracking

## Blocking points

- Resolved 2026-12-07: the owner chose a private security advisory (see Progress).

## Implementation notes

Prepared text: PR #398 description. G1L-939 (T174) is Done in Linear although this acceptance item
was not completed; this ticket carries it.

## Progress

- 2026-12-07: Created in Linear (G1L-953) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-07: Owner decision: file a private security advisory upstream with markdown-it-py,
  and a separate one with markdown-it (JavaScript), whose `open_tag` pattern backtracks the same
  way (T183 evaluation). No public issue. Filing is in progress outside this repository; the
  advisory links are recorded here and in T174 once filed.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-953.
