---
ticket: T105
linear_id: G1L-624
linear_url: https://linear.app/g1lom/issue/G1L-624/t105-allow-a-sanitized-inline-html-subset
status: Done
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
- 2026-12-06: Started implementing HTML translation, engine validation, and strict mode.
- 2026-12-06: Implemented source-mapped CommonMark translation and bounded, streaming Pandoc
  AST validation. Reused the T112 filter pipeline and the existing Markdown destination policy.
- 2026-12-06: Added client packaging parity, engine goldens, and final-image workflow assertions
  for warning-bearing conversions and both rejection paths.
- 2026-12-06: Independent review approved the implementation after the quoted-list and YAML
  source-offset regressions were verified with the pinned reader and shared browser fixture.
- 2026-12-06: Preserved Markdown code delimiters and post-translation slide validation.
  Shared escaped-pipe projection per table row. Comment removal preserves literal angles,
  existing autolinks, and native equations in paragraphs and tables. Downstream conversion
  stages reject residual HTML.
- 2026-12-06: Chained the strict-option migration after the scoped API token migration.
  Verified that the upgrade and downgrade preserve the API token tables and SQLite triggers.
- 2026-12-06: Merged in PR #389 (`725b4c9`) and marked Done in Linear (G1L-624). Remaining false
  rejections and over-escaping cases are tracked in T176.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-624.
