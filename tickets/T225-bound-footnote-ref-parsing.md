---
ticket: T225
linear_id: G1L-998
linear_url: https://linear.app/g1lom/issue/G1L-998/t225-bound-markdown-it-footnote-reference-parsing-time-in-validation
status: In Progress
priority: High
project: Markdown to DOCX and PDF Converter
---

# T225 - Bound markdown-it footnote reference parsing time in validation

## Objective

`validate_markdown` takes quadratic time on a run of `[^[^[^…` once the document contains a
footnote definition. The cause is the `footnote_ref` inline rule of mdit-py-plugins
(`mdit_py_plugins/footnote/index.py:244`): it does not stop at `[`, so every `[^` rescans to the
end of the run. It is reached through `validation.py:425` and `html_policy.py:697`.

Measured on `origin/main` during the T223 security review, round 4: 5 KB takes 1.6 s, 10 KB takes
6.1 s, 20 KB takes 23 s. About 200 KB would take roughly 40 minutes of CPU. A small upload can
therefore hold a worker or the forward request path for a long time. The T223 footnote scanner
handles the same 20 KB input in 0.002 s.

## Acceptance criteria

- Validation of a `[^[^[^…` run stays linear (or is refused within a bounded time) at every
  admitted source size, with or without a footnote definition.
- The fix keeps the footnote references that Pandoc reads as live, so the T210/T223 footnote
  neutralization and expansion budget stay correct.
- A real-clock regression test with generated fixtures covers the run shape, and the linear-time
  tests cover the rule.
- If the fix patches or replaces the upstream rule, the upstream issue is reported.

## Dependencies

- T223 - Align footnote region and front matter scanning with Pandoc (PR #456)

## Source

T223 security review round 4, finding 1 (pre-existing since #448/T210, outside the PR's code).

## Progress

- 2026-12-08: Created in Linear (G1L-998) from the T223 security review, round 4. Not started.
- 2026-12-08: Started implementation from `main` after T223 merged.
- 2026-12-08: Replaced the plugin's `footnote_ref` rule in every service parser
  (`image_references.MARKDOWN` and `METADATA_MARKDOWN`, `html_policy._SOURCE` and `_SCALAR`,
  `mermaid._MARKDOWN`) with `markdown_footnote_ref.footnote_ref_linear`. The new rule also stops
  at an unescaped `[`, so the scans of a line are disjoint; it keeps the plugin's behavior
  otherwise, including its reading of `[^x\]` as the label `x\`. Pandoc 3.10.2 never reads an
  unescaped `[` inside a label, and the rule agrees with it on every bracket-label shape tested,
  so no live reference changes. The T210/T223 neutralization and expansion budget use their own
  scanner and are unaffected. Measured with `validate_markdown`: the 20 KB run now takes about
  0.5 s, and 200 KB about 5.4 s, against 3.7 s for a 200 KB run of `[` alone, which is the
  general markdown-it bracket cost and outside this ticket. Tests: parity with mdit-py-plugins on
  the repository's footnote documents and the T210/T223 footnote corpus, a seeded 4,000-document
  differential fuzz against the plugin's rule restricted to bracket-free labels, a check that
  every module parser uses the new rule, in-process linear-time tests on seven run shapes with and
  without a definition, a real-clock child-process regression through `validate_markdown`,
  `sanitize_html`, and the image, metadata, and Mermaid parsers, Pandoc integration tests, and a
  final-image E2E conversion of a 20 KB run (first written with 100 KB; see below).
  Restoring the plugin's rule fails the linear-time tests and stops the real-clock test at its
  deadline. The web client's packaging step uses markdown-it-footnote 4.0.0, whose reference rule
  has the same shape; it runs only in the user's own browser tab and is left for a separate
  ticket.
- 2026-12-08: Security review round 1 of PR #468 (score 8/10, request changes for tests only)
  found that the change also closes a link and image policy bypass present on `main`. The
  mdit-py-plugins rule read an unescaped `[` inside a label. With a definition such as
  `[^a[x]: n`, the reference `[^a[x](javascript:alert(1))` swallowed the link opener, so
  validation accepted `javascript:` and `file:` links, file links escaping the archive, and
  absolute, escaping, or remote images. Pandoc reads no such definition and renders the link or
  image. With the new rule, validation refuses those links and images or rewrites them as it
  rewrites the direct forms. Added security tests for six shapes, which fail with the
  plugin's rule restored. Also added an `image_destinations` check and real-Pandoc tests that
  show Pandoc renders each link or image. Recorded under Security in the changelog. The review's
  other notes stay open: filing the upstream issue (acceptance criterion 4, for the owner), a
  separate ticket for the web client's markdown-it-footnote rule, and an optional
  per-request validation CPU budget.
- 2026-12-09: After the branch was updated from `main`, `e2e-standalone-1` failed twice with
  "expiration: job expired after its grace bound". The CI logs showed the cause: the new
  final-image E2E, a 100 KB run, held the standalone stack's single embedded worker for 57 s
  and 74 s. That worker runs retention cleanup only between jobs, so the retained job of the
  service workflow expired more than its 30-second grace bound late. Every other job of the
  run took at most 15 s. The E2E now converts a 20 KB run, the size of the review reproducer
  that took 23 s with the plugin's rule. The in-process linear-time tests (up to 16 KB) and the
  slow real-clock tests (up to 32 KB) still cover linearity. The expiration grace bound is
  unchanged. The E2E then bounds the job at 20 s with a 30-second wait: the linear job takes
  about 2.5 s locally (0.46 s validation, 1.85 s Pandoc), while the plugin's rule needs 23 s
  of validation alone, so the E2E still fails on a reintroduced quadratic rule.
- Upstream issue draft for executablebooks/mdit-py-plugins (not filed; for the owner to file):

  > **Title:** `footnote_ref` takes quadratic time on a run of `[^` once a footnote is defined
  >
  > `mdit_py_plugins.footnote.index.footnote_ref` (0.7.0) scans from `[^` to the next space,
  > line feed, or `]`. A `[` does not stop the scan, so on a space-free run such as
  > `[^[^[^…` every `[^` rescans the rest of the run. The rule returns early only when
  > `env["footnotes"]["refs"]` is empty, so a single definition anywhere in the document enables
  > the quadratic path.
  >
  > Reproducer: `MarkdownIt("commonmark").use(footnote_plugin).parse("[^1]: x\n\n" + "[^" * n)`.
  > Parsing takes 0.45 s at 4 KB and 6.4 s at 16 KB (about 15 times longer for 4 times the
  > input); `[^a[^a…`, `^[^[…`, `[^\[^\[…`, and `[^\\[^\\…` behave the same way.
  >
  > Suggested fix: also stop the label scan at a `[` that a backslash does not escape. Pandoc,
  > whose footnote syntax the plugin follows, never reads such a `[` inside a footnote label,
  > so `[^a[b]` stops being a reference to a definition `[^a[b]:` that Pandoc does not read as
  > a definition either. A label can then never contain the start of a later reference, the
  > scans are disjoint, and the rule is linear. markdown-it-footnote (JavaScript) has the same
  > rule shape.
- 2026-12-09: Merged in PR #468 (`27431337`); the validation fix is on `main`. The ticket stays
  In Progress in Linear (G1L-998): acceptance criterion 4, filing the upstream mdit-py-plugins
  issue, awaits the owner decision.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-998.
