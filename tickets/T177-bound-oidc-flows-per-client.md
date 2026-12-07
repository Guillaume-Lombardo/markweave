---
ticket: T177
linear_id: G1L-948
linear_url: https://linear.app/g1lom/issue/G1L-948/t177-bound-pending-oidc-flows-per-client-and-test-revocation-on
status: Backlog
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T177 - Bound pending OIDC flows per client and test revocation on PostgreSQL

## Objective

T115 keeps new SSO attempts available at the global pending-flow limit by evicting the oldest
pending flows. One client can still churn the shared pool and evict other users' sign-in attempts.
Separately, the revocation of existing credentials when an account loses admission (review finding
M1) is tested on SQLite only.

## Acceptance criteria

- Either cap pending OIDC flows per client, or replace server-side pending flows with a signed,
  single-use flow cookie. Record the choice and its D8 rationale in the ticket and the
  documentation.
- Under the documented limits, one client cannot evict another client's pending flow. State,
  nonce, and PKCE stay single-use.
- A PostgreSQL integration test covers credential revocation on admission loss (M1), matching the
  SQLite coverage.
- Canonical checks and final-image E2E for SSO pass in both profiles.

## Dependencies

- T115 - Add OIDC single sign-on with group-to-role mapping

## Blocking points

- D8 requires single-use server-side state. A stateless flow cookie that changes that requirement
  needs an owner decision first. A per-client cap does not.

## Implementation notes

Source: T115 post-merge follow-up list (2026-12-07 tracking sync). The client key for a per-client
cap must not trust spoofable headers; reuse the trusted-proxy client address logic.

## Progress

- 2026-12-07: Created in Linear (G1L-948) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-948.
