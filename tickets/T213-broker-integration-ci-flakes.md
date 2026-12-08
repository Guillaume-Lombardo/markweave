---
ticket: T213
linear_id: G1L-986
linear_url: https://linear.app/g1lom/issue/G1L-986/t213-stabilize-the-broker-integration-tests-under-ci-load
status: Backlog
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

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-986.
