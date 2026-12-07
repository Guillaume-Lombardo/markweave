---
ticket: T171
linear_id: G1L-933
linear_url: https://linear.app/g1lom/issue/G1L-933
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T171 - Stop rejecting harmless links, remote images, archive extras and common image formats

## Objective

Implement D18 and D19 for forward conversion while preserving the existing security boundaries.

## Acceptance criteria

- Replace remote HTTP(S) images with alt text and a link where permitted by D18. Prove that the
  service never fetches them. Validate `mailto:` and `tel:` links in source and the PDF URI
  audit, neutralize relative file links where required, and strip local image queries and
  fragments. Give an actionable error for missing or unapproved image references.
- Apply D19's ZIP entrypoint precedence and discard rules, retaining approved D6 bibliographies.
  When neither root entrypoint rule applies, accept the archive's sole non-ignored Markdown file.
  Count and scan ignored entries without extracting them. Normalize only referenced images
  and preserve traversal, symlink, encryption, compression-ratio, and hard-limit enforcement.
- Preserve the first frame of animated GIF and WebP within existing decode limits. Support the
  approved SVG units and harmless DOCTYPE handling, and downscale oversized SVG under D17.
- Strip a UTF-8 BOM, transcode BOM-marked UTF-16, reject other encodings with a clear message,
  and accept `.markdown` and `.mkd` filenames. Apply the confirmed large-archive per-member and
  DOCX-to-PDF limits within hard ceilings.
- Surface warnings through D17 in the API, browser, and CLI.
- Cover each relaxed rule with unit, security, and integration tests. Add golden and final-image
  E2E coverage for a README-style document with badges, email links, and a macOS ZIP.

## Dependencies

- T170 - Record the December 2026 security-practicality council decisions in the specification

## Progress

- 2026-12-06: Scoped D18 and D19 implementation. T172 owns Mermaid output downscaling under D20.
- 2026-12-06: Cover Windows-share and UNC targets in Markdown links, HTML anchors, reference definitions, autolinks, and the PDF URI audit under D18.
- 2026-12-06: Implemented forward input preparation, shared hyperlink validation, and README conversion coverage.
- 2026-12-06: Preserved the sole Markdown file fallback for forward ZIP imports, including nested entrypoints.
- 2026-12-06: Merged in PR #399 (`1de9b6e`) and marked Done in Linear (G1L-933). The job lease
  recovery cap found by its security review is tracked in T184.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-933.
