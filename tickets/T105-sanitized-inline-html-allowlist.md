---
ticket: T105
linear_id: G1L-624
linear_url: https://linear.app/g1lom/issue/G1L-624/t105-allow-a-sanitized-inline-html-subset
status: Backlog
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T105 - Allow a sanitized inline HTML subset

## Objective

Accept common harmless HTML in real Markdown by translating approved elements and preserving
other safe text under D3.

Created from the repository analysis accepted by the owner on 2026-10-09 (section: what to change, item 3).

## Acceptance criteria

- Apply amended D3 before Pandoc. Remove complete comments after the Marp notes and directives
  pass for PPTX, translate the approved formatting elements, and route HTML images, links, and
  anchors through the Markdown policies. Unwrap presentational containers and escape other
  tag-like text with the required warnings. Preserve code and autolinks.
- Reject active markup and attributes, decoded unsafe URI values, raw format attributes, and
  failures of either the Markdown reparse or Pandoc AST checks. Support the default sanitize
  policy, the reject policy, and the per-job and CLI strict option. Surface warnings through D17.
- Security tests cover attribute injection, nesting, entity and encoding bypasses, unclosed
  tags and comments, and code spans/blocks.
- Golden DOCX/PDF/PPTX cases cover each approved element, including pipe-table breaks and PPTX
  horizontal rules. Cover the primary and rejection paths in integration and final-image E2E.
- Update `docs/pandoc-docx.md`.

## Dependencies

- T96 - Approve the 2026-10 scope changes in the product specification
- T170 - Record the December 2026 security-practicality council decisions in the specification

## Blocking points

- Decision D3 as amended in specification section 3.7.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
  Not started.
- 2026-12-06: Aligned acceptance with amended D3 under T170.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-624.
