---
ticket: T206
linear_id: G1L-978
linear_url: https://linear.app/g1lom/issue/G1L-978/t206-offer-html-and-odt-in-the-browser-and-fix-round-9-ui-regressions
status: Done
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
- The phone header stays on one row with the version inline at 360, 375 and 390 px. At 390 px it uses the page's 16 px rail.
- Each 2docx output label is at least 40 px high at 320, 375 and 390 px while the group is at most 44 px high. The template picker is described by the HTML hint when visible. Both segmented controls show a lighter selected chip in dark mode.
- Composer names the displayed and selected revisions during preview replacement, and the download follows the displayed revision. Generation status is capitalized and shows a disclosure only when there is detail. Generation selects use the full mobile width, and download and restore use consistent buttons.
- Failure alerts give the reason and guidance distinct text treatments. Recent row tooltips show filenames and format labels truncate.
- Composer keeps one download control in the same toolbar position during the first preview load, first failure and ready state at 640 px.
- DOCX pages fit the preview on first render at 390 and 1440 px, and later revisions keep a manually chosen zoom.
- The design council scores every seat above 9.5.

## Dependencies

T122 (Done), round-8 UX decisions.

## Progress

- 2026-12-08: Started from the round-9 design review. Its F9-1 through F9-8 decisions define the implementation. Composer changes are limited to presentation under the scope freeze.
- 2026-12-08: Implemented F9-1 through F9-8 and verified browser-created HTML and ODT downloads
  with the production frontend and the standalone 0.10.0 backend. The round-10 capture set is
  ready for the design council review.

- 2026-12-08: Implemented G10-1 through G10-9 and updated the browser assertions for the visible Composer frame and the eight-entry conversion history. Five standalone Playwright scenarios passed on the production frontend image with the published backend. The round-11 design council review is pending.

- 2026-12-08: Implemented H11-1 through H11-8. Five Playwright scenarios passed on the production frontend image with the published standalone backend. The round-12 review bundle contains 44 captures. The independent design review is pending.

- 2026-12-08 — Implemented I12-1 through I12-7. The production frontend and published standalone backend passed the Composer, revision pairing, and document output browser scenarios. The round-13 review bundle contains 46 captures. Independent design review and distributed CI are pending.

- 2026-12-08 — Implemented J13-1 through J13-7. Playwright verified the first-preview toolbar at
  640 px and fitted DOCX pages at 390 and 1440 px on the production frontend with the standalone
  backend. The revised design still needs its independent council score.
- 2026-12-08: Merged in PR #438 (`759b20aa`) after required checks; Done in Linear. T209 applied the
  round-14 council's optional Composer preview items.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-978.
