---
ticket: T122
linear_id: G1L-653
linear_url: https://linear.app/g1lom/issue/G1L-653/t122-add-html-epub-and-odt-outputs
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T122 - Add self-contained HTML and ODT outputs

## Objective

Expose additional Pandoc output families for publishing and open formats.

Created from the repository analysis accepted by the owner on 2026-10-09 (section: competitor features).

## Acceptance criteria

- Self-contained HTML with no remote resources and a strict sanitizer policy, and ODT outputs, selectable in API, browser and CLI.
- Mermaid and images embedded; templates applied where meaningful.
- Golden and final-image E2E coverage; capability matrix updated.

## Dependencies

- T96 - Approve the 2026-10 scope changes in the product specification

## Blocking points

- Decision D11 recorded in specification section 3.7: HTML and ODT approved, EPUB deferred.
- Sequencing: start only after the in-progress Composer iterations T89, T90 and T91 are Done (work-in-progress limit accepted on 2026-10-09). This is an ordering rule, not a Linear blocking relation.
- 2026-12-07 owner decision (OpenAPI compatibility): option A. The narrowly scoped OpenAPI exception
  for the `html` and `odt` response enum values is approved for the exact `0.9.1` to `0.10.0` transition.
  [PR #411](https://github.com/Guillaume-Lombardo/markweave/pull/411) carries the implementation.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
  Not started.
- 2026-10-09: Re-scoped by T96 decision D11: EPUB removed, HTML and ODT kept.
- 2026-12-07: Backend, API, CLI (server and local), MCP, persistence, and documentation delivered
  on `feat/t122-html-odt-outputs`. HTML uses an internal CSP template, an attribute allowlist
  filter with an `html_attributes_removed` warning, and a fail-closed output validator; images and
  Mermaid diagrams are embedded as data images; Word template styles produce a
  `template_not_applied` warning. ODT is exported by LibreOffice from the template-styled DOCX,
  with populated indexes, and validated as an inert OpenDocument package. Golden helpers,
  real-engine integration tests, and final-image E2E scenarios for the API, remote CLI, local CLI,
  and MCP cover both outputs. The browser output selector follows the web redesign (#400).
- 2026-12-07: The security review follow-up validates HTML language and direction values, fixes
  the table-of-contents ID, and removes unsupported template metadata with a warning. ODT checks
  every XML member, including XML types declared in the manifest, and rejects macro and DDE
  elements. Regression coverage includes the pinned engines and embedded LibreOffice equations.
- 2026-12-07: On narrow screens the version sits below the wordmark so the longer `0.10.0` label
  fits beside the workspace switcher and menu within the header row.
- 2026-12-07: Merged in PR #411 (`f62d4acc`) after required checks and an approved security re-review; released in 0.10.0. Done in Linear. Remaining nits are tracked as follow-ups: the ODT validator should allow only empty directories under `Configurations2/` and inspect members without a manifest type, and the `lang` example should use `en-US`.

- 2026-12-08: [T206](T206-browser-html-odt-and-round9-ui-fixes.md) delivers the browser-selection
  criterion with HTML and ODT choices in 2docx and browser download coverage.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-653.
