---
ticket: T183
linear_id: G1L-954
linear_url: https://linear.app/g1lom/issue/G1L-954/t183-guard-the-linear-markdown-it-html-rules-against-upstream-drift
status: Done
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
- 2026-12-07: Started (G1L-954 In Progress). Chose a unit-test literal comparison over a version
  pin and over an import-time check. `markweave[packaging]` is published with
  `markdown-it-py>=4,<5` unlocked, so an import-time failure would break user installs on a later
  4.x release, while a lockfile or Dependabot update now fails CI on the literal test. A drift in
  `open_tag` cannot reintroduce the backtracking, because the automaton does not use that pattern:
  it can only make the open-tag match diverge from markdown-it-py's. `close_tag` and the earlier
  `HTML_SEQUENCES` patterns still run as markdown-it-py ships them, so a change there changes the
  linear rules' behavior too. The existing import-time check still raises if the last sequence is
  no longer the type-7 open-or-close-tag pattern.
- 2026-12-07: Implemented in `tests/unit/conversion/test_markdown_html.py`. The test compares
  `html_re.open_tag`, `close_tag`, `HTML_OPEN_CLOSE_TAG_STR`, and every `HTML_SEQUENCES` start
  and end pattern, flag set, and paragraph-termination flag with the literals verified in T174
  (markdown-it-py 4.3.0). New `html_block`
  tests put a `<` earlier in the source, including an unterminated quoted attribute that would span
  into the copied line, in plain, blockquote, and list contexts, and call the rule directly on a
  later line. Mutations that read the source before the copied line fail those tests.
- 2026-12-07: Web client evaluated. `web/src/conversion/packaging.ts` parses the selected Markdown
  with markdown-it 15.0.3 and `html: true` in `imageReferences`, which `prepareSelection` runs on
  the browser main thread when a Markdown file is selected with other files. markdown-it 15.0.3
  builds the same `open_tag` pattern, and JavaScript's `\s` also accepts U+00A0 and U+3000, so it
  backtracks the same way. The client's own `parseHtmlTag` is not ambiguous, but it rejects the
  payload and falls through to markdown-it's `html_inline`; with `html_block` enabled, the block
  rule's type-7 test uses the same pattern. Measured with Node 24 on the whole `imageReferences`
  call, not on each rule separately and not in a browser: the inline payload
  `t <b` + ` a=x\u00a0y` * n + ` zz=foo=bar>` and the block payload `<b` + ` a=x\u00a0y` * n + `=`
  each take about 0.2 s at n=20 and 0.7 s at n=22, about fourfold for every two more units. Stock
  markdown-it 15.0.3 `parse` shows the same growth with U+00A0 and U+3000. Freezing the tab is a risk
  established by the execution path and this growth; its duration in a browser was not measured.
  The service is not affected (T174). Impact is limited to the user's own browser tab, triggered by
  a file the user selects. A follow-up ticket is needed
  to replace markdown-it's open-tag matching in the web client; it is proposed to the project
  coordinator rather than created here.
- 2026-12-07: Merged in PR #428 (`6625d715`) after required checks; Done in Linear. The web-client
  open-tag backtracking follow-up is T197.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-954.
