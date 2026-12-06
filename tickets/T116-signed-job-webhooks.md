---
ticket: T116
linear_id: G1L-645
linear_url: https://linear.app/g1lom/issue/G1L-645/t116-add-signed-job-completion-webhooks
status: Backlog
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

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-645.
