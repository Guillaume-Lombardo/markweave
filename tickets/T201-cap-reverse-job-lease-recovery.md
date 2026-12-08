---
ticket: T201
linear_id: G1L-973
linear_url: https://linear.app/g1lom/issue/G1L-973/t201-cap-reverse-conversion-job-lease-recovery-attempts
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T201 - Cap reverse-conversion job lease recovery attempts

## Objective

Reverse-conversion lease recovery has a per-call batch limit but no per-job cap: a persistent
repository error requeues an eligible job forever. T184 fixed this for forward jobs. Apply the same
cap to reverse jobs.

## Acceptance criteria

- Reverse lease recovery counts attempts per job and fails the job with a stable, content-free error
  code once a configurable cap is reached, like T184.
- The reverse broker termination-proof contract (T70/T71) is preserved: an expired attempt with a
  committed create intent is neither requeued nor failed before its termination proof is durable,
  and an attempt without a create intent recovers without a proof, as today. Tests cover both
  recovery branches.
- Logs separate exhausted-job failures from requeues.
- Unit tests, SQLite and PostgreSQL integration tests (including a persistent repository error), and
  a final-image E2E recovery test cover the cap.
- Canonical checks pass.

## Dependencies

- T184 - Cap job lease recovery attempts and fail jobs on persistent errors
- T186 - Clamp reverse-conversion job error messages
- T71 - Add persistent reverse-conversion jobs and API

## Blocking points

- Reverse conversion is feature-frozen by D15/D16; this is admissible as a bug fix.

## Implementation notes

Source: G1L-957 (T186) "Separate follow-up" note and the 2026-12-07 follow-up list.

## Progress

- 2026-12-07: Created in Linear (G1L-973) from the 2026-12-07 owner-decision and follow-up
  tracking sync. Not started.
- 2026-12-08: Started implementation on `fix/t201-reverse-lease-recovery-cap`.
- 2026-12-08: Added the optional `MARKWEAVE_REVERSION_WORKER_MAX_LEASE_RECOVERIES` setting
  (provisional default 3, range 0 to 1,000) and reused the stable `lease_recovery_exhausted` code
  with a reverse-specific message. Recovery uses the durable reverse attempt counter. Expired
  attempts with a create intent stay gated on a durable termination proof. Cancellation wins over
  exhaustion. Each exhausted job emits a job-scoped `reversion_job_processing_failed` log and a
  failure metric. The requeue count and the recovery-completed log exclude exhausted jobs.
- 2026-12-08: Added unit tests, a shared SQLite/PostgreSQL repository contract covering both
  termination-proof branches and a persistent publication error, and real Unix-broker supervisor
  tests. Added an owner-visible reverse exhaustion scenario to the final-image E2E harness for both
  profiles.
- 2026-12-08: Applied review feedback. The final-image seed now selects the persisted broker
  principal whatever its reconciliation state, since a restarted worker can hold an incomplete
  reconciliation. Its test covers the takeover. The shared contract now drives two rejected
  publications through the cap and keeps the missing-proof case as a separate scenario.
- 2026-12-08: Applied round-2 review feedback. The final-image harness now polls the reverse
  failure right after the restart, within 180 seconds, before the 60-second retention can expire
  it. The broker stability check runs only afterwards.
- 2026-12-08: Applied round-3 review feedback. The 60-second E2E retention stays, because the
  reverse expiry scenario relies on it and distributed workers keep the settings they were created
  with. Both lease-cap verifiers now read the direct API as soon as it is ready, concurrently and
  before the router readiness probe. A stubbed harness test covers a slow router and failure
  propagation.
- 2026-12-08: Applied round-4 review feedback. Recovery overwrites a job's retention deadline when it
  fails the job, so the seed cannot extend it. The final-image check no longer races cleanup. It
  accepts a failed or already expired job and requires the unchanged seeded attempt. It also
  requires exactly one job-scoped `lease_recovery_exhausted` record in the recovering runtime's
  container log. A requeue never emits that record. The concurrent verification hook is removed,
  and both verifiers run sequentially after the runtime switch again. Unit tests cover a failed
  job, an expired job and each rejected outcome.
- 2026-12-08: Applied round-5 review feedback. The forward (T184) lease-cap verifier now matches
  the reverse one, so a slow router readiness probe can no longer abort the shard. Its seed records
  the seeded attempt. It accepts an expired job only with that attempt unchanged and exactly one
  job-scoped `lease_recovery_exhausted` record. In distributed mode the record is counted across
  the logs of both forward workers. A missing record reports that the container log may have been
  rotated. A test-owned log sink was not added: the owner judged log eviction not credible for a
  record read within minutes in a fresh CI container.
- 2026-12-08: Merged in PR #440 (`ea8fcd1c`) after required checks; Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-973.
