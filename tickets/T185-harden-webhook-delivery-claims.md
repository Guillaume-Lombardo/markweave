---
ticket: T185
linear_id: G1L-956
linear_url: https://linear.app/g1lom/issue/G1L-956/t185-harden-webhook-delivery-claims-leases-and-special-address
status: Done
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
- 2026-12-07: Started implementation on `fix/t185-webhook-delivery-hardening`.
- 2026-12-07: Claims now rank one due head per idle endpoint through the partial index
  `ix_webhook_deliveries_active` (migration `20261207_36`, index-only, existing rows unchanged),
  read a bounded window, and walk it until the free slots are leased. Discarded, expired, failed,
  or locked candidates take no slot, and a disabled endpoint's due deliveries are discarded
  together. Owner ties use `max(coalesce(last_attempt_at, created_at))`, then due time and
  delivery ID, so endpoint recreation never moves an owner forward. Expiry moved to bounded
  maintenance batches (`ix_webhook_deliveries_pending_age`, `SKIP LOCKED`) with a per-candidate
  check at lease time. The dispatcher refuses to start an attempt that could not finish inside
  its lease and hands it back unsent, a failed maintenance run no longer blocks claims, and
  stopping releases attempts still queued in the executor. The D9 blocklist already covered every
  required range; added one parametrized security test per range (refusal with every private
  range open, every IPv6 transition form, URL literals, and DNS rebinding per attempt). New
  contracts run in both storage profiles, including query-plan checks for the partial indexes.
  No new user-visible workflow: the existing final-image webhook workflow covers delivery in both
  profiles.
- 2026-12-07: Review round 1 fixes. The in-flight probe uses `ix_webhook_deliveries_leased` on
  `(endpoint_id, lease_expires_at)` and reads only leased rows, so a large pending backlog is
  never scanned. The ranked selection reads each head's due time through the same index probe
  instead of joining the delivery table. Expiry, bulk discard, and the purge's terminal batch
  skip locked delivery rows instead of waiting for a claim or an endpoint deletion that holds
  them. A disabled endpoint's backlog is discarded in one statement, whatever its size.
- 2026-12-07: Independent review approved after three rounds; pull request opened for review.
- 2026-12-07: Merged in PR #420 (`d1c80d6e`) after required checks; Done in Linear. Remaining
  review remarks are in T200.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-956.
