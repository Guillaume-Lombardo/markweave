---
ticket: T217
linear_id: G1L-990
linear_url: https://linear.app/g1lom/issue/G1L-990/t217-address-the-t199-job-error-detail-review-notes
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T217 - Address the T199 job error detail review notes

## Objective

Rounds 1 and 2 of the review of PR #444 (T199) passed with informational notes. This ticket
addresses them.

Round 1:

1. A malformed Pandoc AST is classified as a validation failure. It is an engine fault and should
   use the engine error classification.
2. `CHANGELOG.md` does not list the new `error_detail` values.
3. Migration `20261207_37_job_error_detail` could guard its backfill with `IS DISTINCT FROM`, so it
   does not rewrite rows that already hold the target value. Optional.

Round 2:

4. The PPTX missing-layout test builds a DOCX job. It should use a PPTX job.
5. The `JobFailure` detail check belongs in a unit test rather than an integration test.

## Acceptance criteria

- Items 1, 2, 4 and 5 are fixed, with tests for the classification change.
- Item 3 is applied or rejected with a recorded reason. A migration change keeps upgrade and
  downgrade tests passing on SQLite and PostgreSQL and does not alter already-migrated data.
- Canonical checks pass with the coverage gates met.

## Dependencies

- T199 - Address the T192 job error detail review remarks (Done)

## Source

Review rounds 1 and 2 of PR #444, informational notes.

## Progress

- 2026-12-08: Created in Linear (G1L-990) from the 2026-12-08 review and CI follow-up list.
  Not started.
- 2026-12-08: Started on branch `fix/t217-job-error-detail-notes`. Resolution per item:
  1. Fixed. `invalid_pandoc_ast()` now raises `pandoc_failure` with the message "Pandoc produced an
     invalid document structure." and keeps the `invalid_pandoc_ast` detail. Unit tests in
     `tests/unit/conversion/test_pandoc.py` and `test_html_policy.py` assert the code for every
     malformed AST case, and the shared Composer failure contract checks it end to end on SQLite
     and PostgreSQL. `docs/api-guide.md` documents the pairing. Review round 2 found that an
     unmatched closing bracket in the reader or citeproc output still tripped the streaming depth
     check as a Markdown limit error. The bounds check now reports negative depth as
     `invalid_pandoc_ast`, keeps the size and maximum-depth limit errors, and keeps the BibTeX
     normalization error for the bibliography reader.
  2. Fixed. `CHANGELOG.md` lists `invalid_pandoc_ast` and every `template_` detail under
     Unreleased.
  3. Declined. Migration `20261207_37_job_error_detail` shipped in v0.10.0, so most databases
     have already applied it and a further edit reaches only databases still upgrading from an
     earlier release. Its update already touches only `template_integrity` rows whose message
     starts with a known code prefix. The guard would skip only rows that already hold the target
     summary, and rewriting such a row to the same value has no visible effect: no trigger fires
     on `error_message` and no other column changes. Editing a released migration again carries
     more risk than the saved no-op writes are worth.
  4. Fixed. The missing-layout processor test builds a PPTX job, takes its error from
     `inspect_layouts`, and checks the full job message and error code, and that the source is never read.
  5. Fixed. `JobFailure` detail validation is unit-tested in `tests/unit/jobs/test_job_models.py`;
     the SQL contract no longer repeats it.
- 2026-12-08: Merged in PR #458 (`de2c792c`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-990.
