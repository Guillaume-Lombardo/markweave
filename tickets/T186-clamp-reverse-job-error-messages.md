---
ticket: T186
linear_id: G1L-957
linear_url: https://linear.app/g1lom/issue/G1L-957/t186-clamp-reverse-conversion-job-error-messages
status: Backlog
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
- Unit tests and a PostgreSQL integration test cover an over-long message.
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

## Progress

- 2026-12-07: Created in Linear (G1L-957) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-957.
