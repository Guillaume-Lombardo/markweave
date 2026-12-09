---
ticket: T226
linear_id: G1L-999
linear_url: https://linear.app/g1lom/issue/G1L-999/t226-stabilize-the-admin-template-row-menu-delete-focus-test
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T226 - Stabilize the admin template row-menu delete focus test

## Objective

`web/tests/admin-templates-failure-coverage-2.test.tsx` > "deleting directly from the row menu
returns focus to template search" failed intermittently on PR #453 (CI run 48094481796,
attempt 2). The "Manage template" dialog was still open when the test expected it to close.
A rerun passed.

## Acceptance criteria

- Identify whether the test missed a wait for the dialog close transition or the product has a
  focus or close race.
- Fix a test timing assumption with an explicit wait for dialog removal and no fixed sleeps. If
  the product has a race, fix it and add a regression test.
- Pass the test repeatedly under load with `--maxWorkers=1` and record the repetition count.

## Dependencies

- None.

## Source

CI run 48094481796 on PR #453.
The workflow comes from [T17](T17-administration-ui.md) and its focus restoration coverage from
the [T63](T63-nextjs-administration-session-settings.md) migration.

## Progress

- 2026-12-08: Moved to In Progress and created the repository mirror.
- The CI log shows the empty "Manage template" dialog with its `open` attribute still set after
  the success notice rendered. The separate confirmation dialog closes first. The management
  dialog closes in a React effect, so the success notice alone does not establish that it has
  closed. The test now waits for all dialogs to leave the accessibility tree and for the search
  field to regain focus. The neighboring creation test also waits for its dialog to close before
  reopening it to verify the form reset.
- The fixed test passed 30 consecutive Vitest runs with `--maxWorkers=1`. The test runner and a
  busy process shared one CPU. The original test passed 10 runs under the same local load. All
  40 tests in the three targeted administration suites passed with one worker.
- 2026-12-08: Merged in PR #465 (`3e951ced`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-999.
