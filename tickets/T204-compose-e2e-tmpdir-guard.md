---
ticket: T204
linear_id: G1L-976
linear_url: https://linear.app/g1lom/issue/G1L-976/t204-accept-any-tmpdir-in-the-compose-e2e-cleanup-guards
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T204 - Accept any TMPDIR in the Compose E2E cleanup guards

## Objective

`scripts/e2e/run-compose-simple.sh` and `scripts/e2e/run-compose-podman-insecure.sh` remove their
temporary directory only when it matches `/tmp/tmp.*`. With any other `TMPDIR`, they keep the
directory and exit with status 1, so a successful run fails and leaves files behind.

## Acceptance criteria

- Both scripts create an explicitly prefixed temporary directory under `TMPDIR`, record its
  identity, and remove exactly that directory on exit, like the T52 harness guard. They still refuse
  to remove an unexpected path.
- A test runs each cleanup path with a non-`/tmp` `TMPDIR` (including a path with spaces) and proves
  the owned directory is removed and a sibling is preserved.
- ShellCheck and canonical checks pass.

## Dependencies

- T52 - Prevent final-image E2E restart OOM artifact (reference guard)

## Blocking points

- None.

## Implementation notes

Source: 2026-12-07 follow-up list (seen while running T194 quickstart checks on a host whose TMPDIR
is not under /tmp). Lines: `run-compose-simple.sh` cleanup trap, `run-compose-podman-insecure.sh`
cleanup trap.

## Progress

- 2026-12-07: Created in Linear (G1L-976) from the 2026-12-07 owner-decision and follow-up
  tracking sync. Not started.
- 2026-12-08: Both Compose E2E runners use the T52 harness to create a prefixed directory and
  record its device and inode. The EXIT traps verify ownership before using the directory for
  teardown and verify its identity again before removal. Regression tests exercise both traps
  with a custom temporary root containing spaces, preserve a sibling, and reject a different
  directory at the original path.
- 2026-12-08: The Docker simple, rootless Podman simple, and rootless Podman insecure Compose
  workflows passed against the pinned published images with temporary roots outside `/tmp`.
  The Docker run also used a root containing spaces and preserved a sibling directory.
- 2026-12-08: ShellCheck, Ruff, ty, and the canonical JavaScript checks passed. The default local
  Pytest selection passed 8,843 tests with 90.32% application branch coverage. The unrestricted
  host suite requires Pandoc, Mermaid/Chromium, and LibreOffice, which were unavailable locally.
- 2026-12-08: Review follow-up routes shared harness changes to the three Compose jobs that source
  it, reuses the T52 removal helper, and reports the path when cleanup refuses an unowned
  directory. Both runners preserve a replacement symlink and its target. ShellCheck, Ruff, ty,
  and 593 targeted Pytest cases passed.
- 2026-12-08: Merged in PR #441 (`06ff4f47`) after required checks; Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-976.
