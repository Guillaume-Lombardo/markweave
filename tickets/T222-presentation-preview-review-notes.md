---
ticket: T222
linear_id: G1L-995
linear_url: https://linear.app/g1lom/issue/G1L-995/t222-address-the-t208-presentation-preview-review-notes
status: Done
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
- 2026-12-08: Implemented on `fix/t222-preview-review-notes`. Every item is fixed; none is
  declined.
  1. The web controller retries a preview refused with HTTP 429
     `PRESENTATION_PREVIEW_USER_LIMIT_EXCEEDED` at most twice. It waits for `Retry-After`, or 1 s
     if the header is missing, capped at 5 s. Changing the source or options, a new preview, or
     disposal cancels the wait. `ApiError` now carries a canonical `Retry-After` from error
     responses. Web unit tests cover the retry, the bound, the cap, cancellation, and refusals
     that are not retried.
  2. Superseded in review round 1, see below. A `SIGKILL` that the API process did not send is
     reported as the new `killed` preview failure and returned HTTP 422 with a memory message. Every kill the parent
     sends ends its run with a failure or a cancellation first. `docs/configuration.md` explains
     how to size the cap below the container's free memory in each profile, including
     `memory.oom.group`. The 1 GiB default is unchanged because changing it is an owner decision.
  3. The output bound of an archive preview uses the larger of the upload size and the
     archive's Markdown entry limit. That bound equals the one for a direct Markdown upload, so no
     resource bound is loosened. An oversized outline now returns a non-retryable HTTP 422
     instead of HTTP 503.
  4. The cap message tells the user to split or shrink the document, and names
     `MARKWEAVE_PRESENTATION_PREVIEW_MEMORY_LIMIT_BYTES` for an administrator.
  5. The integration tests for the per-user 429 and client disconnect run a real child that
     waits for an explicit gate or for a kill, so neither depends on how fast parsing runs. The
     final-image E2E test sends `SIGSTOP` to the preview process inside the container before the
     second request and `SIGCONT` after it.
  6. The `receive is None` fallback returns `anyio.sleep_forever`, so the line after the
     infinite sleep no longer exists. A real-child integration test covers the re-raise of an
     unexpected read failure. `preview.py` and `preview_process.py` have 100 % branch coverage.
- 2026-12-08: Revised after review round 1 (REQUEST CHANGES, 7/10).
  - Item 2 decision: item 2 is resolved through documentation and logs, and the status code is
    unchanged. A `SIGKILL` that the API did not send is logged as the `killed` preview failure
    but still answers HTTP 503 `PRESENTATION_PREVIEW_UNAVAILABLE` with `Retry-After`. A `SIGKILL`
    does not prove that the document needs too much memory: an operator, or an out-of-memory kill
    during a peak shared with the worker, looks the same, and the same document may succeed on
    retry. A 422 would push users to edit documents that need no change. HTTP 422 stays for the
    reported `MemoryError` at the address-space cap and for an oversized outline. The sizing
    documentation covers the container out-of-memory case. The integration test no longer claims
    to prove an out-of-memory kill: the child sends itself the `SIGKILL`, and the test asserts
    the retryable 503 and the `killed` log field.
  - Item 1: the retry cap applies to each controller, which means each open page. The delay is
    `Retry-After` (1 s by default) plus a random jitter of up to the same length, at most 5 s in
    total, so independent tabs do not resend together. Tests cover the jitter bounds, a new
    preview replacing a pending retry, and unmounting (`dispose`) during the wait.
  - Item 3: the effective output bound is `1 MiB + 8 × max(ZIP size, Markdown entry cap)`. For a
    small ZIP it is larger than the old bound computed from the compressed size. It never exceeds
    the bound for a direct Markdown upload at the same confirmation level, so the absolute limit
    is preserved. The archive entry, ratio, member, total, and decompressed-read limits are
    unchanged. `docs/configuration.md` states the formula.
  - Item 5: the E2E helper confirms that the preview process is in state `T` before it sends the
    second request, and then resumes that same PID in `finally`.
  - The documentation explains that `RLIMIT_AS` counts the virtual address space of one process,
    while the cgroup limit counts the memory that the whole container actually uses. It presents
    640 MiB as an example to validate under load, with memory reserved for the other processes
    and concurrent previews.
- 2026-12-08: Revised after review round 2 (REQUEST CHANGES, 8/10).
  - Item 1: the 5 s cap is now a budget shared by all the retry waits of one preview, not a cap
    on each wait. Each wait lasts at least `Retry-After`, and the jitter only fills the room left.
    When `Retry-After` does not fit in the remaining budget, the client stops retrying and shows
    the refusal. Tests cover the retry count, the shared budget, a second wait clamped to the
    budget, and a `Retry-After` longer than the budget.
  - Item 5: the E2E test starts a watcher inside the container before the upload. The watcher
    stops the preview process as soon as it exists and confirms state `T`. A stopped child holds
    the first preview in flight, so the test cannot miss it. If no child appears, the test fails
    with an explicit message instead of passing vacuously.
  - The documentation no longer says that one memory limit always triggers first, and it
    mentions reclaim before an out-of-memory kill. `docs/api-guide.md` documents the two HTTP 422
    preview outcomes, the memory cap and the oversized outline, as not retryable.
- 2026-12-08: Revised after review round 3 (REQUEST CHANGES, 8.5/10).
  - Item 1: an error response keeps any positive integer `Retry-After`. A value too large for an
    exact number reads as the largest safe integer, so it never fits in the retry budget and the
    client shows the refusal instead of retrying after the 1 s default.
  - Item 5: the in-container hold now resumes the stopped preview process itself, when its
    standard input closes, when it is terminated, or after 120 s. The test releases it in a
    `finally` before the thread pool waits for the first preview, so a failed control request no
    longer leaves the child stopped. The wait for the hold's `ready` line is bounded to 30 s and
    fails with an explicit message.
  - The documentation and the `limit_preview_process` docstring present the raised out-of-memory
    score as a preference that the runtime can refuse, not as a guarantee that the kernel kills
    the preview first.
- 2026-12-08: Revised after review round 4 (REQUEST CHANGES, 8.5/10, E2E harness only).
  - The in-container hold records the preview PID before it sends `SIGSTOP`, and resumes that PID
    on every exit: `SIGTERM`, `SIGINT`, or `SIGHUP`, an error while it confirms state `T`, the
    end of its input, or its 120 s timeout.
  - The hold exits as soon as its input closes, also before a preview process appears. If it does
    not exit within 10 s, the test terminates it inside the container, which resumes the child,
    and then kills the `podman exec` client. The test collects its error output for at most 2 s.
  - The test times one session read while the child is confirmed stopped, so at least one bounded
    latency certainly overlaps the first preview.
- 2026-12-08: Revised after review round 5 (REQUEST CHANGES, 8.5/10, E2E harness only). The
  interactive hold protocol is replaced by a simpler design. A non-interactive in-container script
  records the preview PID, stops it, prints it to a file, and resumes it on every exit, at the
  latest 60 s after it starts. The test reads that file without blocking, and checks with separate
  `podman exec cat /proc/<pid>/stat` calls that the child is in state `T` both before and after
  the timed session read. Its cleanup sends `SIGCONT` to the child and `SIGTERM` to the script
  inside the container, each with a 10 s timeout, and then kills the `podman exec` client.
- 2026-12-08: Merged in PR #457 (`8e9400da`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-995.
