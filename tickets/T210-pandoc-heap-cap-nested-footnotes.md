---
ticket: T210
linear_id: G1L-983
linear_url: https://linear.app/g1lom/issue/G1L-983/t210-bound-pandoc-memory-and-neutralize-nested-footnote-references
status: Done
priority: High
project: Markdown to DOCX and PDF Converter
---

# T210 - Bound Pandoc memory and neutralize nested footnote references

## Objective

A footnote that references itself makes Pandoc's memory grow without bound. The input `a[^1]`
followed by the definition `[^1]: b[^1]` passes validation. Pandoc then grows to between 1.2 and
2.4 GB and keeps running for more than 14 minutes. Under `+RTS -M200m` it stops with a heap
overflow instead. The main Pandoc call in `src/markweave/conversion/pandoc.py` has no memory cap,
so one small document can exhaust a worker's memory.

## Acceptance criteria

- Validation refuses cyclic footnote references, direct or indirect, with a clear, content-free
  error and guidance. Alternatively it neutralizes them with a warning, if Pandoc can still render
  the document safely.
- Every Pandoc call has a configurable heap cap (`+RTS -M…`) with a documented default. A
  legitimate large document still converts at default settings.
- A heap overflow maps to a stable, content-free job error code that a worker records as a normal
  failure. It is not retried as a lease recovery.
- Unit, Pandoc integration, and final-image E2E tests cover the refused or neutralized cycle and
  the heap-cap failure path.
- Canonical checks pass.

## Dependencies

None.

## Implementation notes

Source: the security review r1 of PR #445 (T205), finding 6. It is pre-existing and outside
T205's scope. A three-model council (2026-12-08) chose to neutralize every footnote reference
inside a footnote definition with a located `footnote_nested` warning, to bound the copies of
repeated note bodies with a content-free `footnote_expansion` refusal, to cap every Pandoc call
with `+RTS -M`, and to map GHC heap exhaustion to `pandoc_failure` with the `memory_limit` detail.

## Progress

- 2026-12-08: Created in Linear (G1L-983) from the T205 security review.
- 2026-12-08: Retitled from "refuse self-referencing footnotes" to "neutralize nested footnote
  references" after the council decision. Validation now rewrites nested references as literal
  text with a located warning and refuses excessive note copies before Pandoc runs. Every Pandoc
  call carries a heap cap derived from the worker memory budget or set by
  `MARKWEAVE_CONVERSION_PANDOC_HEAP_MAX_BYTES`; heap exhaustion is a terminal `memory_limit`
  failure.
- 2026-12-08: Addressed security review R1 of PR #448:
  - The default writer cap is half the worker budget, clamped between 256 and 640 MiB (384 MiB
    at 768 MiB). A configured cap keeps 256 MiB of the budget free.
  - The final-image E2E tests now run the shipped default.
  - The scanner no longer protects code spans or fences, so block boundaries cannot hide a
    nested reference. Every reference to a defined note counts toward the expansion budget.
  - YAML metadata strings whose footnotes nest are refused with `footnote_metadata`.
  - Only GHC status 251 maps to `memory_limit`, and every runtime option block ends with `--RTS`.
- 2026-12-08: Addressed security review R2 of PR #448:
  - Validation removes every leading byte-order mark, so the scanner, markdown-it and Pandoc see
    the same first definition and front matter.
  - Markdown validation refuses YAML anchors and aliases with `yaml_front_matter`.
  - A multi-line double-quoted metadata scalar with a nested reference now reports
    `footnote_metadata` instead of `yaml_front_matter`.
  - Finding 3 (a note region running into a following top-level block) is left to a follow-up.
- 2026-12-08: Addressed security review R3 of PR #448:
  - Front matter must close with `---` or `...` at column 0, where Pandoc closes it.
  - Presentations refuse YAML aliases like documents.
  - The scanner docstring records the deferred limitation.
  - The local CLI decodes Markdown once with `decode_markdown`.
- 2026-12-08: Merged in PR #448 (`10fcec9f`) after required checks; Done in Linear. Review finding
  F3 (round 2) and the round-4 front matter nit are tracked in T223.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-983.
