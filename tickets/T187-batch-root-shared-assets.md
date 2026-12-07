---
ticket: T187
linear_id: G1L-958
linear_url: https://linear.app/g1lom/issue/G1L-958/t187-allow-shared-assets-under-the-batch-root-in-batch-conversion
status: Backlog
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T187 - Allow shared assets under the batch root in batch conversion

## Objective

In batch mode, a document cannot reference an asset outside its own directory, even when the asset
is inside the batch root. Shared assets such as `../shared/logo.png` are a common layout, for
example when packaging an archive from the batch root.

## Acceptance criteria

- Local and HTTP batches resolve assets inside the batch root, with the existing confinement
  rules: no symlink following, mount exclusion, and output alias protection.
- Assets outside the batch root are still rejected with a located diagnostic.
- Single-document conversion keeps its current boundary.
- Unit, integration, and final-image E2E tests cover a shared asset and an escape attempt.

## Dependencies

- T120 - Add batch conversion and a CLI watch mode

## Blocking points

- None.

## Implementation notes

Source: T120 follow-up list. Watch mode must also react to changes in shared assets referenced by
a watched document.

## Progress

- 2026-12-07: Created in Linear (G1L-958) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-958.
