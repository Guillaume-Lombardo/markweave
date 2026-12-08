---
ticket: T224
linear_id: G1L-997
linear_url: https://linear.app/g1lom/issue/G1L-997/t224-share-one-blockquote-budget-per-cli-validation-and-remote
status: In Progress
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T224 - Share one blockquote budget per CLI validation and remote packaging operation

## Objective

T198 and T207 bound markdown-it-py blockquote parsing with a visit limit, a weighted work allowance,
and a CPU-time budget that operators can raise. Forward requests, worker jobs, and local conversion
share one configured budget per operation. `markweave validate` and the bibliography path in remote
packaging still use per-parse defaults: they ignore the operator settings and reset the budget on
each parse. This was the optional item of T207.

## Acceptance criteria

- `markweave validate` and remote packaging share one blockquote budget per operation and honor the
  configured limits.
- Unit tests show that the budget is shared across parses; a real-clock regression with generated
  fixtures shows bounded refusal at default limits and success with raised limits.
- Documentation of the blockquote settings lists these paths.

## Dependencies

- T207 - Let operators lift the blockquote work bound and add real-payload regressions (Done)
- T198 - Bound quadratic markdown-it-py blockquote parsing in the service (Done)

## Source

T207 optional scope, recorded in its mirror.

## Progress

- 2026-12-08: Created in Linear (G1L-997) from the 2026-12-08 review and CI follow-up list.
  Not started.
- 2026-12-08: Started implementation on `fix/t224-shared-blockquote-budget`.
- 2026-12-08: Shared the configured CPU budget across one validation invocation or one
  client-side packaging operation, including bibliography discovery in the shared packager.
  The 358 targeted tests and all Ruff and ty checks passed. Added a final-image test for CI.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-997.
