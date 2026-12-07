---
ticket: T117
linear_id: G1L-646
linear_url: https://linear.app/g1lom/issue/G1L-646/t117-add-an-mcp-server-for-ai-agents
status: Done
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
  D17 confirmation, return D17 and D3 warnings reported by the service, and use an idempotency
  key per call.
- Document common MCP clients and test against a real server in both profiles, including
  scope filtering, file boundaries, and final-image E2E.

## Dependencies

- T96 - Approve the 2026-10 scope changes in the product specification
- T114 - Add scoped revocable API tokens
- T170 - Record the December 2026 security-practicality council decisions in the specification

## Blocking points

- D10 approves local stdio. Remote HTTP MCP requires a separate decision.
- D21 excludes reverse-conversion tools.
- T117 and T115 can run in parallel after T114.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
- 2026-12-06: Aligned acceptance and sequencing with amended D10 under T170 and D21.
- 2026-12-06: Implemented the optional stdio command, added live HTTP tests in both profiles
  and a final-image workflow, and documented client configuration.
- 2026-12-06: Restricted local access to visible document paths, required explicit broad grants,
  matched download extensions to the service result, and bounded downloaded bytes.
- 2026-12-06: Merged in PR #394 (`0a70b68`) and marked Done in Linear (G1L-646). Added the D17 and
  D3 warning clause to the Linear acceptance criteria to match this mirror. Minor review findings
  are tracked in T180.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-646.
