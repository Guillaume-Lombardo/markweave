---
ticket: T178
linear_id: G1L-949
linear_url: https://linear.app/g1lom/issue/G1L-949/t178-fix-the-flaky-composer-http-cancellation-tls-integration-test
status: Done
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

[CI run 47673429708, attempt 1](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47673429708/job/146157647522)
failed while waiting for the second model step to complete. The test read the durable
`cancelled` state and submitted the next step while the cancelled HTTPS exchange could still
hold the only egress slot. A local run of the original test held the real exchange at teardown
until the next step failed and confirmed `failed / capacity_exhausted` in SQL.

The test observes the worker's terminal notification before submitting the next step. It
expects the real egress call to raise `EgressCancelledError` while the TLS fixture still holds
the response, then verifies that the cancelled step has no proposal and a fresh step can
publish one. The final phase holds a separate TLS response to exercise intentional saturation.

In the local `heavy` environment, Python and its child process inherited `SIGINT` as
`SIG_IGN`, and the child survived sending itself `SIGINT`. The two SIGINT cases in
`tests/integration/test_local_test_services_lifecycle.py` require the normal Python interrupt
handler. Running `heavy env --default-signal=INT uv run pytest …` restores it for the test
process tree. All six lifecycle tests passed with that invocation, including both SIGINT cases.

## Progress

- 2026-12-07: Created in Linear (G1L-949) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-07: Started investigating the hosted failure and the TLS fixture lifecycle.
- 2026-12-07: Reproduced the slot race, replaced status polling with worker completion
  notifications, and passed all 25 targeted Composer TLS and egress tests.
- 2026-12-07: Passed 200 executions under `heavy` and 200 more with the test and a
  busy process pinned to the same CPU. The independent review approved in one round.
- 2026-12-07: Ruff, ty, and the 16 JavaScript tests passed. The default local Python
  selection passed 8,417 tests and both coverage gates. Its CI validator encountered a
  generated Python fixture under the worktree and passed when checked with those fixtures
  outside the source tree. The full engine suite requires Pandoc, Mermaid/Chromium, and
  LibreOffice, which are unavailable locally.
- 2026-12-07: Merged in PR #423 (`cf14e2dd`) after required checks; Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-949.
