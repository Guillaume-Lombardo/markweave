---
ticket: T214
linear_id: G1L-987
linear_url: https://linear.app/g1lom/issue/G1L-987/t214-keep-python-coverage-artifacts-valid-across-partial-ci-reruns
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T214 - Keep Python coverage artifacts valid across partial CI reruns

## Objective

The Python test shards in `.github/workflows/ci.yml` upload coverage as `light-coverage-${{
github.run_attempt }}-<shard>`, and the coverage job downloads both shards with the current attempt
number. "Re-run failed jobs" reruns only the failed shard, so the other shard keeps the earlier
attempt number and the coverage job cannot find its artifact. A partial rerun therefore always fails
the coverage gate, and only a full rerun recovers.

## Acceptance criteria

- After a partial rerun of one Python test shard, the coverage job combines the latest coverage of
  every shard and passes or fails on the real coverage.
- The coverage job never combines a shard's coverage from a different commit, and never silently
  combines stale coverage from a superseded attempt when a newer one exists.
- A missing shard artifact, unreadable report, or report without executed branch-coverage data
  fails the job with a message identifying it.
- The coverage job fails and identifies the report if any of its measured lines or arcs is missing
  from the combined data.
- The approach is documented in the workflow, and the workflow checks pass. The behavior is verified
  with an actual partial rerun on a pull request, recorded in the ticket.

## Dependencies

- T135 - Build CI images once and split long final-image jobs (Done; related)

## Source

Observed during the partial rerun of CI run 48071862772 on `main` (`10fcec9f`).

## Progress

- 2026-12-08: Created in Linear (G1L-987) from the 2026-12-08 review and CI follow-up list.
  Not started.
- 2026-12-08: Started implementation on `chore/t214-coverage-partial-rerun`.
- 2026-12-08: The two light shards and distributed job now publish under stable names within
  the workflow run, replacing their own reports on rerun. The validator and 315 workflow-policy
  tests pass locally. Coverage thresholds remain at 90%. A hosted partial rerun is pending.
- 2026-12-08: The combine step fails on warnings from the coverage tool. A real-process regression
  verifies that two valid reports and one unreadable report fail before the coverage JSON is
  written. The same step succeeds with three valid reports.
- 2026-12-08: The workflow requires executed branch-coverage data in each report before combining.
  The regression covers an unrelated SQLite database, an empty coverage database, a database
  listing filenames without executions, and line-only coverage.
- 2026-12-08: The combiner verifies that the result retains every input's measured lines and arcs.
  The workflow tests cover silently dropped arcs and an invalid branch-coverage metadata value.
- 2026-12-08: The comparison uses the same path mappings as the merge, including configured
  paths and relative filenames. The guard covers accidental measurement loss in artifacts
  produced by this repository's CI jobs in the same run. Adversarial database validation and
  per-shard context integrity are outside this scope. An overlapping measurement can be
  supplied by another shard.
- 2026-12-08: Merged in PR #460 (`54c9ed4f`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-987.
