---
ticket: T218
linear_id: G1L-991
linear_url: https://linear.app/g1lom/issue/G1L-991/t218-tighten-the-composer-cancellation-egress-tests-from-the-t202
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T218 - Tighten the Composer cancellation egress tests from the T202 review

## Objective

Round 1 of the review of PR #446 (T202) passed with three test nits (6 to 8). Composer is
feature-frozen by D16, so this ticket changes tests only and adds no capability.

- Nit 6: share one `_store` helper between the cancellation tests instead of duplicating it.
- Nit 7: assert deterministically that the egress slot is free after `DELETE`, instead of relying on
  timing.
- Nit 8: add an HTTP-level test for the 503 response when the bounded wait for egress release times
  out.

## Acceptance criteria

- The three nits are addressed in tests, in both storage profiles where the tests already run in
  both.
- No product behavior changes. If a test exposes a product bug, it is fixed as a D16-admissible bug
  fix with a regression test.
- The T178 TLS cancellation test stays stable; canonical checks pass.

## Dependencies

- T202 - Release the Composer egress slot before acknowledging cancellation (Done)

## Source

Review round 1 of PR #446, nits 6 to 8.

## Progress

- 2026-12-08: Created in Linear (G1L-991) from the 2026-12-08 review and CI follow-up list.
  Not started.
- 2026-12-08: Started the T202 cancellation-test follow-up on
  `fix/t218-composer-cancel-egress-tests`.
- 2026-12-08: Shared the two-profile HTTP test fixture and verified that DELETE releases the
  egress slot before success. Added coverage for the 503 retry response and durable cancellation
  with the slot held. Passed 47 targeted tests, five runs of each TLS case in both profiles,
  and the Ruff and ty checks.
- 2026-12-08: Addressed PR #461 review R1 by checking the egress permit at runner return and
  verifying that the configured positive wait expires before HTTP 503. Reproduced both
  regressions in memory and confirmed their tests fail in both storage profiles.
- 2026-12-08: Merged in PR #461 (`9bed0e3e`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-991.
