---
ticket: T207
linear_id: G1L-979
linear_url: https://linear.app/g1lom/issue/G1L-979/t207-let-operators-lift-the-blockquote-work-bound-and-add-real-payload
status: In Progress
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T207 - Let operators lift the blockquote work bound and add real-payload regressions

## Objective

T198 limits blockquote parsing by CPU time and by the amount of work per parse. Some valid
one-megabyte documents hit the work bound even when operators raise the timeout. Give operators
a way to accept legitimate documents that need more parsing work.

## Acceptance criteria

- Scale the work allowance with the timeout or derive it from a line-visit limit that operators
  can raise above 256. The one-megabyte documents from the review convert with raised limits.
- Document which setting raises each bound.
- Run a real-clock regression against the measured inputs at default limits in a private or
  CI-only location until upstream disclosure under T182. Record any exception in the pull request.
- Remove the stray leading `+` from each excerpt in `tests/blockquote_corpus.py`.
- Optionally share one blockquote budget per local CLI validation or remote packaging operation.

## Dependencies

- T198 - Bound quadratic markdown-it-py blockquote parsing in the service

## Implementation notes

The security review of PR #437 records the workloads and measurements. Follow T182's private
disclosure policy for those inputs.

Follow-up for the optional CLI scope: `markweave validate` and the bibliography path in remote
packaging still use per-parse defaults. Share a configured blockquote budget across each
operation in separate work.

## Progress

- 2026-12-08: Started implementation from the T198 squash commit on `main`.
- 2026-12-08: Linked the work allowance to the visit limit above 256 and documented the two
  settings. Unit tests check the default allowance and the larger allowance at 512 visits.
  Pandoc integration verifies rejection and successful DOCX conversion with a calibrated
  allowance and ordinary Markdown.
- 2026-12-08: Capped the visit setting at 65,536, documented sizing, and restored standalone
  final-image coverage at defaults. Added real-clock coverage for ordinary Markdown with
  configured limits and a raised-limit CLI check inside the final image. The exact review
  inputs still require qualification.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-979.
