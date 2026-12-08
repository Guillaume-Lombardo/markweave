---
ticket: T206
linear_id: G1L-978
linear_url: https://linear.app/g1lom/issue/G1L-978/t206-offer-html-and-odt-in-the-browser-and-fix-round-9-ui-regressions
status: In Progress
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T206 - Offer HTML and ODT in the browser and fix round-9 UI regressions

## Objective

T122 added HTML and ODT outputs to the API and CLI. Its acceptance criterion requires them to be selectable in the browser, which is still missing. The round-9 design review of main also found regressions introduced after round 8. This ticket closes both.

## Acceptance criteria

- The 2docx output selector offers `DOCX · PDF · HTML · ODT · DOCX + PDF` as one single-choice segmented group. All five fit on one row at 320, 375, and 390 px.
- With HTML and a template selected, one muted line reads "Template styles don't apply to HTML." The PDF profile is shown and sent only for PDF and DOCX + PDF.
- Browser-created HTML and ODT conversions download as `.html` and `.odt`, covered by an E2E test against the final image.
- Composer failure alerts show no raw diagnostic code. The location reads "at line L, column C", and the code appears only inside the generation details.
- Composer History uses human labels and hides revision IDs and provenance outside "Changes and source details".
- The version subscript stays on the wordmark line at 375 px and above.
- Progress copy names the requested format ("Creating the PDF file").
- "Reset password" stays on one line.
- Recent rows show the output format, and Recent lists 8 rows.
- "Convert current source" appears only when a source is loaded.
- The design council scores every seat above 9.5.

## Dependencies

T122 (Done), round-8 UX decisions.

## Progress

- 2026-12-08: Started from the round-9 design review. Its F9-1 through F9-8 decisions define the implementation. Composer changes are limited to presentation under the scope freeze.
- 2026-12-08: Implemented F9-1 through F9-8 and verified browser-created HTML and ODT downloads
  with the production frontend and the standalone 0.10.0 backend. The round-10 capture set is
  ready for the design council review.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-978.
