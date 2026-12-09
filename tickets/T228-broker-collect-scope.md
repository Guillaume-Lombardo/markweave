---
ticket: T228
linear_id: G1L-1001
linear_url: https://linear.app/g1lom/issue/G1L-1001/t228-scope-broker-collect-failures-to-the-attempt-instead-of-the
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T228 - Scope broker collect failures to the attempt instead of the broker ready state

## Objective

A reverse attempt can currently stall other attempts by returning an invalid completion marker.
Scope failures caused by attempt-controlled data to the originating attempt.

## Acceptance criteria

- Collect failures caused by attempt-controlled data (markers, outputs, exit status) fail only that
  attempt, with a recorded reason.
- Broker-wide readiness is dropped only for broker-side faults (inventory, runtime or socket
  failures), as specified for T71 recovery.
- Integration tests with the real broker cover an attempt that writes an invalid marker while
  another attempt completes successfully, and a genuine broker-side fault still triggers
  reconciliation.

## Dependencies

- T213 - Stabilize the broker integration tests under CI load (Done).

## Implementation boundary

A robustness and security fix within the D15 reverse-conversion freeze. Preserve the T71
termination-proof and reconciliation rules.

## Progress

- 2026-12-08: Started implementation. Reported during T213 review round 2 (PR #454).
- 2026-12-08: Verified receipt-bound collect failures, T71 proof-before-failure handling, and
  fail-closed reconciliation after an inventory fault. Ruff, ty, 790 targeted unit tests, and three
  real-broker integration tests against the locally built rootless attempt image passed.
- 2026-12-08: Addressed review R1. The broker identifies Podman deadline exits as `timed_out` and
  still requires termination proof. Real Podman coverage now includes missing metadata, an external
  kill, deadline expiry, and a paused runtime that blocks admission until reconciliation. Ruff, ty,
  335 targeted unit tests, and six real-broker integration tests passed.
- 2026-12-08: Addressed review R2. The broker allows one second of elapsed-time skew for conmon's
  `-1` exit code and keeps the existing 250 ms margin for exit code `137`. A broker service
  regression test rejects a rollback of the `timed_out` response allowlist. Ruff, ty, 339 targeted
  unit tests, and six real-broker integration tests passed.
- 2026-12-08: Merged in PR #466 (`bc876611`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-1001.
