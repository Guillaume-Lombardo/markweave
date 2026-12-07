---
ticket: T192
linear_id: G1L-963
linear_url: https://linear.app/g1lom/issue/G1L-963/t192-key-composer-failure-guidance-on-stable-error-codes
status: Backlog
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T192 - Key Composer failure guidance on stable error codes

## Objective

T131 shows raw-HTML guidance when a Composer generation fails, but chooses it by matching the
error message text. A wording change would silently drop the guidance. Template validation
messages shown to the author should also be checked for template content.

## Acceptance criteria

- The workspace chooses guidance from a stable error code or detail, not from message text.
- Template validation failure messages exposed to Composer authors contain no template content.
- Unit tests cover both. Existing T131 integration and final-image tests still pass.

## Dependencies

- T131 - Show the stable failure reason of Composer generations

## Blocking points

- Composer is feature-frozen by D16. This ticket is admissible only as a bug fix under the freeze
  rule in section 3.7 of the product specification.
- 2026-12-07 owner decision: the additive, optional `error_detail` field on the job error
  contract (for example `raw_html`) is approved. PR #429 carries the change.

## Implementation notes

Source: T131 review nit (PR #413). If no stable sub-code exists for raw HTML, add one to the
existing job error contract rather than a Composer-only field.

## Progress

- 2026-12-07: Created in Linear (G1L-963) from the post-merge follow-up review of the
  2026-12-06/07 deliveries. Not started.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-963.
