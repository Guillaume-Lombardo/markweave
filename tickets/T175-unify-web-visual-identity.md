---
ticket: T175
linear_id: G1L-940
linear_url: https://linear.app/g1lom/issue/G1L-940
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T175 - Unify the web visual identity and simplify core flows

## Objective

Give Markweave a coherent visual identity and shorten its core conversion and administration flows.
Every design council seat must score the resulting interface above 9.5.

## Scope and acceptance criteria

### Spec constraints (must keep)

- Version shown as a small subscript beside "Markweave" in the primary navigation (3.3).
- Explicit "Convert | Composer" selector near the logo (3.6).
- Workflow labels `2docx`, `2pptx`, `2md`; `2md` keeps a visible stamp-style `Experimental`
  treatment, available to assistive tech (3.3). Restyle it quietly (ink-muted border, 10px
  uppercase, slight rotation is allowed but it must not be the loudest element).
- Admin hub contains LLM settings, Templates, Users (3.3). Existing URLs stay valid.
- Self-hosted fonts only; no remote font/CDN (CSP, 3.3.1).
- Composer (/composer*) and /revert are feature-frozen (D15/D16): they only inherit shared
  tokens, primitives, and shell. No capability changes anywhere: presentation, layout, copy,
  interaction only.

### Decision 1 — palette ("paper, ink, thread"; 3 colors + neutrals)

Accent = the logo's blue (2 of 3 seats; removes the blue-logo / green-UI clash). Green and red
are semantic only (status), never decoration.

| Token | Light | Dark |
|---|---|---|
| --canvas | #F6F5F1 | #111416 |
| --surface | #FFFFFF | #181C1F |
| --subtle | #EFEDE7 | #20252A |
| --line | #E2E0D8 | #2A3036 |
| --line-strong | #C9C6BB | #3A424A |
| --ink | #1B2125 | #E8E6E1 |
| --muted | #59636A | #9AA3AA |
| --accent | #1D548C | #6EA6DD (text on it #0E1620) |
| --accent-hover | #174476 | #8DBAE6 |
| --accent-wash | #EAF1F8 | #172636 |
| --success | #20634E on #EAF3EE | #6CC39E on #13261E |
| --warning | #8A5A00 on #FBF3E2 | #E0B050 on #2A2210 |
| --danger | #A12B36 on #FAEEEE | #F0868C on #2C1719 |

- Dark palette under `@media (prefers-color-scheme: dark)`. No theme toggle UI (keep scope).
- Recolor `web/public/markweave-icon.svg` to flat fills: document in --ink, the M weave in
  --accent (no gradient). Keep the shape.
- `accent-color: var(--accent)` on checkbox/radio/progress. Focus: 2px --accent outline, 2px
  offset (replaces --color-focus). Remove stray slate/white utility colors: tokens only.
- Verify WCAG AA for every text/background pair in both themes (add a unit test over the token
  table if practical).

### Decision 2 — typography

- IBM Plex Sans (400/500/600) for UI, IBM Plex Mono (400) for filenames, sizes, scopes, format
  tags, token values, version. Source Serif 4 (600) only for page H1. Self-host via
  `next/font/local` (woff2 in repo, OFL license files included). tabular-nums for numbers.
- Scale: H1 serif 28/34 (mobile 24/30) · H2 18/24 600 · body 15/22 · controls/labels 14/20 500 ·
  meta/captions 13/18 muted · mobile inputs 16px.

### Decision 3 — layout tokens

Spacing 4·8·12·16·24·32·48. Container 64rem; standalone forms 40rem. Gutter 16px mobile, 32px
desktop. Radius 6 controls, 10 cards/lists/dropzone, 12 dialogs, 999 pills. Flat surfaces with
1px --line; shadow-1 `0 1px 2px rgb(27 33 37/.06)`, shadow-2 `0 12px 32px rgb(27 33 37/.14)`
(dialogs, menus). Motion 120ms colors, 180ms dialogs/menus (opacity + 4px translate), 300ms
progress width; all disabled under prefers-reduced-motion.

