---
ticket: T173
linear_id: G1L-936
linear_url: https://linear.app/g1lom/issue/G1L-936
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T173 - Extract Composer egress transport and secret cipher into a shared module

## Objective

Move Composer's pinned outbound transport and secret cipher into a shared module, so that the
webhook dispatcher (T116) reuses them instead of a second implementation. Composer behavior does
not change. Authorized by owner decision D21 as a scoped exception to the D16 Composer freeze.

## Acceptance criteria

- The pinned egress transport (DNS pinning, address policy, no redirects, bounded responses)
  and the secret cipher live in a shared module with no Composer dependency.
- Composer uses the shared module. Its existing tests pass unchanged, and no Composer
  capability, setting, or behavior changes.
- Unit and integration tests cover the shared module directly, including address-policy
  refusals and cipher round trips.
- Documentation names the shared module as the only egress path for application-initiated
  outbound HTTP.

## Dependencies

- T170 - Record the December 2026 security-practicality council decisions in the specification
- Blocks T116 - Signed job webhooks

## Progress

- 2026-12-06: Created from owner decision D21.
- 2026-12-06: Moved the pinned HTTPS transport (DNS resolution and pinning, address
  allowlist, redirect refusal, time, cancellation, and response bounds) to
  `markweave.egress.transport` and the AES-GCM secret cipher to `markweave.egress.secrets`.
  Composer delegates to both with its existing messages, key identity, and associated data.
  Added direct unit tests, real-TLS integration tests, and a legacy-ciphertext compatibility
  test; documented the shared module as the only application-initiated outbound HTTP path.
- 2026-12-06: Owner decision D21 recorded in PR #391; extraction merged in PR #395 (`dafdaf0`).
  Marked Done in Linear (G1L-936). The pre-existing key-file FIFO open is tracked in T179.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-936.
