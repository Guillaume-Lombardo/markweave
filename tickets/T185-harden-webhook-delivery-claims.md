---
ticket: T185
linear_id: G1L-956
linear_url: https://linear.app/g1lom/issue/G1L-956/t185-harden-webhook-delivery-claims-leases-and-special-address
status: Backlog
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T185 - Harden webhook delivery claims, leases, and special-address blocking

## Objective

Address the low-severity findings from the security re-check of PR #397 (T116) and confirm that
the D9 special-purpose destination blocklist is complete.

Findings:

- A claim scans the whole due backlog instead of a bounded, ranked set.
- A queued attempt can still send after its lease has expired.
- Deleting and recreating an endpoint wins the fairness tie-break.
- Discarded rows still consume delivery slots.
- A purge failure blocks later claims.
- Claimed attempts are not released when the executor shuts down.

## Acceptance criteria

- Claims read a bounded, ranked set backed by a partial index (for example `DISTINCT ON` per
  endpoint).
- An attempt checks its lease deadline before sending and does not send after expiry.
- Endpoint recreation does not jump the fairness order.
- Discarded rows do not count against slots, and a purge failure does not block claims.
- Executor shutdown releases claimed attempts.
- The special-purpose blocklist covers every IPv4 and IPv6 range D9 requires, with one test per
  range.
- Integration tests cover each change in both storage profiles. Canonical checks pass.

## Dependencies

- T116 - Add signed job-completion webhooks

## Blocking points

- None.

## Implementation notes

Source: #397 re-check LOW findings and the "D9 special-address blocklist in T116" note from the
2026-12-07 follow-up list. Tie-break idea: order by `coalesce(created_at, owner last_served_at)`.

## Progress

- 2026-12-07: Created in Linear (G1L-956) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-956.
