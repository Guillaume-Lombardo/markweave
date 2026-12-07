---
ticket: T118
linear_id: G1L-648
linear_url: https://linear.app/g1lom/issue/G1L-648/t118-add-pdfa-and-tagged-accessible-pdf-output
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T118 - Add PDF/A and tagged accessible PDF output

## Objective

Offer archival PDF/A and tagged, accessible PDF through LibreOffice export options.

Created from the repository analysis accepted by the owner on 2026-10-09 (section: competitor features).

## Acceptance criteria

- Job or template option selects PDF/A level (for example PDF/A-2b) and tagged PDF.
- Fonts are embedded; the traceability manifest records the selected profile.
- CI validates outputs with a pinned veraPDF (or equivalent) validator.
- Golden and final-image E2E coverage in both profiles.

## Dependencies

- T96 - Approve the 2026-10 scope changes in the product specification

## Blocking points

- Decision D4 recorded in specification section 3.7 (PDF/A-2b and tagged PDF; no PDF/UA conformance claim).
- Validate in CI with the official veraPDF container image pinned by digest; do not add Java to the product image. PDF/A export uses `--convert-to` filter options and does not need the T111 UNO path (owner-approved 2026-10-09).
- Sequencing: start only after the in-progress Composer iterations T89, T90 and T91 are Done (work-in-progress limit accepted on 2026-10-09). This is an ordering rule, not a Linear blocking relation.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
- 2026-12-07: Started implementation on `feat/t118-pdfa-tagged-pdf` after confirming T89, T90,
  T91, and T96 are Done.
- 2026-12-07: Added PDF/A-2b and tagged PDF profiles, frozen at submission, with font checks and
  traceability of the export outcome. The rootless image passed the PDF profile workflow in
  standalone and distributed mode. The digest-pinned veraPDF 1.30.4 image validated both PDF/A-2b
  results.
- 2026-12-07: Applied the pre-merge review findings to accept custom style roles, check the
  PDF/A-2b output intent, and document the scope of strict mode on profile fallback.
- 2026-12-07: Merged in PR #402 (`24eea45`) and marked Done in Linear (G1L-648).

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-648.
