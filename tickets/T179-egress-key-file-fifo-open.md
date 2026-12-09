---
ticket: T179
linear_id: G1L-950
linear_url: https://linear.app/g1lom/issue/G1L-950/t179-open-egress-key-files-without-blocking-on-fifos
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T179 - Open egress key files without blocking on FIFOs

## Objective

`read_key_file` in `markweave.egress.secrets` opens the configured key file with `O_RDONLY |
O_NOFOLLOW`. If the path points to a FIFO, `open` blocks until a writer appears, so the service
hangs at startup instead of failing with a clear error. The defect predates T173, which moved this
code from Composer into the shared egress module.

## Acceptance criteria

- Open key files without blocking (for example with `O_NONBLOCK`) and reject anything that is not
  a regular file before reading, with a clear configuration error.
- Existing ownership, mode, and symlink checks are unchanged.
- A unit test covers a FIFO path and returns promptly. Existing Composer and webhook key-file
  tests still pass.

## Dependencies

- T173 - Extract Composer egress transport and secret cipher into a shared module

## Blocking points

- The shared module serves Composer, which is feature-frozen by D16. This change is admissible
  only as a bug fix under section 3.7 of the product specification and must not change Composer
  behavior otherwise.

## Implementation notes

Code: `src/markweave/egress/secrets.py`, `read_key_file` (around line 64). Use `os.fstat` on the
opened descriptor and check `stat.S_ISREG` before reading.

## Progress

- 2026-12-07: Created in Linear (G1L-950) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-08: Started implementation on `fix/t179-egress-key-fifo`.
  The shared reader now opens key files without waiting for a FIFO writer and rejects
  non-regular descriptors before reading. Added a unit test for the open flags and descriptor
  checks, a bounded filesystem test with a regular file and a FIFO with no writer, and a
  rootless final-image startup check that expects readiness and disables Composer connections
  and webhook delivery when both configured keys are FIFOs.
- 2026-12-08: Merged in PR #452 (`85b5a314`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-950.
