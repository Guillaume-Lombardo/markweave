---
ticket: T183
linear_id: G1L-954
linear_url: https://linear.app/g1lom/issue/G1L-954/t183-guard-the-linear-markdown-it-html-rules-against-upstream-drift
status: Backlog
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T183 - Guard the linear markdown-it HTML rules against upstream drift

## Objective

T174 replaced markdown-it-py's open-tag matching with a linear automaton verified against the
current upstream patterns. A markdown-it-py upgrade could change those patterns without any test
failing, and the web client may embed the same regex.

## Acceptance criteria

- A check fails loudly when markdown-it-py's `html_re.open_tag`, `close_tag`, or `HTML_SEQUENCES`
  differ from the literals the automaton was verified against. Alternatively, pin markdown-it-py
  below the next minor release with a recorded rationale.
- A test covers the linear `html_block` rule with a `<` before the copied line.
- Evaluate whether the web client's markdown-it (JavaScript) uses the same backtracking regex and
  can freeze the user's own browser. Record the result. If it can, open a follow-up ticket.
- Canonical checks pass.

## Dependencies

- T174 - Replace markdown-it open-tag regex to remove exponential backtracking

## Blocking points

- None.

## Implementation notes

Code: `src/markweave/conversion/markdown_html.py`. Prefer an import-time or unit-test literal
comparison over a version pin, so Dependabot updates fail clearly instead of silently. Web client:
check the pnpm workspace for `markdown-it` usage and its `html_re` equivalent.

## Progress

- 2026-12-07: Created in Linear (G1L-954) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-954.
