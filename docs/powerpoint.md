# PowerPoint presentations

Open **2pptx**, upload Markdown, a ZIP containing Markdown and local images, or a Markdown file
together with its images or folder (packaged by the browser, see
[Markdown with local images](conversion-ui.md#markdown-with-local-images)), and
choose **PowerPoint (PPTX)** or **PowerPoint and original source (ZIP)**. No template is required:
Markweave uses the reference presentation bundled with its pinned Pandoc version.
Word preferences and the system Word fallback do not override this choice.

For ordinary Markdown, choose the heading level that starts slides (default: 2).
Horizontal rules (`---`, separated from surrounding text by blank lines) explicitly
separate slides. A fenced div with the `.page-break` class also starts a new slide.
After selecting a source, choose **Preview slide outline** beside **Advanced** to see proposed titles and
warnings before submission. The preview applies the same
upload, archive, and image limits as conversion, including confirmation for large uploads.
Text is not summarized or truncated. Check the result in PowerPoint for overflow.

Marp files are detected from `marp: true` front matter, or select Marp explicitly.
Slide separators, text, lists, tables, local images and presenter-note comments are
supported. CSS, themes, backgrounds and other Marp styling directives are not rendered;
preview warnings identify ignored styling. The PowerPoint reference controls appearance.
A presenter-note comment that shares an HTML block with other content, such as a comment
right after `<div>` or followed by text on the same line, cannot become a note; the
`marp_note_dropped` warning reports its line and column. This warning is informational,
even in strict mode.
PowerPoint conversion applies the same [HTML and image rules](pandoc-docx.md#html-in-markdown)
as DOCX conversion. Mermaid uses the local renderer.
Pandoc `notes`, `columns` and `column` fenced blocks are supported. Other fenced divs
are unwrapped with a warning and their contents are kept. Preview warnings also appear on
the completed conversion.

Inline `$...$` and display `$$...$$` math become native, editable PowerPoint equations (OMML).
Raw TeX outside dollar delimiters stays ordinary text. Malformed TeX, such as `$x^$`, does not fail
the conversion: the original source, including its dollar delimiters, stays on the slide as literal
text. Pandoc writes a slide body that contains math as Office 2010 drawing content without a
fallback, so an application that does not support that extension may omit the whole text box.
Use [cross-references](pandoc-docx.md#cross-references) for numbered figures, tables, and display
equations across slides.

```markdown
---
marp: true
---
# Opening

Editable presentation text.

<!-- Presenter notes for the opening slide. -->

---

# Next steps

- Review the proposal
- Agree on delivery
```

Download the starter reference from **2pptx**, edit its master/layout styles in
PowerPoint, then create a **PowerPoint (PPTX)** template under **templates**.
Keep Pandoc's named layouts and use approved fonts. Select the active template
in **2pptx**; each job records its immutable version. Word and PowerPoint templates
are distinct types, and a replacement must preserve the template's type.

The portable ZIP contains `presentation.pptx`, `generation.json`, a README and the
original upload under `source/`. An original ZIP remains intact with its assets.
This recovers the original source; changes subsequently made in PowerPoint are not
written back into that source. To extract an edited PPTX, use the opt-in
[slide-oriented Markdown or Marp workflow](user-guide.md#extract-an-edited-powerpoint-presentation)
in experimental **2md**. It requires the external broker and does not promise full visual fidelity.

The HTTP conversion endpoint accepts `output=pptx` or `pptx-bundle`,
`presentation_dialect=auto|markdown|marp` and `slide_level=1..6`.
Authenticated preview and starter-reference endpoints are
`POST /api/v1/presentation-plan` and `GET /api/v1/presentation-reference`.
The CLI supports `convert --output pptx --presentation-dialect marp` and template
creation with `templates create --kind pptx`. See command help for required arguments.

## Local conversion without a server

`markweave convert deck.md --local --to pptx` builds the same editable presentation on your own
host or in the final image, without the HTTP API, an account, or malware scanning (decision D22).
It runs the presentation pipeline described above, with the same validation, Marp subset, limits,
Mermaid rendering, HTML, and link and image rules. `--slide-level` and `--presentation-dialect`
apply, and `--template brand.pptx` selects a local PowerPoint reference that passes the same
layout and font checks as a **PowerPoint (PPTX)** template. A Word template is refused for PPTX
output. The [GitHub Action](github-action-pre-commit.md) accepts `pptx` in its `formats` input.
Local outputs, traceability, and engine pins are described in
[Convert locally without a server](conversion-cli.md#editable-presentations-pptx).


## API compatibility in 0.7.0

Conversion responses and history can return `pptx` and `pptx-bundle` in `output`. Clients that
exhaustively validate the former `docx|pdf|both` set must regenerate their bindings or accept these
two values before upgrading from a pre-0.7.0 release. Existing document requests remain supported.
The approval and narrowly scoped OpenAPI-gate exception are retained in the
[compatibility record](archive/evidence/release-migration-history.md#powerpoint-070-api-exception).
