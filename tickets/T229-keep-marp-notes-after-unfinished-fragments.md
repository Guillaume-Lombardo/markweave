---
ticket: T229
linear_id: G1L-1002
linear_url: https://linear.app/g1lom/issue/G1L-1002/t229-keep-marp-speaker-notes-after-unfinished-pre-and-declaration
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T229 - Keep Marp speaker notes after unfinished pre and declaration fragments

## Objective

In presentation preparation, an unfinished `<pre`, a `<pre>` without a closing tag, or
`<!ELEMENT` hides a following Marp speaker note. The note is dropped without a specific warning
(`preparation.py:360-377`, `html_policy.py:1081`). The same happens on `main` before T220.

## Acceptance criteria

- The Marp speaker-note view applies the same D3 escapes as the document body, so these fragments
  no longer hide a following note.
- If a note must still be dropped, a specific warning names it.
- Unit and PPTX integration tests cover `<pre`, `<pre>` and `<!ELEMENT` followed by a speaker
  note.

## Dependencies

- T220 - Escape unfinished active HTML in sanitize mode (PR #459, Done)

## Source

T220 security review round 1, finding M1.

## Progress

- 2026-12-08: Created in Linear (G1L-1002) from the T220 security review. Not started.
- 2026-12-08: Started implementation. The Marp comment view now escapes the opening angle of
  every fragment that D3 renders literally in every context: unfinished tags, unfinished active
  constructs, declarations such as `<!ELEMENT`, and tags that D3 never translates such as `pre`.
  A complete comment that shares an HTML block with other content, and therefore cannot become a
  speaker note, produces a located `marp_note_dropped` warning. Added unit, linear-time, and
  Pandoc PPTX integration tests.
- 2026-12-08: Merged in PR #467 (`1e46bc1e`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-1002.
