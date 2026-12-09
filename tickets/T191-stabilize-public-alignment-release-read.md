---
ticket: T191
linear_id: G1L-962
linear_url: https://linear.app/g1lom/issue/G1L-962/t191-stabilize-the-github-release-read-in-the-public-alignment-check
status: Done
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

The alignment logs from runs [47759155533] and [47764268023] show the same failure on
`/releases/tags/v0.9.1`. Their workflow at `03466abc` supplied an empty `GITHUB_API_TOKEN` on
`workflow_dispatch`. The old error was emitted for a non-200 status or an oversized response.
For this request the transport already rejected oversized bodies with a distinct error, so the
logged failure identifies a non-200 response from the anonymous release API. The logs omit its
status and headers, so they cannot confirm whether GitHub rate-limited the runner. Run
[47761632202] used the same commit and passed the alignment step with an empty token.

The CI step now passes the existing read-only token on manual, scheduled, and release runs in the
canonical repository. GitHub API reads retry transient failures with bounded backoff, including
for events that use anonymous requests. The release identity checks still require exact matches.
This follows the CI and release evidence requirements of T22 and the candidate policy of T165.

[47759155533]: https://github.com/Guillaume-Lombardo/markweave/actions/runs/47759155533
[47764268023]: https://github.com/Guillaume-Lombardo/markweave/actions/runs/47764268023
[47761632202]: https://github.com/Guillaume-Lombardo/markweave/actions/runs/47761632202

## Progress

- 2026-12-07: Created in Linear (G1L-962) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-08: Diagnosed the missing token on manual dispatches and updated the CI token scope,
  bounded retries, and failure diagnostics in [PR #451].
- 2026-12-08: Ruff formatting and lint, ty, and 568 release and CI policy tests passed.
  The local default suite passed all 9,328 selected tests with 94.74% overall coverage and
  90.61% branch coverage. Three consecutive manual runs on `296cc860` passed the
  public alignment step: [48092601140], [48092792437], and [48098102800].
- 2026-12-08: Addressed review findings on bounded GitHub API 403 retries and diagnostics.
  Added regression coverage for oversized receipts and the retry boundary between services.
  Ruff formatting and lint, ty, and 579 release and CI policy tests passed.
- 2026-12-08: Merged in PR #451 (`a302fcd8`) and verified on `main`. Done in Linear.

[PR #451]: https://github.com/Guillaume-Lombardo/markweave/pull/451
[48092601140]: https://github.com/Guillaume-Lombardo/markweave/actions/runs/48092601140
[48092792437]: https://github.com/Guillaume-Lombardo/markweave/actions/runs/48092792437
[48098102800]: https://github.com/Guillaume-Lombardo/markweave/actions/runs/48098102800

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-962.
