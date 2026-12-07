---
ticket: T186
linear_id: G1L-957
linear_url: https://linear.app/g1lom/issue/G1L-957/t186-clamp-reverse-conversion-job-error-messages
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T186 - Clamp reverse-conversion job error messages

## Objective

The reverse-conversion repository stores `error_message` without the length clamp that forward
jobs apply. A message longer than the 1,024-character column fails on PostgreSQL and can leave the
job retrying.

## Acceptance criteria

- Reverse-job failures clamp `error_message` to `MAX_JOB_ERROR_MESSAGE_CHARACTERS`, as forward
  jobs do.
- Unit tests and integration tests in both storage profiles (SQLite/files and PostgreSQL/S3)
  cover an over-long message.
- No other behavior changes.

## Dependencies

- None.

## Blocking points

- Reverse conversion (2md) is feature-frozen by D15/D16. This ticket is admissible only as a bug
  fix under the freeze rule in section 3.7 of the product specification.

## Implementation notes

Code: `src/markweave/persistence/reversion_jobs/repository.py`, `fail()` (around line 737).
Forward reference: `src/markweave/persistence/jobs/lifecycle.py` line 137. Related defense in
depth: T184.

### Separate follow-up

Reverse lease recovery has a per-call batch limit and still requeues an eligible job indefinitely.
Add a per-job retry cap comparable to T184 (#416), preserving the reverse broker termination-proof
requirement.

## Progress

- 2026-12-07: Created in Linear (G1L-957) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-07: Started implementation on `fix/t186-clamp-reverse-job-errors`.
- 2026-12-07: Applied the shared column limit when persisting a failure. The common unit,
  SQLite, and PostgreSQL contract verifies the exact Unicode prefix, durable failed state,
  and absence of lease requeue. The final-image reverse corpus checks the owner-visible
  message length for the existing safe error categories.
- 2026-12-07: All 85 focused tests passed. The independent review approved in one round.
- 2026-12-07: The canonical local run passed 8,416 tests with 90.15% branch coverage.
  The two SIGINT cases that failed under `heavy` passed after resetting SIGINT in the runner.
- 2026-12-07: Merged in PR #421 (`8b1dd958`) after required checks; Done in Linear. The reverse-job
  lease recovery cap noted above is T201.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-957.