### Decision 4 — component layer (web/components/primitives.tsx)

Button (primary | secondary | ghost | danger | danger-outline; sizes md h-10, sm h-8), Input,
Select, Textarea (h-10, 1px --line-strong, focus border --accent + 3px --accent-wash ring),
FilePick (hidden native input + secondary button, chosen name in mono), Segmented control,
Badge/StatusPill, Card, ListRow (64px, name + one-line muted meta, mono format tag, status pill,
one visible main action + `⋯` menu for the rest), Alert (tinted backgrounds per semantic),
Progress (4px, accent fill; indeterminate stripe when queued), Dialog (440–480px, title 18/600,
right-aligned footer: secondary Cancel first with initial focus on destructive dialogs, then the
verb-named action: "Archive template", "Delete permanently", "Reset password"; danger variant
for destructive). Replace `window.confirm()` for token revocation with Dialog. No lone centered
button anywhere. Every existing `<button>` uses a variant.

### Decision 5 — shell (AppShell)

- One 56px header row, --surface, 1px bottom --line. Left: icon 24px + "Markweave" 15/600 +
  version subscript in mono 11px muted (one line, no split wordmark). Then the segmented
  `Convert | Composer` selector.
- Convert context: `2docx · 2pptx · 2md[Experimental]` tabs, then a hairline divider, then
  `Templates` (capitalized). Composer context: its own links (My connections lives here only).
- Right: account menu button (username + chevron) → API tokens / Account, Administration (admins
  only), Sign out. Drop "(Administrator)".
- Exactly one `aria-current="page"` per nav level, styled: --ink text + 2px --accent bottom
  border (tabs) / --surface pill (segmented). Fix /presentations, /templates, /admin, /users,
  /tokens active state.
- Mobile (<1024px): single 56px row: icon, Convert|Composer selector, 44px menu button opening a
  sheet with the same groups. Narrow/zoom fallback may wrap to two rows max.

### Decision 6 — Convert (2docx) and Slides (2pptx)

