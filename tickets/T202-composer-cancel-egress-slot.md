---
ticket: T202
linear_id: G1L-974
linear_url: https://linear.app/g1lom/issue/G1L-974/t202-release-the-composer-egress-slot-before-acknowledging
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T202 - Release the Composer egress slot before acknowledging cancellation

## Objective

With SQLite, Composer can confirm a model-step cancellation while the TLS exchange still holds its
egress slot. An immediate next call can then fail with `capacity_exhausted`. T178 fixed the flaky
test only; the transient product behavior remains.

## Acceptance criteria

- Evaluate and, if safe, release the egress slot (or wait for its release) before cancellation is
  acknowledged, so a call made right after a confirmed cancellation does not fail for capacity.
- No late proposal is persisted after cancellation, as today.
- Integration tests in both storage profiles cover cancel-then-call; a final-image E2E test covers
  cancellation followed by a new model step.
- Canonical checks pass, and the T178 test stays stable.

## Dependencies

- T178 - Fix the flaky Composer HTTP cancellation TLS integration test
- T173 - Extract Composer egress transport and secret cipher into a shared module

## Blocking points

- Composer is feature-frozen by D16; this is admissible as a bug fix.

## Implementation notes

Source: T178 investigation (2026-12-07 follow-up list).

## Progress

- 2026-12-07: Created in Linear (G1L-974) from the 2026-12-07 owner-decision and follow-up
  tracking sync. Not started.
- 2026-12-08: Kept the durable cancellation fence and bounded the wait for local egress release
  to 500 ms before acknowledging DELETE. The TLS integration scenario now starts a replacement
  while the cancelled reply is still held in both storage profiles. The final-image scenario
  submits the replacement directly after DELETE and verifies the stored proposals and revisions.
- 2026-12-08: Passed both storage integrations and ten standalone repetitions of the T178 TLS
  regression. Application branch coverage reached 90.37%, with all 29 changed executable lines
  covered. Reran the broker and CI validator after isolating their temporary fixture paths.
- 2026-12-08: Passed the restored-backup Composer scenario on the final rootless images for
  standalone and distributed. The full local E2E shard stopped earlier at the reverse CLI login
  prompt, so the Composer diagnostic ran the restored-backup scenario directly after seeding.
- 2026-12-08: Merged in PR #446 (`d7be47b1`) after required checks; Done in Linear. Review nits 6 to
  8 are tracked in T218; the cross-replica slot release decision is tracked in T219.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-974.
