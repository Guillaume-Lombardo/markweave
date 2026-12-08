---
ticket: T207
linear_id: G1L-979
linear_url: https://linear.app/g1lom/issue/G1L-979/t207-let-operators-lift-the-blockquote-work-bound-and-add-real-payload
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T207 - Let operators lift the blockquote work bound and add real-payload regressions

## Objective

T198 limits blockquote parsing by CPU time and by the amount of work per parse. Some valid
one-megabyte documents hit the work bound even when operators raise the timeout. Give operators
a way to accept legitimate documents that need more parsing work.

## Acceptance criteria

- Scale the work allowance with the timeout or derive it from a line-visit limit that operators
  can raise above 256. The one-megabyte documents from the review convert with raised limits.
- Document which setting raises each bound.
- Run a real-clock regression with generic Markdown fixtures generated in code. Verify bounded
  refusal at default blockquote limits and successful conversion with raised limits.
- Remove the stray leading `+` from each excerpt in `tests/blockquote_corpus.py`.
- Optionally share one blockquote budget per local CLI validation or remote packaging operation.

## Dependencies

- T198 - Bound quadratic markdown-it-py blockquote parsing in the service

## Implementation notes

Decision: the real-clock regressions use generic Markdown shapes generated in code instead of
the private review inputs. `alternating_fence_quotes` in `tests/blockquote_corpus.py` repeats
runs of `` > ``` `` and `x` lines. T182 remains the private disclosure channel for reproduction
inputs, which never enter the repository.

Follow-up for the optional CLI scope: `markweave validate` and the bibliography path in remote
packaging still use per-parse defaults. Share a configured blockquote budget across each
operation in separate work.

## Progress

- 2026-12-08: Started implementation from the T198 squash commit on `main`.
- 2026-12-08: Linked the work allowance to the visit limit above 256 and documented the two
  settings. Unit tests check the default allowance and the larger allowance at 512 visits.
- 2026-12-08: Capped the visit setting at 65,536, documented sizing, and restored standalone
  final-image coverage at defaults. Added real-clock coverage for ordinary Markdown with
  reduced and raised limits and a raised-limit CLI check inside the final image.
- 2026-12-08: Removed the integration test that replaced work-limit constants. The synthetic
  work-allowance regression runs as a unit test.
- 2026-12-08: Added real-clock regressions with the generated shape. At default limits, the
  Pandoc integration refuses one-megabyte inputs with 100-line and 200-line runs within a 6 s
  CPU bound (3.3–3.6 s measured). It also refuses a 100 KB input with 100-line runs and converts
  it to DOCX at 1,024 visits and 20 s. The final-image CLI refuses that input at defaults in
  under 10 s and converts it with raised limits. The standalone API preview refuses it at
  defaults.
- 2026-12-08: Merged in PR #439 (`715a2115`) after required checks; Done in Linear. The optional
  shared budget for `markweave validate` and remote packaging is tracked in T224.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-979.
