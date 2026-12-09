---
ticket: T227
linear_id: G1L-1000
linear_url: https://linear.app/g1lom/issue/G1L-1000/t227-ignore-an-empty-gh-token-in-the-release-receipt-adoption-script
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T227 - Ignore an empty GH_TOKEN in the release receipt adoption script

## Objective

`scripts/release/adopt_receipts.py` reads `GH_TOKEN` with `os.environ.get("GH_TOKEN")`.
An empty variable produces an `Authorization: Bearer ` header, which GitHub rejects with
HTTP 401. Release receipt verification should use an unauthenticated read when the token is blank.

## Acceptance criteria

- An empty or whitespace-only `GH_TOKEN` is treated as absent.
- Unit tests cover unset, empty and set tokens. The token value never appears in logs or errors.
- Public GitHub reads in release workflows authenticate only when a nonblank token is available.
  Authenticated mutations keep their existing requirements.
- A valid token with surrounding whitespace is trimmed before use. Unit tests cover the
  `GITHUB_API_TOKEN` environment path in the public alignment CLI.
- Other release scripts that read `GH_TOKEN` or `GITHUB_TOKEN` follow the same rule.

## Dependencies

- T191 - Stabilize the GitHub release read in the public alignment check (Done)

## Source

T191 review round 1, finding F6 ([PR #451](https://github.com/Guillaume-Lombardo/markweave/pull/451)).

## Progress

- 2026-12-08: Started implementation after confirming T191 is Done in Linear.
- 2026-12-08: Normalized optional GitHub credentials in the shared release HTTP transport.
  The adoption CLI tests verify the outgoing authorization header and confirm that a malformed
  credential stays out of console output and the job summary. All 279 release tests passed.
  Ruff formatting, Ruff lint, and ty also passed.
- 2026-12-08: Addressed review feedback on [PR #464]. Public reads in the release workflows,
  adoption CI lookup, and qualification reporting now support anonymous requests. Added
  regression coverage for the alignment CLI credential and the workflow validation contracts.
- 2026-12-08: Added reader tests for redirect refusal, status-only reads, connection and
  response failures, response size limits, and malformed credentials. Reader branch coverage
  reached 95%. Interrupted HTTP responses now produce a fixed diagnostic.
- 2026-12-08: Merged in PR #464 (`f3c73301`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-1000.

[PR #464]: https://github.com/Guillaume-Lombardo/markweave/pull/464
