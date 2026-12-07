---
ticket: T148
linear_id: G1L-706
linear_url: https://linear.app/g1lom/issue/G1L-706/t148-spike-shorten-reverse-worker-leases-in-the-e2e-runtime
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T148 - Spike: shorten reverse worker leases in the E2E runtime

## Objective

Find out whether shorter reverse worker leases in the E2E runtime can shorten the reverse recovery
scenarios without weakening them or causing flakes. This is part of K5 from the T139 audit,
approved by the owner on 2026-10-21 as a measured spike.

Measured on scheduled main run 39109797384 (2026-10-18), shard 2 (`reverse-lifecycle` phase):

- `verify` after the worker-restart fault took 39.9 s;
- `verify` after the broker-restart fault took 39.5 s;
- `verify-member` took 34.6 s.

Recovery requires a new attempt (`attempt >= 2`), so these steps wait for the lease to expire.
`scripts/e2e/runtime-settings.sh` sets `MARKWEAVE_REVERSION_WORKER_LEASE_SECONDS=30` and
`MARKWEAVE_REVERSION_WORKER_RECOVERY_LEASE_SECONDS=30`, with a 1 s heartbeat. The only
configuration constraint is that the heartbeat stays shorter than the lease.

## Scope

- Evaluate E2E-only lease values of about 8 to 10 s against the broker dispatch, termination and
  cgroup-emptiness budgets that T137 introduced, and against
  `MARKWEAVE_REVERSION_WORKER_MAX_DURATION_SECONDS=30`.
- Run the reverse lifecycle phases repeatedly with the candidate values, on hosted runners under
  load. Report the saving and any premature recovery or flake.
- Change nothing in the product defaults.

## Acceptance criteria

- A recommendation with evidence: adopt the values, with the measured saving over at least five
  hosted runs and no premature recovery; or reject them, with the observed failure mode.
- If adopted, a follow-up change keeps every recovery assertion, and both profiles pass three
  consecutive full hosted runs.

## Dependencies

- T137 (bounded broker termination). Done.

## Progress

- 2026-10-21: Created in Linear (G1L-706) from the owner-approved K5 recommendations. Not started.
- 2026-12-07: Started the E2E-only spike on `chore/t148-reverse-lease-spike`. Evaluate 10 s for
  the worker and recovery leases, using the existing recovery assertions and 30 s maximum attempt
  duration.
- 2026-12-07: Opened draft [PR #408](https://github.com/Guillaume-Lombardo/markweave/pull/408).
  The first complete E2E matrix passed in
  [run 47759155533](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47759155533)
  at `03466abc`. The manual run's release-alignment check failed on an anonymous GitHub API read.
  The draft's own CI gate passed.
- 2026-12-07: Merged in PR #408 (`50bcf98`) and marked Done in Linear (G1L-706). The flaky GitHub
  release read in the public alignment check is tracked in T191.

## Hosted measurements

The candidate was tested at `03466abc` with the same product source as the 30 s baseline
(`b7a51b65`). The 10 s worker and recovery leases use the existing 1 s heartbeat and 30 s maximum
attempt duration. The harness keeps T137's 5 s broker dispatch deadline, 4.5 s dispatch budget
after reserving response time, and derived 1.25 s cgroup emptiness bound. The 10 s broker
hard-shutdown bound and 10 s autonomous attempt-unit deadline still apply. The 20 s Podman
command ceiling outside dispatch also remains in place. The existing assertions require durable
termination proof and keep premature recovery and overlapping attempts observable.

Shard 2 log timestamps measure from the verified worker kill or broker supervisor exit to the
first successful `verify`, and from successful persistent-member preparation to the first
successful `verify-member`. These intervals include setup and readiness waits. Broker restart
runs in the `browser-runtime` phase. Phase totals come from the harness.

| Run / attempt | Profile | Lease (s) | Worker restart (s) | Broker restart (s) | Persistent member (s) | Reverse lifecycle phase (s) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| [47754302528 / 1](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47754302528/job/146415901810) | Standalone | 30 | 36.9 | 36.9 | 34.5 | 98 |
| [47754302528 / 1](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47754302528/job/146415901847) | Distributed | 30 | 40.9 | 41.1 | 36.1 | 116 |
| [47759155533 / 1](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47759155533/job/146431747588) | Standalone | 10 | 17.2 | 17.2 | 14.3 | 58 |
| [47759155533 / 1](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47759155533/job/146431747519) | Distributed | 10 | 17.7 | 17.6 | 14.6 | 61 |
| [47761632202 / 1](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47761632202/job/146439405943) | Standalone | 10 | 19.3 | 18.3 | 14.9 | 64 |
| [47761632202 / 1](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47761632202/job/146439405880) | Distributed | 10 | 21.2 | 20.9 | 16.5 | 75 |
| [47764268023 / 1](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47764268023/job/146448017163) | Standalone | 10 | 19.5 | 19.4 | 15.1 | 69 |
| [47764268023 / 1](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47764268023/job/146448016827) | Distributed | 10 | 18.6 | 57.5 | 15.1 | 67 |
| [47759155533 / 2](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47759155533/job/146454283342) | Standalone | 10 | 18.4 | 18.6 | 14.6 | 62 |
| [47761632202 / 2](https://github.com/Guillaume-Lombardo/markweave/actions/runs/47761632202/job/146457809240) | Distributed | 10 | 17.5 | 17.9 | 14.3 | 60 |

**Recommendation: adopt 10 s for both E2E leases.** The median savings against the same-source
baseline ranged from about 18 to 23 s per verification across the two profiles. The candidate's
`reverse-lifecycle` phase took 58–75 s, compared with 98–116 s at 30 s. The 57.5 s distributed
broker-restart interval in run 47764268023 exceeded its 41.1 s baseline. The logs do not isolate
the delay within that interval, and the proof assertions passed.

All four final-image E2E shards passed on each of the three consecutive full dispatches. Two
targeted shard 2 reruns brought the sample to five hosted executions and eight profile
observations. Every restart and slice-member assertion passed, including first-attempt
completion for transient members and exact, persisted termination proof for recovery. No
premature recovery or reverse lifecycle test failure was observed.

The manual workflow gate failed on runs 47759155533 and 47764268023 because the anonymous
GitHub release API read returned an invalid response. Run 47761632202 and the draft PR checks
passed that check. The E2E matrix stayed green on all three dispatches.

Local verification passed Bash syntax, emitted settings, `git diff --check`, Ruff format and
lint, `ty`, 315 targeted tests, and the canonical filtered suite (7,703 passed, 242 deselected).
The first local invocation inherited an ignored SIGINT from the background launcher and failed
two Docker test-service lifecycle tests. Both passed in the full filtered rerun under `heavy`
with SIGINT restored. The unfiltered local suite was skipped because Pandoc, Mermaid CLI, and
LibreOffice are unavailable on the host. The hosted document-engine and container jobs passed on
the full dispatches.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-706.
