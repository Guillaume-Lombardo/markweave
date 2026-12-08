---
ticket: T209
linear_id: G1L-981
linear_url: https://linear.app/g1lom/issue/G1L-981/t209-composer-preview-toolbar-polish-ux-council-round-14-leftovers
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T209 - Composer preview toolbar polish (UX council round-14 leftovers)

## Objective

The round-14 design council passed PR #438 (Opus 9.6, Sol 9.56, Neon 9.95) and listed optional
presentation items for the Composer preview. This ticket applies them. Composer is feature-frozen
under D15, so every change is presentation-only and adds no capability.

## Scope

- Zoom controls: disable − and + until a preview is displayed and show "—" in the zoom slot
  meanwhile. Disable each button at its bound: the fitted minimum and 200%.
- Download control width: reserve a fixed width at `sm` and up and use `tabular-nums`, so the
  toolbar does not shift when the revision goes from 9 to 10.
- History label: `generate` reads "Document generated".
- Revision sentence: show it only when the displayed revision differs from the selected one, in
  line with the owner's minimal-text rule.
- Mobile zoom buttons: 40 px touch targets (`max-sm:min-h-10 max-sm:min-w-10`).
- Dark mode: a dark preview mat around the white page, using the existing dark tokens.
- Capture script: wait for `section.docx` to be drawn before the screenshot.

## Acceptance criteria

- Vitest and browser tests cover each behavior change.
- The geometry E2E test covers the 9 → 10 revision change.
- Captures are re-run, and no council seat score regresses.

## Dependencies

T206 (PR #438, round-14 context).

## Progress

- 2026-12-08: Implemented the seven presentation items. Vitest covers the zoom placeholder and
  bounds, the reserved download width, the History label, the mismatch-only revision sentence and
  the dark mat. The Composer pairing E2E test covers the first-load zoom state, the zoom bounds,
  the 40 px phone targets, the dark mat and an unchanged toolbar between DOCX revisions 9 and 10.
  The round-15 captures (24 shots: light and dark, desktop and mobile, preview empty, fitted, at
  both zoom bounds and during a revision change, plus the 640 px toolbar at revisions 9 and 10)
  were taken on the final images with a capture script that waits for `section.docx`.
- 2026-12-08: Round-15 council passed (Opus 9.65, Sol 9.62, Neon 9.98). Applied its polish: a
  40 px phone Download row, zoom buttons that keep focus at their bounds (`aria-disabled`), a
  muted zoom placeholder, a "Download N" label below 360 px with the full accessible name, and a
  reserved message line under a displayed preview. The pairing E2E test drives the zoom bounds
  with the keyboard and checks the 320 px toolbar row for revisions 9 and 10.
- 2026-12-08: Merged in PR #450 (`526a8df8`) after required checks; Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-981.
