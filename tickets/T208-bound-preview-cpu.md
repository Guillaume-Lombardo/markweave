---
ticket: T208
linear_id: G1L-980
linear_url: https://linear.app/g1lom/issue/G1L-980/t208-bound-api-process-cpu-for-large-markdown-previews
status: Done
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
- 2026-12-08: Addressed security review r1 on PR #447.
  `MARKWEAVE_PRESENTATION_PREVIEW_TIMEOUT_SECONDS` (default 120) is one deadline for the queue
  wait and the child; on expiry the child is killed and the API returns HTTP 503 with
  `Retry-After`. A watcher on `http.disconnect` kills the child when the client leaves, tested
  under a real Uvicorn server. `MARKWEAVE_PRESENTATION_PREVIEW_MAX_PER_USER` (default 1) refuses
  further previews from the same user with HTTP 429 `PRESENTATION_PREVIEW_USER_LIMIT_EXCEEDED`.
  `MARKWEAVE_PRESENTATION_PREVIEW_MEMORY_LIMIT_BYTES` (default 1 GiB, about twice the 4 MB peak)
  sets `RLIMIT_AS` in the child, which also sets its `oom_score_adj` to 1000; a preview over the
  cap returns HTTP 422. Child output is read up to 1 MiB plus eight bytes per source byte,
  malformed output returns HTTP 503, stderr is counted but never kept, and failures log a
  content-free `presentation_preview_failed` event with the failure kind, exit code, exception
  type, and stderr byte count. The request is pickled only after a process slot is free.
- 2026-12-08: Fixed the final-image E2E failure on the 4 MB preview (HTTP 503
  `UPLOAD_SCANNER_UNAVAILABLE`). The fake ClamAV sidecar closed INSTREAM connections above 2 MB,
  below the 4 MB confirmed ceiling the E2E settings admit. Its stream cap is now 16 MB, like a
  bounded `StreamMaxLength`; scanning stays enabled. The E2E test also checks with `podman top`
  that a preview process runs inside the container, and that a second preview from the same user
  receives HTTP 429.
- 2026-12-08: Merged in PR #447 (`4b5fb652`) after required checks; Done in Linear. Security review
  round 2 low-severity notes are tracked in T222.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-980.
