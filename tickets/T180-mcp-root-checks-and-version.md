---
ticket: T180
linear_id: G1L-951
linear_url: https://linear.app/g1lom/issue/G1L-951/t180-fix-mcp-server-root-checks-import-cycle-and-version-metadata
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T180 - Fix MCP server root checks, import cycle, and version metadata

## Objective

Address the minor findings left after the T117 MCP server review.

- The broad-root check compares the requested root only with `$HOME`. It should also compare it
  with the account home from the password database and ignore an empty `HOME`.
- `markweave.mcp.files` and `markweave.cli` import each other.
- The root check lets raw exceptions escape instead of returning the MCP error contract.
- The server handshake advertises the MCP SDK version but not the Markweave version.

## Acceptance criteria

- The broad-root check refuses the account home whether it comes from `HOME` or the password
  database, and treats an empty `HOME` as unset.
- The import cycle is removed without changing the public CLI.
- Root-check failures return the documented MCP error, with no stack trace or path beyond what the
  user supplied.
- The handshake reports the Markweave version.
- Unit tests cover each item. The MCP integration tests pass in both profiles.

## Dependencies

- T117 - Add an MCP server for AI agents

## Blocking points

- None.

## Implementation notes

Source: T117 minor review findings (listed twice in the follow-up input, merged here) and the
"advertise markweave version in MCP server" nit. Use `pwd.getpwuid(os.getuid()).pw_dir`. PR #407
moved the server to the MCP 2 `MCPServer` API; set the server version there.

## Progress

- 2026-12-07: Created in Linear (G1L-951) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-07: In progress on `fix/t180-mcp-root-checks`. The broad-root check compares the
  working directory with the resolved `HOME` and password database home, plus `samefile` on their
  ancestors. An empty `HOME` counts as unset. A relative home, no known home, a home below a
  non-directory, or any other check failure returns `allow_dir_required` without paths or
  tracebacks. The CLI owns the download-limit default, so `markweave.cli` no longer imports
  `markweave.mcp` at module level. The handshake advertises `markweave.version.VERSION`. Unit,
  integration (standalone and PostgreSQL), and E2E assertions cover each item. The OpenAPI
  components nit stays in T189.
- 2026-12-07: Merged in PR #422 (`7772db05`) after required checks; Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-951.
