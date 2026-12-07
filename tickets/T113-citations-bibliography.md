---
ticket: T113
linear_id: G1L-637
linear_url: https://linear.app/g1lom/issue/G1L-637/t113-add-citations-and-bibliography
status: Done
priority: Medium
project: Markdown to DOCX and PDF Converter
---

# T113 - Add citations and bibliography

## Objective

Support citations rendered by Pandoc citeproc from a BibTeX or CSL-JSON bibliography with administrator-managed CSL styles.

Created from the repository analysis accepted by the owner on 2026-10-09 (section: competitor features).

## Acceptance criteria

- Archive inputs may include a bibliography file. Front matter selects the file and may select an immutable CSL style from the administrator-managed catalogue. When omitted, the bundled Harvard style applies with a warning.
- Bibliography parsing is bounded and validated; no remote CSL or bibliography loading.
- Missing citation keys produce warnings, not failures (D6).
- Bibliography links outside the forward link policy are omitted with a warning. The remaining references still render.
- Golden DOCX/PDF tests and final-image E2E in both profiles.

## Dependencies

- T96 - Approve the 2026-10 scope changes in the product specification

## Blocking points

- Decision D6 recorded in specification section 3.7; bundled CSL styles must carry their CC BY-SA attribution.
- Sequencing: start only after the in-progress Composer iterations T89, T90 and T91 are Done (work-in-progress limit accepted on 2026-10-09). This is an ordering rule, not a Linear blocking relation.

## Progress

- 2026-10-09: Created in Linear and mirrored here from the owner-accepted repository analysis.
  Not started.

- 2026-12-06: Started implementation after confirming T89, T90, and T91 are Done.
  The baseline includes T171 archive handling.

- 2026-12-07: Implemented archive bibliography selection, isolated citeproc rendering,
  and a backward-compatible CSL catalogue. Accepted jobs retain their selected style
  version until expiry. Verified pinned DOCX/PDF goldens, the archive and authorization
  regressions, and the affected CLI and web paths. The final-image matrix passed in
  both profiles on the initial pull request head.

- 2026-12-07: Reviewed bibliography handling against the flexible forward-conversion
  policy. Preserve common BibTeX entry types, omit unsafe bibliography links and
  oversized abstracts, and apply the bundled default style when needed. Use a
  configurable, bounded citeproc AST limit. Updated the schema round-trip tests and
  HTTP contract fixtures for the additive catalogue routes.

- 2026-12-07: Applied the link policy to citation and bibliography output generated
  by citeproc, including links derived from reference notes. Normalized bare web
  destinations to HTTPS when citeproc treats them as links. Reduced the worker AST
  budget to account for the decoded Python tree.
- 2026-12-07: Merged in PR #401 (`61dc79d`) and marked Done in Linear (G1L-637).

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-637.
