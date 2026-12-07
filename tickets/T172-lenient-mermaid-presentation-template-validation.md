---
ticket: T172
linear_id: G1L-934
linear_url: https://linear.app/g1lom/issue/G1L-934
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T172 - Make Mermaid, presentation and template validation lenient and locate every diagnostic

## Objective

Implement D20 for Mermaid, presentations, templates, and validation diagnostics.

## Acceptance criteria

- Strip Mermaid init directives and front matter keys other than `title`, and skip empty
  blocks, with warnings. Lock configuration `secure` keys, keep count, size, and time limits,
  name the diagram index and line for syntax and render failures, and downscale oversized
  rendered PNGs proportionally under D17 with a warning.
- Unwrap unsupported PPTX fenced divs with warnings and treat `.page-break` as a slide break.
  Apply D17 limits and safe validation reasons in presentation-plan previews and carry plan
  warnings into job warnings.
- Allow only approved external hyperlinks, remove `attachedTemplate` with a warning, and
  ignore unused non-Latin DOCX theme script fonts. Name the missing style, font, or layout in
  template validation errors.
- Give every validation error and warning a content-free category and `line:column` when known.
  Reject invalid YAML front matter with a line-located, actionable message. Surface warnings
  through D17 in the API, browser, and CLI.
- Prove external images, OLE, frames, subdocuments, macros, and Mermaid configuration overrides
  remain blocked. Add unit, security, integration, golden, and final-image E2E coverage.

## Dependencies

- T170 - Record the December 2026 security-practicality council decisions in the specification

## Progress

- 2026-12-06: Scoped D20 implementation, including Mermaid output downscaling.
- 2026-12-06: Implemented D20 preprocessing and diagnostics for Mermaid, PowerPoint plans,
  and forward-conversion templates. Added coverage for located warnings, D17 confirmation and
  resizing, engine-safe template relationships, and final-image CLI and browser workflows.
- 2026-12-06: Merged in PR #396 (`957b017`) and marked Done in Linear (G1L-934).

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-934.
