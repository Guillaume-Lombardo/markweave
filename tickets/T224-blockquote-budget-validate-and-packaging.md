---
ticket: T224
linear_id: G1L-997
linear_url: https://linear.app/g1lom/issue/G1L-997/t224-share-one-blockquote-budget-per-cli-validation-and-remote
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T224 - Share one blockquote budget per CLI validation and remote packaging operation

## Objective

T198 and T207 bound markdown-it-py blockquote parsing with a visit limit, a weighted work allowance,
and a CPU-time budget that operators can raise. Forward requests, worker jobs, and local conversion
share CPU time per operation. Each parse tracks visits to its own physical lines and computes its
work allowance from the length of the source being parsed. Apply the same rules to
`markweave validate` and CLI packaging, including bibliography discovery in the shared packager.
This was the optional item of T207.

## Acceptance criteria

- `markweave validate` and remote packaging share one CPU budget per operation. Both honor the
  service's configured limits and keep line visits and weighted work accounting per parse.
  Packaging reports blockquote complexity with the same diagnostic code as validation.
- Unit tests cover the shared CPU budget, fresh per-parse counters, and configuration parity.
  A real-clock regression with generated fixtures shows bounded refusal at default limits and
  success with raised limits.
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
- 2026-12-08: Addressed review R1 by sharing the service's Pydantic field definitions with
  the CLI and preserving the blockquote complexity code in packaging. Verified shared CPU
  time and per-parse accounting, 514 targeted tests, Ruff, ty, and an isolated packaging install.
- 2026-12-08: Merged in PR #462 (`bdf35734`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-997.
