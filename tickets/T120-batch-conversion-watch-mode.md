---
ticket: T120
linear_id: G1L-650
linear_url: https://linear.app/g1lom/issue/G1L-650/t120-add-batch-conversion-and-a-cli-watch-mode
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T120 - Add batch conversion and a CLI watch mode

## Objective

Convert many documents at once and regenerate outputs automatically while writing.

Created from the repository analysis accepted by the owner on 2026-10-09 (section: competitor features).

## Acceptance criteria

- CLI batch conversion of a directory or glob, through local mode and through the HTTP API, with bounded concurrency and a summary report.
- `--watch` regenerates outputs when the Markdown or referenced assets change (local mode).
- Server-side quotas and queue limits continue to apply to API batches.
- Unit, integration and E2E coverage.

## Dependencies

- T106 - Add local serverless CLI conversion

## Blocking points

- Sequencing: start only after the in-progress Composer iterations T89, T90 and T91 are Done (work-in-progress limit accepted on 2026-10-09). This is an ordering rule, not a Linear blocking relation.

## Implementation policy

- Continue after each document failure, report the outcome, and return a nonzero batch status if any document fails.
- Honor HTTP 429 and Retry-After using the existing authenticated API. Local watch mode debounces changes, confines reads to the watched root without following symlinks, and protects inputs from output writes.
- Skip mounted subtrees in local and HTTP batch input trees, including bind mounts, and report each relative mount path once. Skips alone do not fail a batch. A mount may be selected as the input root.
- Keep the web UI outside this change.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
- 2026-12-07: Started from main after verifying the delivery dependencies and green CI.
- 2026-12-07: Implemented and independently reviewed local and HTTP batches and debounced local watch. Verified mount exclusion and output alias protection, 393 focused Python tests, and rootless final-image scenarios for local and HTTP conversion in both storage profiles.

- Security review follow-up on PR #406 covers resilient discovery and watch scans, equivalent mount boundaries for HTTP batches, and explicit path resolution before descriptor-relative input walks.
- 2026-12-07: Security follow-up verified with 405 focused Python tests and rootless final-image scenarios for batch and watch plus HTTP conversion in both storage profiles. The follow-up review approved the delta.
- 2026-12-07: Merged in PR #406 (`90b3504`) and marked Done in Linear (G1L-650). Follow-ups:
  shared assets under the batch root in T187, and minor batch error and glob fixes in T188.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-650.
