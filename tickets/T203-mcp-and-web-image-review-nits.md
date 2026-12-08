---
ticket: T203
linear_id: G1L-975
linear_url: https://linear.app/g1lom/issue/G1L-975/t203-address-mcp-root-check-and-web-image-review-nits
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T203 - Address MCP root-check and web image review nits

## Objective

Close the minor review remarks left by T180 (MCP root checks) and T193 (web image optimizer and
read-only output).

## Acceptance criteria

MCP (T180):

- `docs/mcp.md` notes that a working directory under `/home` can expose other users' files and that
  bind mounts below the working directory are reachable.
- When `--allow-dir` is given and the working directory was deleted, the error no longer says
  `--allow-dir` is required.
- The integration test that depends on the `pwd` home entry is made robust to the runner's account
  database.
- MCP limits move to a neutral `markweave.mcp.limits` module.

Web (T193):

- The proxy's `404` for `/_next/image` sends `X-Content-Type-Options: nosniff` and the standard
  `Referrer-Policy`.
- The rootless smoke check for native image-optimizer packages also matches `@img+colour` (and
  similar `@img+*` packages).

Common:

- Unit tests cover each code change; the existing MCP integration/E2E and web smoke tests pass.
- Canonical and web checks pass.

## Dependencies

- T180 - Fix MCP server root checks, import cycle, and version metadata
- T193 - Disable the Next.js image optimizer and make web build output read-only

## Blocking points

- None.

## Implementation notes

Source: 2026-12-07 follow-up list (T180 nits, T193 nits). Code: `src/markweave/mcp/`,
`web/proxy.ts`, `web/scripts/run-rootless-smoke.sh`.

## Progress

- 2026-12-07: Created in Linear (G1L-975) from the 2026-12-07 owner-decision and follow-up
  tracking sync. Not started.
- 2026-12-08: Implemented on `fix/t203-mcp-and-web-image-nits`. MCP: `DEFAULT_DOWNLOAD_MAX_BYTES`
  moved to the dependency-free `markweave.mcp.limits`, used by the CLI launcher and the server;
  a deleted working directory with `--allow-dir` now fails with `working_directory_unavailable`
  instead of asking for `--allow-dir`; `docs/mcp.md` documents that other directories under
  `/home` and mounts below a grant are reachable; the password-database integration tests run
  the CLI entry point with a controlled account entry. Web: the `/_next/image` 404 sends
  `Referrer-Policy: same-origin` and `X-Content-Type-Options: nosniff`, and the rootless smoke
  rejects the `@img` scope and every `@img+*` package. The stricter smoke found
  `@img+colour@1.1.0` (a sharp-only dependency) in the image, so `web/Containerfile` now prunes
  the whole `@img` family. Awaiting review.
- 2026-12-08: Merged in PR #442 (`22b1b57c`) after required checks; Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-975.
