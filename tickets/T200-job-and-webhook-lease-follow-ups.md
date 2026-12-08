---
ticket: T200
linear_id: G1L-972
linear_url: https://linear.app/g1lom/issue/G1L-972/t200-follow-up-on-job-and-webhook-lease-recovery-and-clocks
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T200 - Follow up on job and webhook lease recovery and clocks

## Objective

T184 capped forward-job lease recovery and T185 hardened webhook delivery claims. Their reviews left
lease, clock, and test follow-ups.

## Acceptance criteria

Forward jobs (T184):

- Graceful worker shutdown hands a leased job back without consuming a recovery attempt.
- Lease expiry is computed from database time, or the clock-synchronization requirement is
  documented and checked, so worker clock skew cannot expire or extend leases.
- PostgreSQL integration tests cover heartbeat versus failing recovery and cancellation versus
  failing recovery races.

Webhooks (T185):

- Backlog expiry discards all expired due rows of an endpoint in one statement, so
  `_require_backlog_room` does not lag behind the backlog.
- Webhook lease times use the database clock, or `docs/webhooks.md` documents the
  clock-synchronization requirement.
- The DNS rebinding test asserts that the pinned address is the one connected to.
- `_ranked_candidates` gets a name that matches what it returns.
- The upgrade guide notes that migration `20261207_36` creates its index without `CONCURRENTLY` and
  what that means for large tables.

Common:

- Unit, SQLite and PostgreSQL integration tests cover each behavior change; a final-image E2E test
  covers graceful worker shutdown with a leased job in both profiles.
- Canonical checks pass.

## Dependencies

- T184 - Cap job lease recovery attempts and fail jobs on persistent errors
- T185 - Harden webhook delivery claims, leases, and special-address blocking

## Blocking points

- None.

## Implementation notes

Source: 2026-12-07 follow-up list (T184 follow-up and tests; T185 follow-ups).

## Progress

- 2026-12-07: Created in Linear (G1L-972) from the 2026-12-07 owner-decision and follow-up
  tracking sync. Not started.
- 2026-12-08: Implemented fenced forward-job hand-back on graceful shutdown and database-clock
  lease expiry. Migration `20261208_39` tracks voluntary releases separately from the durable
  attempt number. Added SQLite and PostgreSQL queue coverage, PostgreSQL lock-race tests,
  and a final-image shutdown scenario for both profiles.
- 2026-12-08: Bulk-discarded expired due webhook deliveries per endpoint before checking
  manual backlog capacity. Documented webhook clock synchronization and the PostgreSQL index
  build during upgrade. Tested the actual socket destination in the DNS rebinding regression.
- 2026-12-08: Verified graceful shutdown and completion on the rootless final image in both
  profiles. Verified both PostgreSQL lock races and the distributed final-image smoke workflow.
- 2026-12-08: Accepted risk. A job that repeatedly causes a worker to receive `SIGTERM` can be
  handed back indefinitely because graceful releases do not consume the T184 recovery budget.
- 2026-12-08: Merged in PR #443 (`d5691383`) after required checks; Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-972.
