---
ticket: T190
linear_id: G1L-961
linear_url: https://linear.app/g1lom/issue/G1L-961/t190-decide-on-a-local-pptx-conversion-mode-for-the-github-action
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T190 - Decide on a local PPTX conversion mode for the GitHub Action

## Objective

T121 delivered a GitHub Action that builds DOCX and PDF offline with the published image. It
cannot build PPTX, because local (serverless) CLI conversion has no PPTX mode. Adding one is a new
capability. T121 stays In Progress until this is settled.

**Owner decision needed.** Do not implement before the decision is recorded.

## Acceptance criteria

- The owner's decision is recorded: add a local PPTX mode, or drop PPTX from T121's objective.
- If approved, the decision is added to section 3.7 of the product specification and an
  implementation ticket with acceptance criteria is created.
- If declined, T121's objective and documentation are narrowed to DOCX and PDF, so T121 can close.
- Separately, record when batch selection in the Action is enabled: after adoption of a published
  image that contains T120.

## Dependencies

- T121 - Provide a GitHub Action and a pre-commit hook (this ticket blocks its completion)
- T106 - Add local serverless CLI conversion

## Blocking points

- None. The owner decided on 2026-12-07 (see Progress).

## Implementation notes

Source: the G1L-652 (T121) comment of 2026-12-07 after PR #409 merged. Editable PPTX generation
exists in the service (T82); the question is whether the local mode should run it without a
server.

## Progress

- 2026-12-07: Created in Linear (G1L-961) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.
- 2026-12-07: Owner decision: add a local PPTX mode. Recorded as D22 in section 3.7 of the
  product specification: local conversion gains PPTX output with the same validation, limits, and
  template rules as the service's PPTX output. Implementation ticket T196 (G1L-968) created; it
  blocks T121. Batch selection in the Action: T120 is merged, and batch selection activates when
  release adoption pins a published image that contains T120 (unchanged from T121). Done with the
  decision record PR.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-961.
