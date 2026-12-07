---
ticket: T114
linear_id: G1L-639
linear_url: https://linear.app/g1lom/issue/G1L-639/t114-add-scoped-revocable-api-tokens
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T114 - Add scoped revocable API tokens

## Objective

Allow scripts, CI and integrations to call the HTTP API with scoped, revocable, expiring tokens instead of an interactive session.

Created from the repository analysis accepted by the owner on 2026-10-09 (section: competitor features).

## Acceptance criteria

- Implement the D7 token format and publish its scanner regex. Show secrets once, store SHA-256
  digests, and compare them in constant time. Enforce expiry, the configured lifetime ceilings
  and active-token cap, and the per-token rate limit with `Retry-After`.
- Provide the D7 scopes and UI presets. Use a shared `Principal` and scope checks against the
  current account role and state on every request. Provide `whoami` to any scope.
- Enforce Bearer-only authentication with no cookie fallback and reject mixed credentials.
  Apply D7's CSRF exemption only for valid token requests. Keep token management, password,
  session, idle-policy, and Composer routes session-only. The web UI uses sessions.
- Users manage their own tokens. Administrators can disable the feature and revoke any token.
  Implement explicit revoke-all and the D7 revocation rules for account deactivation and
  password changes. Separate durable audit from structured read logs under D7 and throttle
  `last_used_at` updates.
- Implement CLI precedence from environment to token file to owner-only profile. Keep secrets
  out of process arguments.
- Test scope escalation, revoked and expired tokens, timing-safe comparison, auth precedence,
  and role/account-state changes. Verify both profiles, OpenAPI, and final-image E2E.

## Dependencies

- T96 - Approve the 2026-10 scope changes in the product specification
- T170 - Record the December 2026 security-practicality council decisions in the specification

## Blocking points

- D7 in specification section 3.7 authorizes scopes for forward conversion, templates,
  webhooks, and administration. Reverse conversion stays session-only under owner decision D21.
- Deliver the shared authorization and CLI support before T115 and T117.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
  Not started.
- 2026-12-06: Aligned acceptance and sequencing with amended D7 under T170.
- 2026-12-06: Started implementation. Reverse conversion remains session-only under D15/D16.
- 2026-12-06: Added token management, scoped Bearer authorization, storage and audit, web
  settings, and CLI credentials. Verified the SQLite and PostgreSQL token contracts and
  registered the browser, API, and installed CLI scenario in the two-profile final-image matrix.
- 2026-12-06: Applied the security review. Unverified credentials produce structured logs,
  verified refusals retain token and owner IDs, rate-limit evidence is recorded once per
  token window, and CLI token files require private permissions and current-user ownership.
- 2026-12-06: Merged in PR #388 (`52a45bb`) and marked Done in Linear (G1L-639).

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-639.
