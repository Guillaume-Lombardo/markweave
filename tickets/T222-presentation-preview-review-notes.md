---
ticket: T222
linear_id: G1L-995
linear_url: https://linear.app/g1lom/issue/G1L-995/t222-address-the-t208-presentation-preview-review-notes
status: Backlog
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T222 - Address the T208 presentation preview review notes

## Objective

Round 2 of the security review of PR #447 (T208) passed with low-severity notes. This ticket
addresses them together.

1. The web client does not retry a presentation preview after HTTP 429 using `Retry-After`.
2. In the standalone profile, an out-of-memory kill of the preview child returns HTTP 503 instead of
   HTTP 422. Either map an unsignalled `SIGKILL` that follows memory exhaustion to 422, or document
   the sizing that avoids it.
3. The child output cap for an archive upload is derived from the compressed upload size, so a
   legitimate archive with a high compression ratio can exceed it.
4. The HTTP 422 memory-limit message gives no hint about the setting that raises it.
5. Three tests depend on timing; make them deterministic.
6. Two changed lines are not covered by tests.

## Acceptance criteria

- Each item is fixed, or recorded as declined with a reason in this ticket.
- Item 1 has a web unit test and does not retry more than the documented bound.
- Items 2 to 4 have integration tests with real child processes; the final-image E2E preview tests
  still pass in both profiles.
- The timing-dependent tests use controlled clocks or explicit synchronization, and changed-line
  coverage is complete.

## Dependencies

- T208 - Bound API-process CPU for large Markdown previews (Done)

## Source

Security review round 2 of PR #447, low-severity notes.

## Progress

- 2026-12-08: Created in Linear (G1L-995) from the 2026-12-08 review and CI follow-up list.
  Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-995.
