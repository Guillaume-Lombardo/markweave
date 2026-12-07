---
ticket: T174
linear_id: G1L-939
linear_url: https://linear.app/g1lom/issue/G1L-939
status: Done
priority: Urgent
project: Markdown to DOCX and PDF Converter
---

# T174 - Replace markdown-it open-tag regex to remove exponential backtracking

## Objective

Remove a pre-existing exponential-time denial of service in Markdown validation. markdown-it-py's
`HTML_TAG_RE` `open_tag` pattern backtracks exponentially when a Unicode space that Python's `\s`
accepts, such as U+00A0, can both extend an unquoted attribute value and separate two attributes.
An input of about 200 bytes occupies a worker for many seconds, and about 220 bytes for minutes.

Found by the independent security re-check of PR #389 (T105), which reduces but does not remove
the issue.

## Acceptance criteria

- Replace the `open_tag` match used by `html_inline` and by `html_block` sequence 7 with the
  linear automaton from T105 in every markdown-it parser instance used for validation and
  sanitizing (`MARKDOWN`, `METADATA_MARKDOWN`, `_SOURCE`, `_SCALAR`), and in every other parser
  instance the service creates.
- Prove behavior equivalence with the original regex by differential fuzzing on whitespace-heavy
  alphabets. Closing tags, comments, processing instructions, declarations, and CDATA keep
  markdown-it's own matching.
- Time-bounded regression tests cover the block, inline, link-label, inline math, and `$$` paths
  (payload family `<b` + ` a=x y` * n, with U+00A0 between `x` and `y`).
- Report the issue upstream to markdown-it-py.

## Dependencies

- T105 - Allow a sanitized inline HTML subset (provides the `_is_open_tag` automaton)

## Blocking points

- None.

## Progress

- 2026-12-06: Created in Linear (G1L-939) from the independent security re-check of PR #389.
- 2026-12-06: Started. Measured on `main` (`725b4c9`): with n=20, the link-label, inline math, and
  `$$` paths take about 0.75 s through `validate_markdown` and `image_destinations`, and each
  parser instance (`MARKDOWN`, `METADATA_MARKDOWN`, the Mermaid and presentation parsers) takes
  0.1 to 0.4 s at n=18 on the block, inline, and link-label paths; the time grows about fourfold
  for every two more units.
- 2026-12-06: Implemented. `markweave.conversion.markdown_html` holds the automaton, which now
  returns the match end, and linear `html_inline` and `html_block` rules installed through the
  markdown-it ruler API by `linear_html_plugin`. Every module-level parser uses it: the image
  reference parsers, the HTML policy source parsers, the Mermaid parser, and the presentation
  parser. A unit test walks every `markweave` module and fails if a parser keeps a stock HTML rule.
  Seeded differential fuzz tests compare the automaton with the `open_tag` regex and the patched
  parser with a stock parser token by token. Every payload path finishes in milliseconds at n=40.
  An upstream markdown-it-py issue text is prepared in the pull request description.
- 2026-12-06: Independent review approved after two rounds. The timing regressions run in one
  child process with a deadline, so a regression fails instead of hanging the test session.
  Pending: merge, then mark G1L-939 `Done`, and file the prepared upstream issue.
- 2026-12-06: Merged in PR #398 (`b013f0d`) and marked Done in Linear (G1L-939). The upstream
  report was not filed: it posts on the owner's behalf in an external project, so T182 carries it
  as an owner decision. Upstream drift guards are tracked in T183.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-939.
