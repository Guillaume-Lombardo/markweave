---
ticket: T212
linear_id: G1L-985
linear_url: https://linear.app/g1lom/issue/G1L-985/t212-make-the-action-smoke-artifact-download-reliable
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T212 - Make the Action smoke artifact download reliable

## Objective

The `Download the converted artifact` step of `.github/workflows/action-smoke.yml` failed with
`Artifact not found` less than one second after the Action uploaded the artifact (PRs #433 and #435,
2026-12-07). A rerun passed both times. The smoke workflow gates T121 adoption, so a lookup race
must not fail it.

## Acceptance criteria

- The download step no longer looks the artifact up by name right after upload. It downloads by the
  artifact ID returned by the upload step, or retries the lookup with a short, bounded backoff.
- If the Action does not expose the artifact ID, the Action adds it as an output, and `action.yml`
  documentation is updated.
- A genuinely missing artifact still fails the workflow with a clear message after the bounded wait.
- Workflow validation (the repository's CI workflow checks) passes.

## Dependencies

- T121 - Provide a GitHub Action and a pre-commit hook (related)
- T196 - Add local PPTX conversion for the CLI and the GitHub Action (Done; related)

## Source

CI flake observed on PR #433 and PR #435.

## Progress

- 2026-12-08: Created in Linear (G1L-985) from the 2026-12-08 review and CI follow-up list.
  Not started.
- 2026-12-08: The Action exposes the upload's `artifact-id` output (documented in `action.yml` and
  `docs/github-action-pre-commit.md`). The smoke workflow requires a numeric ID, downloads by
  `artifact-ids` instead of by name, and retries once after 10 seconds because
  `actions/download-artifact` still resolves IDs through the run's artifact listing. A missing
  artifact fails the retry with "None of the provided artifact IDs were found", and the
  verification step names any missing file. `scripts/ci/validate_ci.py` allows
  `continue-on-error` only on the first smoke download and pins both retry conditions; the
  canonical digest and tests are updated.
- 2026-12-08: Merged in PR #455 (`ef2fd640`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-985.
