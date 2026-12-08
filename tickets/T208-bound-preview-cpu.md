---
ticket: T208
linear_id: G1L-980
linear_url: https://linear.app/g1lom/issue/G1L-980/t208-bound-api-process-cpu-for-large-markdown-previews
status: In Progress
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T208 - Bound API-process CPU for large Markdown previews

## Objective

Presentation previews parse Markdown inside the API process. A legitimate 4 MB preview takes
about 25 s. Four concurrent 1 MB previews take 25–27 s each, because Python runs them one after
another. Large previews can therefore slow down every other API request.

## Acceptance criteria

- Large previews are admitted with a configurable concurrency limit, or are moved off the API
  process.
- Legitimate 4 MB documents still preview successfully at default settings.
- Concurrent previews no longer delay unrelated API requests beyond a documented bound. An
  integration test covers the concurrent case.

## Dependencies

- T198 - Bound quadratic markdown-it-py blockquote parsing in the service (Done)

## Blocking points

- None.

## Implementation notes

Source: round-3 security review of PR #437, finding 3 (informational, outside T198 scope).

## Progress

- 2026-12-08: Created in Linear (G1L-980) from the T198 security review.
- 2026-12-08: Moved presentation preview parsing out of the API process. Each
  `POST /api/v1/presentation-plan` now runs preparation and planning in its own short-lived
  child process (`python -I -m markweave.presentations.preview_process`) with a minimal
  environment. The API sends a pickled request and reads a JSON outcome, so it never unpickles
  child output. `MARKWEAVE_PRESENTATION_PREVIEW_MAX_PROCESSES` (default 1) bounds concurrent
  preview processes; waiting previews hold a forward-upload slot. A cancelled request kills its
  process. A process that stops early returns a retryable HTTP 503
  `PRESENTATION_PREVIEW_UNAVAILABLE`. Blockquote limits are applied inside the child.
  - Measured on the shared four-core development VM under `heavy`, before and after: four
    concurrent 1 MB previews took 14.7–15.4 s each before, and 2.6, 5.2, 7.8, and 10.4 s after
    (one process). An unrelated `GET /api/v1/session` took a median of 0.64 s (max 1.15 s)
    before, and 0.038 s (max 0.073 s) after. One 4 MB preview took 13.0 s before and 10.3 s
    after, with the unrelated request at max 0.46 s before and 0.059 s after. A 2 KB preview
    takes 0.39 s end to end, including about 0.25 s of process start.
  - Unit tests cover the child planning and protocol, integration tests cover real child
    processes (success, safe validation errors, internal failures, early exit, cancellation, the
    concurrency limit, and concurrent previews with a 2-second bound on an unrelated request),
    and a final-image E2E test previews a confirmed 4 MB document in both profiles while probing
    an unrelated request.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-980.
