---
ticket: T189
linear_id: G1L-960
linear_url: https://linear.app/g1lom/issue/G1L-960/t189-create-openapi-components-before-preserving-upload-schemas
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T189 - Create OpenAPI components before preserving upload schemas

## Objective

`document_openapi_contract` reads `schema["components"]["schemas"]` before it calls
`setdefault("components", {})`. An application schema without components raises `KeyError` instead
of being documented.

## Acceptance criteria

- The helper creates `components` and `schemas` before preserving upload schemas.
- A unit test covers an application with no components.
- The published OpenAPI document is unchanged byte for byte.

## Dependencies

- None.

## Blocking points

- None.

## Implementation notes

Code: `src/markweave/http/openapi.py` around line 44 (`_preserve_upload_schema`). Found during the
review of PR #407. The related MCP version nit is tracked in T180.

## Progress

- 2026-12-07: Created in Linear (G1L-960) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-07: Started the OpenAPI components fix and regression test.
- 2026-12-07: Initialized `components` and `schemas` before preserving upload schemas. The
  regression test reproduces the `KeyError` before the fix and passes afterward. The OpenAPI drift
  check confirms that `openapi/v1.json` is byte-identical.
- 2026-12-07: Merged in PR #424 (`c75fe826`) after required checks; Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-960.
