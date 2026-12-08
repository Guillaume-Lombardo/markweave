---
ticket: T219
linear_id: G1L-992
linear_url: https://linear.app/g1lom/issue/G1L-992/t219-decide-on-cross-replica-composer-egress-slot-release-after
status: Backlog
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T219 - Decide on cross-replica Composer egress slot release after cancellation

## Objective

T202 makes `DELETE` wait up to 500 ms for the local egress slot of a cancelled Composer model step
before acknowledging cancellation. The wait covers only the replica that holds the slot. In a
multi-replica deployment, a call routed to another replica right after a confirmed cancellation can
still fail with `capacity_exhausted` while the first replica releases its slot.

Composer is feature-frozen by D16. Any change must be a bug fix, not a new capability. This ticket
records the owner decision.

## Decision needed

The owner chooses one option:

1. Accept the transient cross-replica `capacity_exhausted` as a documented limitation; the client
   retries.
2. Fix it as a bug: make the slot release or the wait observable across replicas (for example,
   through the shared store), within the D16 bug-fix rule.

## Acceptance criteria

- The owner decision is recorded in this ticket and, if it changes behavior or documentation, in the
  product specification.
- Option 1: the limitation is documented in the Composer operations documentation.
- Option 2: a fix with integration tests in both storage profiles and a final-image E2E test in the
  distributed profile covering cancel on one replica, then call on another.

## Dependencies

- T202 - Release the Composer egress slot before acknowledging cancellation (Done)

## Blocking points

- Owner decision required (D16 Composer freeze).

## Source

Review round 1 of PR #446.

## Progress

- 2026-12-08: Created in Linear (G1L-992) from the 2026-12-08 review and CI follow-up list.
  Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-992.