- Desktop ≥1024: `grid-cols-[minmax(0,1fr)_320px] gap-8`. Left column order: Source → Output →
  Template → Advanced (closed `<details>`) → action row. Primary "Convert" (2pptx: "Create
  slides") visible on the first 1440×900 screen and on the first 390×844 screen after a file is
  chosen (mobile: sticky bottom action bar).
- Source: one dropzone (min-h 140px, 1.5px dashed --line-strong, radius 10): "Drop a .md, .zip
  or folder" + caption "Up to 1 MB" (formatBytes of the configured limit) + "Choose files ·
  Choose folder" secondary buttons. Drag-over: --accent border + --accent-wash. Selected: file
  row (mono name, readable size, "Change"). Folder rules only as a validation error.
- Output: segmented `DOCX | PDF | DOCX + PDF`.
- Template: single combobox-style control showing "Pandoc default" or the chosen name; search
  results in a bounded list (max-h 11rem) inside it. Remove the duplicate "Document styling"
  label and the "Use Pandoc default" button when the default is already active.
- Advanced: document structure selects + "Fail on HTML warnings" (2docx); slide settings
  (2pptx). Show a count when modified ("2 changed").
- Right rail: Job card (mono filename, StatusPill, progress only while queued/running, Cancel
  while cancellable; success → full-width primary "Download .docx/.pdf/.zip/.pptx" with
  "Open in Composer" ghost below; failure → danger Alert with the safe reason, no progress bar;
  D17 and other warnings → warning Alert keeping image name and dimensions). Idle: "No active
  job" muted. Below: "Recent" list, max 8 rows, 40px: mono filename, status dot + word, relative
  time, download icon on succeeded rows, selected row --accent-wash; rows reflect live state.
  Mobile: job card directly after the action, before history; scroll into view on acceptance
  without stealing focus on polls.
- 2pptx: keep the slide outline (restyled bordered list). One caption: "Check slide overflow
  before presenting." Move "Download default PowerPoint template" to Templates page. ZIP
  explanation only when that output is selected, one line.
- Fix: failed/cancelled/expired jobs never show a progress bar; history status must not stay
  "queued" for a failed job.

### Decision 7 — copy (delete or replace)

- Delete the 4-line intro above the dropzone and the "New conversion" H2.
- Raw bytes/seconds → formatBytes/formatDuration ("10 KB", "8 h"); dates "6 Mar 2027".
- Users: delete "Manage local accounts. FastAPI authorizes and audits every change."; row
  buttons "Deactivate", "Reset password", "Require renewal" visible, username kept in aria-label.
- Admin hub: delete "Choose the system setting you want to manage."; replace accordions with
  link rows (ListRow + chevron): Users and sessions, Templates, Typed filling templates, LLM
  settings, each with a one-line muted meta. Session policy keeps a single heading; "Current
  revision" as a muted footnote; helper lines "5–300 min (default 30)".
- Template delete dialog body: name the template + "This can't be undone."
- Templates rows: mono format tag + status pill only when not active + owner muted.
- 404: "Page not found" + "Back to Convert"; delete the redundant sentence.
- Password renewal: "Set a new password to continue."

### Decision 8 — management pages

- Templates and Users: list first. Page header: H1 left, primary "New template"/"New user"
  right, opening the existing create form in a Dialog (or 560px side sheet). One-row filter
  toolbar (search flex-1, format, status, "Mine" chip), wraps on mobile. ListRow per item; one
  visible "Download", rest under `⋯`/"Manage". Manage template opens in a Dialog/side sheet
  grouped Details → Replace file → Versions → Archive (danger-outline at the bottom).
- Account (/tokens): H1 "Account". "Sign-in" section row "Single sign-on · Not linked" + secondary
  "Link". "API tokens" section: existing tokens first, "New token" opens creation (scopes stay
  visible as presets + mono chips, not duplicated). One-time disclosure: mono read-only well,
  primary "Copy token", secondary "Dismiss", equal heights. The admin-wide "Disable API tokens"
  switch moves to Administration → Users and sessions (same API, admins only).

### Decision 9 — system pages

One StatePage layout: centered 400px column, mt-24, icon 40px, serif title 24, one muted line,
one primary action (404 "Back to Convert", error "Try again", denied heading "Access denied" +
"Back to Convert"). Global error keeps a minimal inline style that works when the root layout
fails. Login and password renewal: icon + wordmark above a 400px card (1px --line, radius 12, no
shadow-lg), full-width 40–44px primary "Sign in", "or" hairline divider, full-width secondary
"Continue with SSO". Mobile 16px gutters.

### Verification required in the PR

- Vitest/unit coverage for new primitives, formatters, nav active state, job-card states
  (queued/running/succeeded/failed/cancelled/expired; no progress bar on terminal failure).
- Existing web tests and E2E selectors updated, not deleted; keep accessible names stable where
  E2E uses them, or update E2E in the same PR.
- Re-capture the full screenshot matrix (same 47 states, desktop 1440×900 + mobile 390×844,
  light + dark) into the round 2 review directory with an INDEX.md, plus a
  settled invalid-credentials login state (round 1 caught "Signing in…").

## Dependencies

- No blocking ticket dependencies.

## Progress

- 2026-12-06: Recorded the binding round 1 council decisions (Opus 3.5, Sol 6.8, Neon 3.2).
  Implementation started from main.
- 2026-12-06: Validated the visual changes with 1,002 web tests, including 91.96% branch and
  97.97% line coverage. The standalone production-image browser checks covered authentication,
  forward conversions with local images, editable PowerPoint, and the workspace shell. A separate
  smoke check covered account creation, token policy, and token revocation with focus restoration.
  Round 2 contains 192 captures across four viewport and color-scheme combinations. The independent
  implementation review is complete. Round 2 design scores and distributed CI remain pending.
  The local Python test run was interrupted after 923 tests passed.
- 2026-12-06: Fixed an inline style emitted by the shared SVG mark in production HTML.
  The production build and nonce-policy tests pass with the original CSP and logo dimensions.
- 2026-12-07: Merged in PR #400 (`e1cd555`) and marked Done in Linear (G1L-940).

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-940.

## Design council round 2 follow-up

| Round | Opus | Sol | Neon |
| --- | ---: | ---: | ---: |
| 1 | 3.5 | 6.8 | 3.2 |
| 2 | 7.0 | 8.3 | 7.7 |
| 3 | 8.0 | 8.8 | 8.6 |
| 4 | 8.7 | 9.1 | 9.2 |
| 5 | 9.1 | 9.3 | 9.6 |
| 6 | 9.3 | 9.4 | 9.8 |
| 7 | 9.5 | 9.5 | 9.9 |
| 8 | 9.6 | 9.6 | 9.9 |

- Stack management rows on mobile with wrapping text and a stable trailing action grid. Keep
  Download, Reset password, and Revoke visible. Put other actions in a keyboard-accessible menu.
  Reserve the menu slot on rows without one and align the version history actions.
- Center native dialogs on desktop and use full-height mobile sheets. Template management uses a
  560 px desktop side sheet with a separate confirmation dialog. Give dialogs a Close button,
  a consistent body grid, and sticky action footers.
- Meet non-text contrast on form and drop-zone borders in both palettes. Use an accent border,
  a three-pixel ring, and a forced-colors outline for focused text controls. Unify file pickers,
  underline active segments, focus search when the template picker opens, and put the Mine
  filter on the same row as the format and status filters at 390 px.
- Link directly to the session and API token policies from Users. Use compact numeric fields and
  aligned policy values. Keep Convert selected only on conversion routes and highlight the
  account trigger on administrative and account pages.
- Keep the primary conversion action visible with a fixed mobile bar and a sticky desktop row.
  Show one submitting state with the source filename. Keep previous jobs in Recent and locate
  action errors beside their controls. Move the slide outline to the status rail, format and
  deduplicate warnings, and align history rows with a reserved download column.
- Apply shared styling to Composer, LLM settings, and 2md within D15 and D16. Keep the existing
  routes and strict production CSP, including nonce-bearing scripts and the ban on style
  attributes.
- Verify the original capture matrix at 1440 × 900 and 390 × 844 in both palettes. Include
  the settled conversion failure, selected history job, loaded LLM settings, both navigation
  menus, and the Convert and Slides action bars. Check for horizontal overflow at 390 px.


## Design council round 3 follow-up

- Constrain conversion filenames and Recent rows, and keep the download action inside the card at 390 px.
- Give native dialogs a separate scrolling body and footer, compact mobile confirmations, and a template management sheet ordered by details, document structure, replacement, and versions.
- Consolidate the desktop conversion actions, update the mobile primary action when inputs change, and put the missing-source feedback beside the picker.
- Apply shared controls and panels to Composer, LLM settings, and 2md under D15/D16. Preserve the production CSP and existing behavior.
- Unify navigation and account menus, highlight only the exact current page for assistive technology, and align action-only lists and Users controls.
- Re-capture the full desktop/mobile, light/dark matrix with settled states, the long-filename job card, compact mobile confirmation, and template versions.
- Keep T113's CSL catalogue in the shared Templates UI with a citation-style filter, administrator
  upload and management controls, and visible immutable style and version selectors. Include the
  filtered CSL catalogue in the round 4 captures.

## Design council round 4 follow-up

- Complete the shared buttons, aligned form rows, and cards across Composer, Library, Typed
  templates, LLM settings, and 2md. Keep the existing behavior under D15 and D16.
- Verify placeholder contrast in both palettes, icon sizes, scrollable dialog headings, compact
  version rows, and the upload limit beside the file picker.
- Improve Recent, keep the full workspace selector visible down to 320 px, and scroll explicit
  mobile actions to their feedback without moving focus on polls.
- Align Users and Account sections, move the default .pptx download into the Templates header,
  and use a confirmation when disabling API tokens.
- Capture the complete round 5 matrix, including a 320 px mobile header and settled ReDoc.
- Integrate T118's PDF profile controls into the shared Advanced section and template form.
  Show the conversion override when the selected output includes PDF.

## Design council round 5 follow-up

- Enforce the 18/24 section heading scale and give form dialogs and side sheets 20 px of body
  top padding. Keep the two-field password reset compact on mobile.
- Place search above the Local accounts list card, keep mobile row actions together, and show
  renewal status beside the role.
- Show Preferred and System fallback in the template picker and its accessible name. Apply
  the conversion action state at every width, wrap long job filenames on mobile, and use
  44 px-high history controls. Align the slide outline with the card.
- Use short mobile navigation labels and preserve the complete workspace selector at 320,
  375, and 390 px. Lead with New template in the mobile Templates header.
- Match Authors, Library, typed templates, Composer notices, and LLM settings to the shared
  card, form, and list styles. Keep existing routes, capabilities, and the production CSP.
- Capture the full round 6 matrix with neutral pointer positions, short fixture names, a
  375 px header, and both template provenance states.

## Design council round 6 follow-up

- Keep the shared header to one row at 375 and 390 px with both menu states across application
  routes. Verify the constant menu width and compact layout from 360 px in Chromium.
- Keep immutable CSL selectors in the management sheet. Present Composer permissions, connection
  status, and upload limits without raw identifiers or internal policy revision counters.
- Match the Output legend to the section-heading scale. Explain the DOCX + PDF ZIP and distinguish
  an explicitly selected result from the current source, with Download as the primary action.
  Keep the Composer source action beside the file controls and use a card for empty history.
- Simplify LLM policy and credential guidance, finish the library and Composer cards, and reveal
  author and typed template creation forms through their New actions. Keep behavior within D15/D16.
- Give two-action dialogs equal mobile columns and prioritize copying a token during disclosure.
- Capture the complete round 7 matrix with open and closed headers at 320, 375, and 390 px, ZIP
  output, a past result beside a different source, LLM settings, permissions, and a library document.

## Design council round 7 follow-up

- Highlight Convert on Templates without changing the current-page announcement. Fit the full
  mobile trigger label at 375 and 390 px and close the shaded menu from outside the panel.
- Restore a selected Recent result only when it matches the saved active job. A newly accepted job
  clears the selection. Keep the current-source action and primary Download after reload in both
  forward workspaces. Place Open in Composer in the source controls and show Preview slide outline
  beside Advanced once Slides has a source.
- Match Library, Authors, Typed templates, and Connections headings to their tabs. Remove Composer
  breadcrumbs, shorten the introductions, close empty conversation spacing, and align document
  actions. Keep the existing Composer and 2md workflows within D15/D16.
- Use a full-width ghost action for password renewal sign-out, stack policy facts on narrow screens,
  refine format badges, and reject unused heading utilities in the structure test.
- Keep session-policy revision checks on the responses that load and save the administrative form.
- Recapture the complete round 8 matrix with token values masked, including Templates, the backdrop,
  the Connections trigger, a selected result after reload, the visible slide preview action, and
  the updated Composer headers.

## Final visual polish

- Keep both Composer actions in their respective cards when a selected conversion and a different
  source are visible. Restore the row-menu shadow and tighten the template action column.
- Hide pagination on single-page connections and permissions, trim the policy facts spacing,
  and place the Slides outline button below Advanced at widths under 375 px.
- Use a readable source-capture revision label, shorten the library empty state, trim the spacing
  below frozen-area headings, and darken the native modal backdrop in the dark theme.
- Fit the mobile Connections label in the packaged Chromium build and verify the imported ZIP
  through the saved draft after navigation.
- Capture only the affected round 8 states after this pass. All round 8 design scores exceed the
  acceptance threshold.
