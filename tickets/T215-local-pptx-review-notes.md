---
ticket: T215
linear_id: G1L-988
linear_url: https://linear.app/g1lom/issue/G1L-988/t215-address-the-t196-local-pptx-security-review-notes
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T215 - Address the T196 local PPTX security review notes

## Objective

The security review of PR #435 (T196) passed with three informational notes. This ticket addresses
them.

1. `LocalConversionService._prepare_sources` in `src/markweave/conversion/local.py`: a combined DOCX
   and PPTX run prepares archive sources and Mermaid diagrams twice, with no cancellation or
   deadline checkpoint between the two preparations.
2. `src/markweave/templates/validation.py` reports "Word template contains an external
   relationship." for PowerPoint templates too.
3. PowerPoint image discovery (`presentation_images`) always uses the sanitize policy. The review
   found no impact; record the reasoning.

## Acceptance criteria

- A combined run checks the deadline and cancellation between the two preparations, or prepares
  shared sources once. A unit test covers cancellation between them.
- The external-relationship message names the template kind or uses neutral wording, and tests cover
  both template kinds.
- The image-discovery policy choice is documented in code or in this ticket, with a test if behavior
  changes.
- Canonical checks pass with the coverage gates met.

## Dependencies

- T196 - Add local PPTX conversion for the CLI and the GitHub Action (Done)

## Source

Security review of PR #435, informational notes.

## Progress

- 2026-12-08: Created in Linear (G1L-988) from the 2026-12-08 review and CI follow-up list.
- 2026-12-08: Started implementation on `fix/t215-local-pptx-review-notes`.
- 2026-12-08: Added cancellation and deadline checks between the two source preparations, a
  shared external-relationship message for DOCX and PPTX, and an explanation of the HTML
  policy used for image discovery. The focused unit and CLI integration tests, Ruff, and ty
  passed.
- 2026-12-08: The default Python suite passed 9,372 tests. Two tests affected by the
  temporary-directory layout passed on replay. Application branch coverage reached 90.60%.
- 2026-12-08: Merged in PR #463 (`facf498b`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-988.
