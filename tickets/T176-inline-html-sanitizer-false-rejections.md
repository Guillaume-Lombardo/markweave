---
ticket: T176
linear_id: G1L-947
linear_url: https://linear.app/g1lom/issue/G1L-947/t176-fix-the-remaining-inline-html-sanitizer-false-rejections
status: Backlog
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T176 - Fix the remaining inline HTML sanitizer false rejections

## Objective

The T105 inline HTML sanitizer still rejects or over-escapes a few harmless inputs. It fails
closed, so this is not a security issue, but users get errors or noisy output on valid Markdown.

Known cases:

- `$a<c+ <!---->onx$` is rejected although it contains no active markup.
- `$$a<<!---->b $$` is escaped more than needed.
- A blockquote prefix `>` resets the open-tag automaton, so valid HTML inside a quote is rejected.

## Acceptance criteria

- Each known case converts without rejection, and the output escapes only what the amended D3
  sanitize policy requires.
- Active markup and unsafe attributes in the same contexts (math, comments, blockquotes) are still
  rejected. Security tests cover each context.
- Unit tests cover each case. One integration or golden case covers HTML inside a blockquote.
- Canonical checks pass.

## Dependencies

- T105 - Allow a sanitized inline HTML subset
- T174 - Replace markdown-it open-tag regex to remove exponential backtracking

## Blocking points

- None.

## Implementation notes

Source: T105 review leftovers and a T105 review nit (fail closed), merged into one ticket during
the 2026-12-07 tracking sync. Relevant code: `src/markweave/conversion/markdown_html.py` (linear
automaton and rules) and the HTML policy sanitizer used by forward conversion.

## Progress

- 2026-12-07: Created in Linear (G1L-947) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-947.
