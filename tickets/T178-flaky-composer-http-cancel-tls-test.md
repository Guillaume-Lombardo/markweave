---
ticket: T178
linear_id: G1L-949
linear_url: https://linear.app/g1lom/issue/G1L-949/t178-fix-the-flaky-composer-http-cancellation-tls-integration-test
status: Backlog
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T178 - Fix the flaky Composer HTTP cancellation TLS integration test

## Objective

`tests/integration/composer/test_model_step_http_tls.py::test_http_cancel_reaches_sql_and_private_tls_without_late_proposal`
failed on PR #394 (run 47673429708) for a reason unrelated to that change. Flaky tests slow down
merges and hide real failures.

## Acceptance criteria

- The root cause is documented with evidence from the failing run or a local reproduction.
- The test synchronizes on observable events instead of timing, and passes repeatedly under
  `heavy` load.
- If the cause is a product defect, the fix is a minimal bug fix with a regression test.
- Canonical checks pass.

## Dependencies

- None.

## Blocking points

- Composer is feature-frozen by D16. This ticket is admissible only as a test or bug fix under the
  freeze rule in section 3.7 of the product specification. It adds no capability.

## Implementation notes

Failure seen on GitHub Actions run 47673429708 for PR #394 (T117). Start from the job log, then
rerun the single test in a loop under `heavy` to estimate the failure rate before and after the
fix.

## Progress

- 2026-12-07: Created in Linear (G1L-949) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-949.
