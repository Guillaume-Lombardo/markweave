---
ticket: T190
linear_id: G1L-961
linear_url: https://linear.app/g1lom/issue/G1L-961/t190-decide-on-a-local-pptx-conversion-mode-for-the-github-action
status: Backlog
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

- Owner decision.

## Implementation notes

Source: the G1L-652 (T121) comment of 2026-12-07 after PR #409 merged. Editable PPTX generation
exists in the service (T82); the question is whether the local mode should run it without a
server.

## Progress

- 2026-12-07: Created in Linear (G1L-961) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-961.
