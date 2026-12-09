---
ticket: T167
linear_id: G1L-874
linear_url: https://linear.app/g1lom/issue/G1L-874
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T167 - Return early upstream responses without router stalls

## Objective

The production router must return an upstream response that arrives before the request body
ends, instead of stalling until the upstream timeout and answering `502`.

## Observed failure

On the 0.9.0 deployment, an unauthenticated `POST /api/v1/conversions` with a body larger than
about 1 MB often returns `502` after exactly `ROUTER_UPSTREAM_TIMEOUT_MS` (30 s), although FastAPI
answers `401` within about 10 ms. The repository router in front of uvicorn 0.54 (h11) and a
FastAPI route that rejects without reading the body reproduces it locally for roughly one
request in two.

## Cause

When the upstream response arrives while the router is still streaming the body, the Node HTTP
client stops emitting `drain` on the upstream request. The router pauses the client body on
backpressure and never resumes it, so the request body never ends, the buffered response is
never forwarded, and the upstream socket times out.

## Acceptance criteria

- An upstream response received before the request body ends is returned to the client after the
  client body ends, without waiting for the upstream timeout.
- After such a response, the router stops forwarding the remaining body upstream but keeps
  counting it. The request ceiling still wins with `413`.
- The upstream connection that received a partial body is not reused for another request.
- A router contract test reproduces the stall deterministically and passes with the fix.
- Canonical web checks pass, and the deployment is verified after release.

## Dependencies

- T64 introduced the production router and its request ceiling contract.

## Progress

- 2026-11-28: Reproduced on the deployment and locally, traced the missing upstream `drain`, and
  started the fix on `fix/T167-router-early-upstream-response`.
- 2026-11-28: The router stops forwarding the body once an upstream response arrives, keeps
  counting it for the ceiling, ignores upstream idle timeouts once that response is complete, and
  destroys the half-written upstream connection after forwarding. Two router contract tests fail
  with `502` without the fix and pass with it. The change ships in `0.9.1` with the unreleased
  `main` work.
- 2026-11-28: Review hardening: a complete early response survives an upstream reset, a client
  body slower than the upstream timeout, and a slow client reader. The upstream timeout is
  suspended while the client body uploads and never truncates a response that is already
  complete. Contract tests cover each case.
- 2026-11-28: Merged in PR #371 (`950cdede`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-874.
