---
ticket: T216
linear_id: G1L-989
linear_url: https://linear.app/g1lom/issue/G1L-989/t216-record-client-and-service-html-whitespace-divergences-in-the
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T216 - Record client and service HTML whitespace divergences in the parity fixture

## Objective

The security review of PR #436 (T197) found that the web client (JavaScript `\s`) and the service
(Python `\s`) disagree on some whitespace characters in HTML tag matching:

- `<img\u0085src=...>` and U+001C are matched as tags by the service but not by the client.
- U+FEFF is matched by the client but not by the service.

Both directions fail safely: the service remains the authority and rejects or escapes the HTML. The
divergence is undocumented and not pinned by tests.

## Acceptance criteria

- The service-generated parity fixture lists these characters as known divergences, with the
  expected behavior of each side.
- The web parity test asserts the recorded divergence, so any change on either side fails the test
  until the fixture is updated.
- If the review owner prefers to remove a divergence, the change keeps the T174/T197 linear-time
  guarantees and is covered by tests on both sides.

## Dependencies

- T197 - Remove markdown-it open-tag backtracking from the web client (Done)

## Source

Security review of PR #436, informational note.

## Progress

- 2026-12-08: Created in Linear (G1L-989) from the 2026-12-08 review and CI follow-up list.
  Not started.
- 2026-12-08: Started. Orchestrator decision: record the divergences and keep the matching
  behavior of both sides unchanged.
- 2026-12-08: Implemented on `chore/t216-html-whitespace-parity`. The complete set of code points
  where Python's `\s` (also `str.isspace`, used by the service's open-tag automaton) and
  JavaScript's `\s` differ is six: U+001C, U+001D, U+001E, U+001F, and U+0085 are tag whitespace
  only for the service, and U+FEFF only for the client. `tests/markdown_image_references.py` adds a
  `whitespace` section to `tests/fixtures/markdown-image-references.json`: the service's code
  points (computed), the client's (recorded ECMAScript set), and for each divergence the side that
  treats it as tag whitespace, the open-tag end on each side, and the image destinations of each
  side for an `<img>` tag separated by it. The generator fails when the computed divergences differ
  from the recorded ones. `web/tests/conversion-packaging.test.ts` checks the browser's own `\s`
  against the recorded client set, the divergence list, `openTagEnd`, and `imageReferences` for
  every case. Python tests check the service side and the generator guard. Matching behavior and
  the T174/T197 linear-time automata are unchanged.
- 2026-12-08: Review R1 follow-up. Both sides now derive their tag whitespace from their own
  open-tag matcher over every code point (`open_tag_end` and `openTagEnd`), and also require it to
  equal the engine's `\s`, so a matching change on a shared character fails too. The fixture writer
  escapes characters outside the BMP as surrogate pairs. Tests cover stale and unrecorded
  divergences.
- 2026-12-08: Merged in PR #469 (`6e0bf027`) and verified on `main`. Done in Linear.

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-989.
