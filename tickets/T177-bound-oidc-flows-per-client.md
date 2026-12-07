---
ticket: T177
linear_id: G1L-948
linear_url: https://linear.app/g1lom/issue/G1L-948/t177-bound-pending-oidc-flows-per-client-and-test-revocation-on
status: Done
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

Amended 2026-12-07 after the owner chose option C (see Blocking points). The original first two
criteria asked for a per-client cap or a signed flow cookie, and for one client being unable to
evict another client's pending flow. Option C replaces them.

- Pending OIDC flows keep the global bound with oldest-flow replacement. The choice and its D8
  rationale are recorded in this ticket, in section 3.7 (D8) of the product specification, and in
  the documentation.
- The documentation names per-client ingress rate limiting of the unauthenticated sign-in start,
  `GET /api/v1/auth/oidc/login`, as the operator control (`docs/authentication.md` and `docs/container-deployment.md`). State,
  nonce, and PKCE stay single-use.
- A PostgreSQL integration test covers credential revocation on admission loss (M1), matching the
  SQLite coverage.
- Canonical checks and final-image E2E for SSO pass in both profiles.

## Dependencies

- T115 - Add OIDC single sign-on with group-to-role mapping

## Blocking points

- D8 requires single-use server-side state. A stateless flow cookie that changes that requirement
  needs an owner decision first.
- 2026-12-07 analysis: the per-client cap also needs an owner decision. The repository has no
  trusted-proxy client address logic: `runtime.py` starts Uvicorn with `proxy_headers=False`, and
  `docs/container-deployment.md` requires TLS termination at a proxy without proxy-header trust.
  Behind that documented proxy, or a rootless port forward that does not preserve the source
  address, every browser shares the proxy peer address. A cap keyed on that address would put all
  users in one bucket and let one client evict every pending flow, which is worse than the
  current global eviction. Pending decision, one of:
  - A: add a narrow trusted-proxy contract (an exact proxy CIDR allowlist; the client is the
    rightmost untrusted `X-Forwarded-For` hop; IPv6 grouped by /64), then cap and evict pending
    flows per client. This adds a configuration and security contract.
  - B: amend D8 to allow a signed and encrypted flow cookie, with single use enforced by a bounded
    server-side replay set.
  - C: keep the global eviction, document ingress rate limiting as the control, and amend these
    acceptance criteria.
- 2026-12-07 owner decision: option C. Rationale under D8: server-side state, nonce, and PKCE
  stay single-use, as D8 requires. A per-client bound would need a trusted-proxy contract that
  Markweave does not have; keyed on the shared proxy address it would make eviction worse. The
  ingress already sees the real client address and can rate-limit the SSO start endpoint without
  a new application contract. Global eviction only costs a displaced user a restarted sign-in; it
  grants no access. Options A and B need a new owner decision.

## Implementation notes

Source: T115 post-merge follow-up list (2026-12-07 tracking sync). The client key for a per-client
cap must not trust spoofable headers. No trusted-proxy client address logic exists yet; option A
under Blocking points would add it.

## Progress

- 2026-12-07: Created in Linear (G1L-948) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-07: Split. The decision-independent PostgreSQL coverage of M1 ships first: the SQLite
  admission-loss revocation test became a shared scenario that also runs in the distributed
  profile (`tests/integration/postgres/test_postgres_oidc.py`), for both user and administrator
  accounts, checking session and API token revocation and the system-actor audit rows. The
  per-client flow bound stays open in this ticket until the owner chooses A, B, or C under
  Blocking points.
- 2026-12-07: The PostgreSQL M1 coverage merged in PR #426 (`7c69c346`).
- 2026-12-07: The owner chose option C. Section 3.7 (D8) records the global bound and the
  ingress rate limit as the operator control; `docs/authentication.md` and
  `docs/container-deployment.md` document the limit on `GET /api/v1/auth/oidc/login`. Acceptance
  criteria amended accordingly. No runtime change: the global eviction, its tests, and the T115
  SSO final-image E2E scenarios cover the unchanged behavior; PR #426 changed tests only, so its CI
  ran no image build. Closed with the decision record PR.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-948.
