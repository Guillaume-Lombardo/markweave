---
ticket: T184
linear_id: G1L-955
linear_url: https://linear.app/g1lom/issue/G1L-955/t184-cap-job-lease-recovery-attempts-and-fail-jobs-on-persistent
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T184 - Cap job lease recovery attempts and fail jobs on persistent errors

## Objective

When a worker lease expires, the job is claimed again with no attempt limit. If the job hits a
persistent repository error, for example an error message too long for its PostgreSQL column, it
is recovered and retried forever and keeps consuming worker capacity. Found by the security review
of PR #399.

## Acceptance criteria

- Forward conversion jobs have a configurable maximum number of lease recoveries, with a
  documented default.
- When the cap is reached, the job ends as failed with a stable error code and a user-safe
  message. The owner sees the failure through the existing job error contract.
- Logs and audit entries for the capped job are content-free.
- Integration tests in both storage profiles cover a job that fails persistently and reaches the
  cap, and a job that recovers once and then succeeds.
- Queue metrics or health output make capped jobs visible to operators.
- Canonical checks pass.

## Dependencies

- None.

## Blocking points

- The default cap is a workload-dependent value owned by T18 under section 14. Keep it
  configurable and record the provisional default.

## Implementation notes

Expired-lease reclaim is in `src/markweave/persistence/jobs/claims.py` (the `lease_expires_at <
now` branches). The forward lifecycle already clamps `error_message` to
`MAX_JOB_ERROR_MESSAGE_CHARACTERS`; the cap is defense in depth for any other persistent failure.
The reverse-job clamp is tracked separately (T186).

## Progress

- 2026-12-07: Created in Linear (G1L-955) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-07: Started implementation on `fix/t184-lease-recovery-cap`.
- 2026-12-07: Added a provisional default of three forward-lease requeues and the
  `lease_recovery_exhausted` terminal failure. Recovery uses the existing durable attempt
  counter. Added matching SQLite/files and PostgreSQL/S3 contracts, plus an owner-visible
  terminal-failure scenario in the final-image harness for both profiles.
- 2026-12-07: Applied review feedback on the forward worker. Limited configuration to 1,000
  requeues, documented clock synchronization and shutdown behavior, and separated exhausted
  job failures from requeue logs.
- 2026-12-07: Merged in PR #416 (`2871da7e`) after required checks; Done in Linear. Follow-ups:
  T200 (shutdown hand-back, database lease clock, race tests) and T201 (reverse-job recovery cap).

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-955.
