---
ticket: T216
linear_id: G1L-989
linear_url: https://linear.app/g1lom/issue/G1L-989/t216-record-client-and-service-html-whitespace-divergences-in-the
status: Backlog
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

## Synchronization

Keep status, scope, acceptance criteria, dependencies, and progress aligned with G1L-989.
