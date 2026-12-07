---
ticket: T149
linear_id: G1L-707
linear_url: https://linear.app/g1lom/issue/G1L-707/t149-investigate-e2e-worker-containers-that-need-sigkill-to-stop
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T149 - Investigate E2E worker containers that need SIGKILL to stop

## Objective

Find out why a distributed worker container did not stop on SIGTERM within 15 s during final-image
E2E. Either fix the shutdown or document why it is expected. This is part of K5 from the T139
audit, approved by the owner on 2026-10-21.

Observed on scheduled main run 39109797384 (2026-10-18), e2e-distributed-1, `service` phase:
`StopSignal SIGTERM failed to stop container md-converter-t21-distributed-worker-2 in 15 seconds,
resorting to SIGKILL`. The harness stops the workers with `podman stop --time 15` in several places
in `scripts/e2e/run.sh` (Composer snapshot restore, key-loss continuity, restart scenarios). Each
such occurrence costs 15 s. A worker that ignores SIGTERM is also an operational concern, because
OpenShift and Compose use a termination grace period.

## Scope

- Reproduce, and determine what the worker is doing when SIGTERM arrives: an idle poll, a leased
  job, a heartbeat, cleanup, or a blocked engine subprocess.
- Decide between a product fix (graceful shutdown within a documented bound) and a harness change,
  for steps where an abrupt stop is the intended scenario.
- Do not shorten the stop timeout to hide a shutdown defect.

## Acceptance criteria

- The root cause is documented with evidence.
- If it is a product defect: a fix with an integration test showing that a worker with in-flight
  work exits within the documented bound on SIGTERM, and the E2E stops no longer reach SIGKILL in
  three consecutive full hosted runs.
- If it is expected: the reason is documented, and the harness uses an explicit kill where an
  abrupt stop is the scenario.

## Dependencies

- None.

## Progress

- 2026-10-21: Created in Linear (G1L-707) from the owner-approved K5 recommendations. Not started.
- 2026-12-06: Started. A scan of the main CI logs found the same SIGKILL in 15 further runs
  (from 44856108215 to 47632600118), always at the worker stop right after `verify-checkpoint` in
  the `service` phase. That stop follows the PostgreSQL restart scenario.
- 2026-12-06: Root cause, from a hosted stack dump (run 47651494946, attempt 2, job 146093133591)
  taken with `PYTHONFAULTHANDLER=1` and SIGABRT after the 15 s grace. The main thread of worker-2
  was in `psycopg.waiting.wait_conn` under a SQLAlchemy pool checkout, and `/proc/net/tcp` showed
  its socket to PostgreSQL in `SYN_SENT`. The main engine had no connect timeout, so psycopg used
  its 130-second default. SIGTERM only sets the stop event, which the worker observes after the
  connection attempt returns. This is a product defect: an unreachable database delays shutdown
  past any reasonable termination grace period.
- 2026-12-06: Fix. `MARKWEAVE_DATABASE_CONNECT_TIMEOUT_SECONDS` (default 5, minimum 2) bounds
  each connection attempt of the main PostgreSQL engine. A mixed forward and reverse worker also
  checks the stop signal before each operation, so a failed recovery no longer chains several
  connection attempts in one turn. The documented shutdown bound is that
  timeout plus twice `MARKWEAVE_WORKER_METRICS_REQUEST_TIMEOUT_SECONDS` plus one second (about
  10 s with the defaults). The integration test
  `tests/integration/postgres/test_external_worker_shutdown.py` runs a real external worker behind
  a TCP proxy, silences PostgreSQL during the worker's in-flight connection attempt, and requires
  a clean exit within the bound on SIGTERM. It fails without the fix.
- 2026-12-06: Harness. The E2E worker stops now send SIGTERM, give both workers one shared 15 s
  grace, and fail the run if it expires or a worker exits nonzero, after dumping the stalled
  worker's Python stacks. No step needs an abrupt stop, so no explicit kill remains.
- 2026-12-06: Hosted run 1 of 3 without SIGKILL: PR #393 run 47662504229 (head `5d5411f`), all
  four E2E shards green, no `resorting to SIGKILL` and no stalled-worker message in the logs.
  Pending: runs 2 and 3, the following full main runs, to be recorded here.
- 2026-12-06: Merged in PR #393 (`3fb7020`). Hosted runs 2 and 3 without a worker SIGKILL:
  47664223003 and main CI run 47671163589 (`84f91ab`). Acceptance met; marked Done in Linear
  (G1L-707). The only SIGKILL in run 47671163589 was the T115 E2E mock OIDC claims helper, tracked
  in T181.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-707.
