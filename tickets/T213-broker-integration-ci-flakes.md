---
ticket: T213
linear_id: G1L-986
linear_url: https://linear.app/g1lom/issue/G1L-986/t213-stabilize-the-broker-integration-tests-under-ci-load
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T213 - Stabilize the broker integration tests under CI load

## Objective

Broker integration tests failed intermittently on `main` at `10fcec9f` (CI run 48071862772):

- Attempt 1: two `real_unix` tests in `tests/integration/broker/test_reversion_worker_supervisor.py`
  failed with "Broker dispatch deadline expired".
- Attempt 3:
  `tests/integration/broker/test_broker_process_integration.py::test_systemd_user_service_runs_workspace_success_and_failure[unix]`
  failed with a `RUNTIME_FAILURE` on collect.
- PR #453, CI run 48094481796, job "Python tests (0)":
  `tests/integration/sqlite/test_sqlite_webhooks.py::test_delivery_to_real_receivers` found the
  plain delivery not `succeeded` after `dispatcher.stop()` (added to scope on 2026-12-08).

Reruns passed. Flaky checks on `main` block all work under the red-main rule, so the cause must be
found and fixed rather than retried.

## Acceptance criteria

- The root cause of each failure is identified from the CI logs and recorded in the ticket: a test
  timing assumption, a product race, or runner load.
- A product race is fixed in the product with a regression test. A timing assumption is fixed in the
  test without weakening what it verifies (no blanket deadline increase without a measured
  justification).
- Each affected test passes repeatedly under concurrent CPU load in a local or CI stress run, with
  the repetition count recorded.
- Required markers (`requires_linux`, `requires_podman`, …) are unchanged or corrected.

## Dependencies

- T137 - Fix the racy cgroup emptiness assertion in the rootless Podman broker integration test
  (Done; related)
- T148 - Spike: shorten reverse worker leases in the E2E runtime (Done; related)
- T201 - Cap reverse-conversion job lease recovery attempts (Done; added the supervisor tests)

## Source

CI run 48071862772 on `main` (`10fcec9f`).

## Progress

- 2026-12-08: Created in Linear (G1L-986) from the 2026-12-08 review and CI follow-up list.
  Not started.
- 2026-12-08: First analysis, superseded by the review entry below: all three read as test
  timing assumptions.
  - Supervisor tests ("Broker dispatch deadline expired"): the fatal dispatch watchdog fired after
    the test bodies completed, on two xdist workers (gw0, gw2) at the same moment, which points to
    a host-wide stall. Measured locally, the slowest dispatch was 0.175 s with four CPU burners and
    a concurrent fsync writer, against a 2 s deadline. The tests verify supervisor semantics, while
    `test_unix_broker_transport.py` covers the watchdog with tight bounds, so their transport
    deadline is now 10 s with the justification in the test. The lost-acknowledgement test now
    requires `RECONCILIATION_INCOMPLETE` instead of any `BrokerError`, so a transport failure can no
    longer pass silently.
  - Systemd workspace test `[unix]` (collect `RUNTIME_FAILURE`): one collect runs up to seven
    sequential rootless Podman commands in a 1.8 s budget (2 s minus the 10 % response reserve).
    The broker refuses a collect whose budget expires with `RUNTIME_FAILURE`, as documented in
    `docs/reverse-broker-deployment.md`. A collect took 0.17-0.25 s idle and up to 0.58 s under
    load locally. The `[mtls]` variant already used 10 s; both variants now share a 10 s bound.
  - Webhook delivery test: the receiver records a request before it answers, and the test stopped
    the dispatcher on receipt. A stop that interrupts the exchange returns the delivery to the
    queue without consuming an attempt, as `docs/webhooks.md` documents (at-least-once delivery).
    The test now waits for the persisted `succeeded` state before it stops the dispatcher.
  - Stress evidence under four CPU burners and a concurrent fsync writer: the supervisor and
    webhook files (20 tests) passed 20 of 20 iterations with `-n 4`; the systemd workspace test
    `[unix]` passed 5 of 5 iterations at the original 2 s bound, and both variants passed 5 of 5
    iterations after the change (slowest collect 0.40 s).
    Markers are unchanged.
- 2026-12-08: Review r1 of PR #454 found two product races behind the broker failures. Both
  are fixed in the product with regression tests.
  - Collect race (systemd workspace `[unix]`): `podman cp` (Podman 4.9.3, Buildah copier) sizes
    the TAR header from an `lstat`, then opens the path. The attempt can atomically replace the
    146-byte `pending` marker with the 147-byte `complete` marker in between. The copy then fails,
    and the broker reports `RUNTIME_FAILURE` and loses `ready`. The CI log cannot tell this from
    budget exhaustion. The runtime now copies `response.state` once more after a failed copy, and
    only after it revalidates the live incarnation; a second failure stays fatal. A
    fixed-size marker was rejected because released attempt images and brokers decode the
    canonical marker bytes strictly. The unit tests force the replacement between the size read
    and the open, and fail without the fix.
  - Late watchdog (supervisor tests, "Broker dispatch deadline expired"): the watchdog checked
    the deadline before it checked completion, so a watchdog scheduled late stopped the server
    even when the dispatch had finished in time. The two printed traces come from the Pytest
    summary and do not prove a simultaneous host stall. Both transports now record the monotonic
    end of the dispatch (`DispatchCompletion`) and judge that instant against the deadline. A
    dispatch that really overruns still stops the server. Unit tests cover both orderings with
    a controlled clock in each transport.
  - Deadlines: both integration files keep 10 s, with a revised justification in the tests.
    These tests do not cover the transport deadline. The supervisor dispatch takes under 0.2 s,
    but a 1.8 s budget leaves no room for a scheduling stall on a shared runner. The systemd
    collect runs up to seven rootless Podman commands (0.58 s under load), and budget exhaustion
    cannot be ruled out from the job log.
  - Webhooks: the delivery test keeps waiting for the persisted `succeeded` state. A new
    contract, run on SQLite and PostgreSQL, blocks the receiver's response over HTTP, then
    HTTPS, and stops the dispatcher mid-exchange. It checks that the stop returns in under 5 s,
    the delivery goes back to `pending` with zero attempts and no lease, and a restarted
    dispatcher delivers it with one attempt under the same `webhook-id`.
  - Stress evidence under four CPU burners and a concurrent fsync writer: the supervisor and
    SQLite webhook files (21 tests) passed 5 of 5 iterations with `-n 4`, and both systemd
    workspace variants passed 3 of 3 iterations. Markers are unchanged.
- 2026-12-08: Review r2 approved PR #454. Follow-ups applied: only a `podman cp` that exits with
  a refused status (`PodmanCommandExitError`) triggers the second marker copy, while exceeded
  bounds, an expired budget and a rejected archive fail at once. `response.json` and
  `result.bin` are copied exactly once, with tests for each case.
- 2026-12-08: Merged in PR #454 (`a52ebc92`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-986.
