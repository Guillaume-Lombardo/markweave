---
ticket: T188
linear_id: G1L-959
linear_url: https://linear.app/g1lom/issue/G1L-959/t188-clarify-batch-asset-errors-and-literal-glob-file-names
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T188 - Clarify batch asset errors and literal glob file names

## Objective

Fix the minor T120 review findings in batch conversion.

- An asset on a separate mount fails with a generic error instead of a mount-specific message.
- A literal file name that contains glob characters, such as `report[1].md`, is expanded as a
  pattern instead of matching the file.
- The document alias check is best-effort under concurrent renames, and this is not documented.

## Acceptance criteria

- An asset on a separate filesystem reports a mount-specific, located diagnostic.
- An existing path is matched literally before glob expansion.
- The documentation states the alias check's limits under concurrent renames.
- Unit tests cover the first two items. Canonical checks pass.

## Dependencies

- T120 - Add batch conversion and a CLI watch mode

## Blocking points

- None.

## Implementation notes

Catch `SeparateFilesystem` in `_read_asset`; `lstat` the argument before treating it as a glob.

## Progress

- 2026-12-07: Created in Linear (G1L-959) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-07: Started implementation from `main` after confirming T120 was delivered.
- 2026-12-07: Added asset-specific mount diagnostics, literal selection before glob expansion,
  and concurrent-rename documentation. Added unit, Linux mount integration, and final-image
  regression coverage.
- 2026-12-07: Independent review approved the implementation after the permission-denied mount
  case was fixed and verified on a real Linux mount.
- 2026-12-07: Merged in PR #427 (`c959785e`) after required checks; Done in Linear. The notice for
  a file literally named like a glob is assigned to T187 (recorded in a G1L-958 comment).

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-959.
