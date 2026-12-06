---
ticket: T117
linear_id: G1L-646
linear_url: https://linear.app/g1lom/issue/G1L-646/t117-add-an-mcp-server-for-ai-agents
status: Backlog
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T117 - Add an MCP server for AI agents

## Objective

Expose forward conversion and template discovery through the Model Context Protocol, using
the public HTTP API.

Created from the repository analysis accepted by the owner on 2026-10-09 (section: competitor features).

## Acceptance criteria

- Package `markweave mcp` as the `markweave[mcp]` extra with stdio transport and JSON-RPC
  stdout. Use only the documented HTTP API and D7 token sources. Keep credentials out of
  process arguments and omit cookie and password handling.
- Register only tools authorized by `whoami`, from the forward-conversion and template-read
  list in D10. Support inline and file input, D10's bounded wait, and result downloads to file
  with path, size, and digest.
- Enforce D10 file I/O confinement and overwrite rules. Use server-advertised limits, expose
  D17 confirmation, and use an idempotency key per call.
- Document common MCP clients and test against a real server in both profiles, including
  scope filtering, file boundaries, and final-image E2E.

## Dependencies

- T96 - Approve the 2026-10 scope changes in the product specification
- T114 - Add scoped revocable API tokens
- T170 - Record the December 2026 security-practicality council decisions in the specification

## Blocking points

- D10 in specification section 3.7 approves local stdio. Remote HTTP MCP requires a separate
  decision. Reverse-conversion tools require the D15/D16 owner decision.
- T117 and T115 can run in parallel after T114.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
  Not started.
- 2026-12-06: Aligned acceptance and sequencing with amended D10 under T170.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-646.
