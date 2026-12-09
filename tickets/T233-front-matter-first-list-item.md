---
ticket: T233
linear_id: G1L-1009
linear_url: https://linear.app/g1lom/issue/G1L-1009/t233-stop-the-front-matter-rule-from-firing-inside-a-first-list-item
status: Done
priority: Low
project: Markdown to DOCX and PDF Converter
---

# T233 - Stop the front matter rule from firing inside a first list item

## Objective

The service's front matter rule fires inside a first list item. The valid document `"- a--b item\nnext line\n"` is refused with a YAML error, although Pandoc reads it as a list. This is a false rejection, with no security impact, and it already exists on `main`.

## Acceptance criteria

* Front matter is only recognized at the start of the document, as Pandoc reads it; the shape above and similar list-item shapes convert.
* Real front matter keeps its existing YAML delimiter and alias checks.
* Unit tests and a Pandoc integration test cover the false-rejection shapes; the browser packager stays in parity.

## Dependencies

* None.

## Source

T231 review round 1 (PR #472), finding R3.

## Progress

* 2026-12-09: markdown-it also runs block rules on line 0 inside a first list item or block
  quote. The front matter rule then counted the container's content start plus the next dashes
  as a delimiter, so `- a--b item` opened front matter. Both the service rule
  (`pandoc_front_matter_plugin`) and the browser packager's port now require the opening
  delimiter at the first character of the document. Pandoc 3.10.2 reads every such shape (bullet,
  tab, ordered, quote, and nested containers, and `- ---` thematic breaks) as the container with
  no metadata. Document-start front matter keeps its delimiter, alias, and YAML checks. The parity
  fixture gains five image cases, and the change leaves every existing fixture answer unchanged.
- 2026-12-09: Merged in PR #474 (`b84e46d8`) and verified on `main`. Done in Linear.
