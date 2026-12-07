---
ticket: T115
linear_id: G1L-640
linear_url: https://linear.app/g1lom/issue/G1L-640/t115-add-oidc-single-sign-on-with-group-to-role-mapping
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T115 - Add OIDC single sign-on with group-to-role mapping

## Objective

Let organizations authenticate through their identity provider using OIDC, mapping IdP groups to Markweave roles, through the existing OIDC-ready abstraction.

Created from the repository analysis accepted by the owner on 2026-10-09 (section: competitor features).

## Acceptance criteria

- Implement OIDC authorization code flow with D8's pinned issuer, audience validation,
  asymmetric algorithms, clock skew, and single-use server-side state, nonce, and PKCE.
- Store `(iss, sub)` identities, enable just-in-time creation, and support nullable password
  hashes through the dummy-hash path. Link existing accounts only through the explicit D8
  paths. Enforce startup admission rules for known multi-tenant issuers.
- Map groups with userinfo fallback and explicit administrator mapping. Recompute the role on
  login, advance `auth_version` on downgrade, and honor local deactivation. Issue normal
  Markweave sessions and keep IdP tokens out of storage.
- Support `MARKWEAVE_LOCAL_LOGIN=all|admins` and document and audit administrator break-glass.
  Use D7 tokens for CLI access and apply the D8 inactivity suspension to OIDC accounts.
- Run integration tests against a pinned disposable IdP and final-image E2E in both profiles,
  including clock skew, invalid tokens, and removed group membership.

## Dependencies

- T96 - Approve the 2026-10 scope changes in the product specification
- T170 - Record the December 2026 security-practicality council decisions in the specification
- T114 - Add scoped revocable API tokens

## Blocking points

- Decision D8 recorded in specification section 3.7. Deployments that need SAML or LDAP use
  an OIDC broker. Device authorization remains deferred.
- Integration tests use a lightweight pinned mock OIDC server (for example NAV's mock-oauth2-server)
  with configurable group claims. One E2E runs against a pinned Keycloak image (owner-approved
  2026-10-09).
- T115 and T117 can run in parallel after T114.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
  Not started.
- 2026-12-06: Aligned acceptance and sequencing with amended D8 under T170.
- 2026-12-06: Started implementation on the T115 feature branch.
- 2026-12-06: Added OIDC sign-in, explicit account linking, group reconciliation, and API token inactivity suspension. Added integration and final-image scenarios for both profiles.
- 2026-12-06: Added durable refusal before provisioning and a bounded UserInfo retry after concurrent callbacks. Added database concurrency coverage for both profiles.
- 2026-12-06: Revoked existing credentials on admission loss, required an explicit admission policy, and enforced the local administrator restriction on existing credentials.
- 2026-12-06: Kept new SSO attempts available at the pending-flow limit by evicting the oldest outstanding flows. Verified eviction in both storage profiles.
- 2026-12-06: Merged in PR #392 (`84f91ab`) and marked Done in Linear (G1L-640). Follow-ups:
  per-client pending-flow bounds and PostgreSQL revocation coverage in T177, and the E2E mock OIDC
  claims helper that ignores SIGTERM in T181.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-640.
