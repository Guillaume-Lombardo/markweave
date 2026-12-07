---
ticket: T181
linear_id: G1L-952
linear_url: https://linear.app/g1lom/issue/G1L-952/t181-make-the-e2e-mock-oidc-claims-helper-stop-on-sigterm
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T181 - Make the E2E mock OIDC claims helper stop on SIGTERM

## Objective

The E2E helper container `md-converter-t21-distributed-oidc-claims`, added by T115, ignores
SIGTERM. Each stop waits the full grace period and ends with SIGKILL, which adds about 10 seconds
and noise to the E2E logs that T149 now checks for worker SIGKILLs.

## Acceptance criteria

- The helper exits within 2 seconds on SIGTERM, through an exec-form entrypoint, a signal handler,
  or an explicit `--stop-signal`.
- A full hosted E2E run shows no SIGKILL for this container.
- No product code changes.

## Dependencies

- T115 - Add OIDC single sign-on with group-to-role mapping

## Blocking points

- None.

## Implementation notes

Seen in main CI run 47671163589 (the third T149 verification run). The helper is started from
`scripts/e2e/run.sh`; a shell wrapper running the server as a child usually causes this.

## Progress

- 2026-12-07: Created in Linear (G1L-952) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-07: Confirmed that the helper runs directly as PID 1 and ignores SIGTERM without
  a handler. Registered a handler that exits cleanly and added a Podman regression test to
  the hosted OIDC phase. The test exceeded the two-second deadline before the fix and passed
  after it against a local rootless backend image. Full hosted E2E verification is pending.
- 2026-12-07: Merged in PR #425 (`14408b37`) after required checks; Done in Linear. Hosted CI ran
  the final-image E2E matrix, including the OIDC phase, green on the PR.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-952.
