---
ticket: T198
linear_id: G1L-970
linear_url: https://linear.app/g1lom/issue/G1L-970/t198-bound-quadratic-markdown-it-py-blockquote-parsing-in-the-service
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T198 - Bound quadratic markdown-it-py blockquote parsing in the service

## Objective

markdown-it-py parses some blockquote shapes in quadratic time. Measured during the T176 security
review (PR #417): an input of about 44 KB took about 24 s to parse, about 78 s through the inline
HTML sanitizer at 120 KB, and a math-delimited variant about 66 s at 48 KB. The reproduction inputs
are kept in the Linear issue, not in this mirror. The issue is pre-existing. Verify whether the
request size and worker time limits bound it, and mitigate it where they do not.

## Acceptance criteria

- Every service path that parses user Markdown with markdown-it-py is listed (request-time
  validation, worker conversion, presentation planning, sanitizer), with the limit that bounds each
  one.
- Parse time on those paths is bounded: either the affected rule or input shape is handled in linear
  time, or the path enforces an explicit, configurable time or size bound that fails with a safe,
  content-free error under D17/D20.
- No request handler or API process blocks for longer than the configured bound on these payloads.
- Security tests with time bounds cover the measured payload shapes; integration tests with the real
  engines cover the successful path and the bounded failure; a final-image E2E test submits one
  payload and observes a bounded outcome.
- Canonical checks pass.

## Dependencies

- T176 - Fix the remaining inline HTML sanitizer false rejections
- T174 - Replace markdown-it open-tag regex to remove exponential backtracking

## Blocking points

- None.

## Implementation notes

Source: security reviews of PR #417 (two follow-up entries merged here). If the root cause is
upstream, coordinate any upstream report with T182's private advisory channel; do not post publicly.

## Progress

- 2026-12-07: Created in Linear (G1L-970) from the 2026-12-07 owner-decision and follow-up
  tracking sync. Not started.
- 2026-12-08: Added a per-parse blockquote visit limit and a scan budget weighted by line length.
  The visit limit defaults to 256 and can be lowered through `MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS`
  on forward API and worker paths. The shared parser uses the same default ceilings elsewhere.
  Each scan charges a physical line once. Blockquote lookahead work grows at most linearly with
  source size. D17 upload and archive
  ceilings still bound source size. Engine subprocess deadlines do not interrupt Python parsing,
  and a worker duration check alone cannot stop a parser that has not returned.
  - Request-time ZIP citation selection uses the guarded resource parser. Presentation preview
    also guards archive image discovery, Marp preparation, validation, and outline planning.
  - Worker archive discovery and document validation guard the resource parsers for document and
    YAML scalar content. Bibliography and citation scans, Mermaid discovery, and the PPTX pipeline
    use the same limit. These include the reduced-HTML parser shared with citation and link rewrites.
  - The HTML sanitizer uses the limit for body and scalar parses, including quoted math. PowerPoint
    outline rendering also makes an inline-only pass, which does not tokenize blockquotes.
  - Added bounded regression tests under reduced limits with ordinary quotations, plus large
    accepted documents, real Pandoc conversion, and final-image API and job tests.

- 2026-12-08: Followed up on independent review with a cooperative three-second wall-clock budget
  shared across blockquote scans in a forward request or worker job. Operators can lower it with
  `MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS`. The time limit uses the same content-free
  diagnostic as the work limit. Scan accounting now charges a fixed minimum per line, and the
  default budget includes a work allowance for small documents with repeated visits.
  Added controlled-clock regression tests for default limits, including both upload sizes,
  validation, HTML sanitization, and real Pandoc conversion. The standalone image exercises the
  default limits; the distributed image exercises rejection and recovery with a reduced visit
  limit. Blockquote diagnostics map positions back to the uploaded source after presentation
  and HTML normalization.

- 2026-12-08: Switched the deadline to per-thread CPU time and paused it during ordinary
  quoted-body tokenization. Nested scans use the same operation budget. A scan that consumes
  the range it examined returns its CPU time to the budget, while the independent line-visit
  and weighted work limits still count every scan. The default stays at three CPU seconds.
  Operators can raise it, and local conversion shares the configured budget from reference
  discovery in batch and watch mode through conversion. Added regression coverage for
  concurrent previews, a quote-rich 1 MB preview and DOCX/PPTX jobs, batch budget sharing,
  and a confirmed 4 MB email archive converted locally with Pandoc.
- 2026-12-08: Merged in PR #437 (`572afc49`) after required checks; Done in Linear. T207 followed up
  on the work bound; the remaining per-operation budget for `markweave validate` and remote
  packaging is tracked in T224.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-970.
