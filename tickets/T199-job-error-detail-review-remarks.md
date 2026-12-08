---
ticket: T199
linear_id: G1L-971
linear_url: https://linear.app/g1lom/issue/G1L-971/t199-address-the-t192-job-error-detail-review-remarks
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T199 - Address the T192 job error detail review remarks

## Objective

T192 adds an optional `error_detail` to the job error contract (owner-approved 2026-12-07). Its
review left remarks to handle after merge.

## Acceptance criteria

- A malformed Pandoc AST no longer reports `error_detail: raw_html`; it gets a distinct detail or
  none.
- Template validation failures keep a useful message: either the detailed required-styles message
  built only from product constants, or the name of the missing style as D20 requires, with no
  template content.
- Template validation error codes carry an `error_detail` where it helps clients choose guidance.
- The `20261207_37` migration backfill uses a single `UPDATE ... CASE` statement, and a PostgreSQL
  test checks that it scrubs existing messages.
- `ConversionJob` validates `error_detail` against its enum.
- Unit, repository-contract (SQLite and PostgreSQL), and integration tests cover each item; the
  existing T131/T192 final-image assertions still pass.
- Canonical checks pass.

## Dependencies

- T192 - Key Composer failure guidance on stable error codes

## Blocking points

- Composer parts are admissible only as bug fixes under D16.

## Implementation notes

Source: T192 review S2 and review remarks on PR #429 (2026-12-07 follow-up list). If PR #429 changes
before merge, drop any remark it already resolves.

## Progress

- 2026-12-07: Created in Linear (G1L-971) from the 2026-12-07 owner-decision and follow-up
  tracking sync. Not started.
- 2026-12-08: Distinguished malformed Pandoc ASTs from raw HTML and added stable template
  validation details. Job errors preserve names of missing product-required styles and layouts.
  The migration scrubs legacy messages in one statement. The SQLite and PostgreSQL contracts
  verify the backfill and error detail validation, and Composer integration tests cover the
  durable failure returned by both storage profiles. The existing final-image Composer assertions
  passed on rootless standalone and distributed deployments.
- 2026-12-08: Merged in PR #444 (`5604b7d6`) after required checks; Done in Linear. Review rounds 1
  and 2 informational notes are tracked in T217.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-971.
