---
ticket: T201
linear_id: G1L-973
linear_url: https://linear.app/g1lom/issue/G1L-973/t201-cap-reverse-conversion-job-lease-recovery-attempts
status: Backlog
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

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-973.
