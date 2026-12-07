---
ticket: T116
linear_id: G1L-645
linear_url: https://linear.app/g1lom/issue/G1L-645/t116-add-signed-job-completion-webhooks
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T116 - Add signed job-completion webhooks

## Objective

Notify external systems when a forward-conversion job reaches a terminal state.

Created from the repository analysis accepted by the owner on 2026-10-09 (section: competitor features).

## Acceptance criteria

- Default webhooks to disabled. Restrict endpoint management to owners. Implement the D9 public
  HTTPS policy and operator-controlled private CIDR, CA, and HTTP options. Block special-purpose
  destinations, re-resolve and pin DNS on every attempt, and reject redirects without retry.
- Allow query strings, encrypt endpoint URLs at rest, and keep them out of logs. Deliver D9's
  content-free payload using Standard Webhooks signing and dual-signature rotation.
- Implement a transactional outbox with D9's retry, timeout, response, and auto-disable limits
  in both profiles. Provide test pings and manual redelivery. Keep document engines isolated.
- Run security, integration, and final-image E2E tests.

## Dependencies

- T96 - Approve the 2026-10 scope changes in the product specification
- T114 - Add scoped revocable API tokens
- T173 - Extract Composer egress transport and secret cipher into a shared module
- T170 - Record the December 2026 security-practicality council decisions in the specification

## Blocking points

- D9 in specification section 3.7 defines forward-conversion events only; D21 excludes
  reverse-conversion events. The dispatcher reuses the shared egress transport and cipher
  extracted by T173, which must be delivered first.
- Endpoint registration for automation relies on T114 tokens.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
  Not started.
- 2026-12-06: Aligned forward-event acceptance and sequencing with amended D9 under T170.
- 2026-12-06: Hardened the shared egress module with an opt-in special-purpose denylist,
  resolver-issued pinned addresses, refusal of non-verifying TLS contexts, and plain HTTP limited
  to operator private CIDRs; Composer keeps its behavior with the denylist off.
- 2026-12-06: Implemented owner-managed endpoints with the `webhooks` token scope, sealed URLs and
  secrets, Standard Webhooks signing with 24-hour dual-secret rotation, a transactional outbox
  with leased delivery in both profiles, D9 retries and auto-disable, test pings, redelivery,
  audit entries, and content-free logs. Added unit and SSRF tests, real-socket integration tests
  on SQLite and PostgreSQL with a private CA, a final-image workflow, and the webhooks guide.
- 2026-12-06: Merged in PR #397 (`f864e26`) and marked Done in Linear (G1L-645). The low-severity
  findings of the security re-check and the D9 special-address blocklist review are tracked in
  T185.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-645.
