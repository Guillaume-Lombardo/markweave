---
ticket: T176
linear_id: G1L-947
linear_url: https://linear.app/g1lom/issue/G1L-947/t176-fix-the-remaining-inline-html-sanitizer-false-rejections
status: Done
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
- 2026-12-07: Started. Reproduced on `main` (`3bb69a2`): `$a<c+ <!---->onx$` was rejected
  (`html_active_attribute`) because the malformed-tag tail scan read `onx` as an event handler
  once the comment was removed, `$$a<<!---->b $$` became `$$a&lt;b $$` (Pandoc keeps `&lt;`
  literally inside TeX), and a tag continued on a blockquote line was read against the document
  text, so the `>` quote marker closed it and its remaining attributes leaked into the text.
- 2026-12-07: Implemented. Inside math, `<name` followed by a math operator is a comparison
  unless markdown-it or the service grammar reads a complete tag there, which is still validated.
  The joined-angle check after comment removal mirrors the last-operand rule. In a blockquote, tags are read from the inline text and their
  end is mapped back to the document, and HTML code content drops the quote markers. Unit,
  security, and linearity tests; Pandoc integration tests; a blockquote case in the HTML policy
  golden corpus; and a final-image E2E conversion of the reported cases.
- 2026-12-07: Review round 1 fixes. The last-operand rule now compares with the end of the
  equation's last content, computed once per equation on the inline text and mapped through the
  edits, so an indented `>` is no longer read as a quote marker and many joined angles in one
  equation stay linear. A literal comparison that a removed comment joins to a tag on the next
  line is escaped instead of rejected, and quote markers of continuation lines no longer end a
  tag when a joined angle is classified.
- 2026-12-07: Review rounds 2 and 3 and the final security pass. Quoted math lines are read through
  the parser's inline positions instead of a quote-marker pattern, only a quote that can open an
  attribute value forces escaping, and an edit after the closing delimiter is checked against a
  comparison kept in the equation. Known limits (over-escaping with a warning, already escaped on
  `main`): a comment-only line inside quoted math, and a quote marker on a paragraph line after the
  equation. Follow-ups: these limits, backticks in display math, and pre-existing second-layer
  catches found by fuzzing (unbalanced `](` destinations, multi-line comments).
- 2026-12-07: Independent security review fixes. A comment-only line inside quoted math could leave
  a quote marker between `=` and an attribute value, so the sanitizer kept a comparison that
  markdown-it read as a tag with `onclick` (only the second layer refused it, as on `main`); the
  value-quote check now skips quote markers at line starts and any space markdown-it accepts. A
  quoted tag whose end cannot be mapped to the document is escaped instead of re-read from the
  document text. An unfinished quoted tag with active attributes on a later line stays rejected,
  as outside a blockquote: limiting that check to the first line reopened validation gaps (tags
  markdown-it completes across lines) and a quadratic line search in review, so it was reverted.
  Further follow-ups: an unquoted attribute value containing a no-break space is rejected (also
  outside quotes on `main`), and a joined math angle can be escaped when a later Markdown block
  holds `=` and a quoted value across a quote marker.
- 2026-12-07: Merged in PR #417 (`0a4cf96a`) after required checks; Done in Linear. Remaining
  follow-ups are T205.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-947.
