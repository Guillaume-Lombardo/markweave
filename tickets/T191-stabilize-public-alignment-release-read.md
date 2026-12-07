---
ticket: T191
linear_id: G1L-962
linear_url: https://linear.app/g1lom/issue/G1L-962/t191-stabilize-the-github-release-read-in-the-public-alignment-check
status: Backlog
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T191 - Stabilize the GitHub release read in the public alignment check

## Objective

The CI public alignment check (`scripts.release.public_alignment`) failed on two of three manual
T148 dispatches (runs 47759155533 and 47764268023). The anonymous GitHub release API read returned
an invalid response. Run 47761632202 and the pull-request checks passed. A flaky gate blocks
manual qualification runs.

## Acceptance criteria

- The root cause is documented: rate limiting on shared runner addresses, a missing token on
  dispatch runs, or an invalid payload.
- The check authenticates GitHub API reads on every trigger that runs it, or retries the specific
  transient response, without weakening the alignment it verifies.
- Three consecutive manual dispatches pass the check.

## Dependencies

- None.

## Blocking points

- None.

## Implementation notes

`UrlLibTransport` in `scripts/release/public_alignment.py` already sends a token to
`api.github.com` when one is provided; check whether the `workflow_dispatch` path in
`.github/workflows/ci.yml` (around line 127) passes it, and what "invalid response" maps to. The
orchestrator's follow-up list asks to check whether item L20 of its own notes confirms this; L20
is not defined in this repository.

## Progress

- 2026-12-07: Created in Linear (G1L-962) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-962.
