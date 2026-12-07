---
ticket: T187
linear_id: G1L-958
linear_url: https://linear.app/g1lom/issue/G1L-958/t187-allow-shared-assets-under-the-batch-root-in-batch-conversion
status: Done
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

Also include the low-severity follow-up from the PR #427 security review: when a `--batch`
pattern matches an existing path literally, report a notice instead of silently narrowing the
selection.

## Progress

- 2026-12-07: Created in Linear (G1L-958) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-07: Started from `main` after T188 (PR #427). Batch packaging now places a document
  whose images climb with `..` inside the batch root at a subdirectory of the package and reads
  shared images through descriptors opened from the batch root, with the existing symlink,
  mount, and output-alias checks. Escapes beyond the root and symlinks fail with located
  diagnostics; single-document packaging is unchanged. Watch mode tracks root-relative asset
  paths. Added the literal-pattern notice from the PR #427 review. Added unit, integration
  (real HTTP service, Linux mount, real Pandoc), and final-image E2E coverage.
- 2026-12-07: Review fixes after three review rounds and three security passes. The package
  names the Markdown file's directories with placeholders that no reference uses, so local
  folder names never reach the service or invalidate the archive, and invalid references name
  the reference. Declined: two members for one image referenced through two spellings, and an
  internal one-source assertion. Local final-image E2E passed; the HTTP final-image E2E runs in
  CI.
- 2026-12-07: Merged in PR #432 (`c6fc88ca`) after required checks; Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-958.
