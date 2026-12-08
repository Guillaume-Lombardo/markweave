# Pandoc DOCX conversion

The worker's synchronous Markdown-to-DOCX component accepts only Markdown that passes pre-engine
validation and invokes Pandoc with a fixed reader and fixed output arguments.

Mermaid diagrams render locally. The converter keeps the front matter `title`, strips diagram
configuration with a warning, and skips empty diagrams. An invalid diagram reports its number and
source location. Oversized diagram PNGs are resized proportionally by default within the image
decoding ceiling. The administrator can require rejection instead.

Validation diagnostics include a stable category and a source position when the parser can locate
the problem. Check the indicated line and column when correcting YAML front matter. Front matter
must not use YAML anchors or aliases (`&name`, `*name`), because Pandoc would parse every alias as
a separate copy; validation refuses them with the `yaml_front_matter` category, for documents and
presentations alike. Close front matter with `---` or `...` at the start of a line: Pandoc reads
YAML past an indented or longer delimiter, so validation refuses those too. Validation removes
every leading byte-order mark (U+FEFF), so line 1 starts at the first visible character. Conversion
warnings appear with the result in the browser, in the API `warnings` field, and in the CLI.
An initial `---` followed by a blank line is a horizontal rule. Start a YAML metadata block
with `---` followed immediately by its first YAML line.

## Accepted dialect and validation

The reader is fixed to:

```text
commonmark_x+pipe_tables+footnotes+attributes+yaml_metadata_block-raw_html
```

Before Pandoc starts, the service parses CommonMark together with front-matter and footnote
extensions. YAML is composed with a safe, non-object-constructing loader and its decoded scalar
nodes are traversed once, so quoted escapes and aliases cannot bypass the checks. Invalid YAML is
rejected. Ordinary links and autolinks may use absolute HTTP(S) destinations with a valid host, no
embedded credentials, and no control characters. Other URI schemes, malformed destinations,
protocol-relative forms, and encoded-scheme equivalents are rejected. The same conservative checks
apply inside YAML front matter and footnote continuations, where extension syntax could otherwise
hide content from a plain CommonMark parse. Literal HTML and URLs remain permitted inside actual
code spans and code blocks. Markweave replaces remote HTTP(S) images with their descriptions,
plus an HTTPS link when the destination passes validation. A valid surrounding link, such as a
badge linking to a build report, keeps its destination. Attach local images as described in the
[archive and image guide](archive-images.md). Other image schemes are rejected.

An ATX heading, fenced code block, list item, or block quote can end a footnote definition
without an intervening blank line. The validation scanner keeps a quote marker inside a
quoted footnote region because it can continue that note. Other block syntax, such as a
horizontal rule, may also leave the scanner's region open after Pandoc ends the footnote.
Insert a blank line before an unindented horizontal rule to keep following references live.

A line such as `    [^note]: text` or `2. [^note]: text` directly after a text line can
continue that paragraph instead of starting a footnote definition: four columns of indentation
cannot start a new block there, and only an ordered list that starts at 1 can interrupt a
paragraph. Validation therefore treats its label as a reference: literal text inside a footnote,
and a counted reference elsewhere. A `>` indented four or more columns is paragraph text too, so
its line is not blank. Where Pandoc would still read a definition, as after a footnote's first
line, the label becomes literal text with a `footnote_nested` warning. Leave a blank line before
such a footnote definition, or indent it by fewer than four columns.

Links can target an internal anchor, an absolute HTTP(S) URL, a single email address through
`mailto:`, or a telephone number through `tel:`. Relative file links and Windows shares are
rendered as plain text with a warning. Protocol-relative link targets are rejected. The generated
PDF is checked against the same external URI policy.

HTTP(S) hyperlinks become inert external relationships in the DOCX. The service never fetches
their destinations. Remote images and other remote resources are forbidden. Pandoc's sandboxed
reader produces a JSON AST. The service bounds its size and nesting as it is written and checks
JSON events for raw nodes and unapproved destinations.
The writer receives that checked AST and can access approved local images. Both subprocesses use
the document engine's Linux network isolation.

## HTML in Markdown

The default `MARKWEAVE_CONVERSION_HTML_POLICY=sanitize` accepts a limited HTML subset.

- Complete comments are removed. PowerPoint processes Marp notes and directives first.
- Attribute-free `br`, `b`, `strong`, `i`, `em`, `u`, `ins`, `s`, `del`, `strike`,
  `sub`, `sup`, `kbd`, `code`, `mark`, and `hr` use bundled Pandoc formatting. Breaks work
  inside pipe tables. PowerPoint renders an HTML rule as a visible separator on the same slide
  and uses editable text highlighting for marked text.
- `img` supports `src`, `alt`, `width`, `height`, and `title`. `a` supports `href`,
  `title`, `id`, and `name`. These use the regular Markdown image, link, and anchor behavior.
  Supply local files alongside the Markdown in the browser or CLI, or include them in a ZIP.
- Presentational containers keep their content and drop their attributes with a warning.
  Details are expanded with a bold summary. Markdown code blocks within details preserve their
  literal content, including a summary indented as code after a blank line. Unknown tags,
  malformed tag-like text, and unclosed comments are displayed literally with a warning.
  Markdown code spans and autolinks are preserved.
- Inside `$...$` and `$$...$$` math, `<` followed by a name and a math operator, such as
  `$x<c+1$` or `$a<input+1$`, or by the last operand, such as `$$a<b $$`, stays a comparison
  without a warning. A complete tag inside math is still validated and translated or escaped.
- Tags continued on blockquote lines, such as a link whose attributes continue after a `>`
  marker, are read like markdown-it reads them, without the quote markers.
- A tag that never closes, such as `<b onclick=x` at the end of a paragraph, is displayed
  literally with a warning instead of failing the conversion, even with an event handler or a
  prohibited URI. Unfinished active tags such as `<script` and `</iframe`, processing
  instructions (`<?`), CDATA sections, and doctypes also appear literally with an
  `html_literal` warning. A closing delimiter within the same paragraph makes the construct
  complete. Complete active constructs and complete tags with prohibited attributes fail
  validation, including malformed active tags with a closing angle.
- A no-break space (U+00A0) inside an unquoted attribute value, such as a link `title`, stays
  part of the value, as in markdown-it. Only ASCII spaces separate attributes.
- Each paragraph or setext heading is read on its own: math, comments, and tags in one block do
  not change how `<` is read in a later block. A line that would start an HTML block inside a
  paragraph or setext heading, such as a multi-line comment, is displayed literally with a
  warning when it is not removed.
- A standalone tag on a line that drops a quotation or list prefix can end a block in Pandoc.
  Sanitization keeps that boundary when it translates or escapes the tag. Use the same quotation
  or list prefix on each line to keep a multiline code span inside its container.
- An HTML comment inside a code span in math, such as ``$$`a<!-- x -->b`$$``, stays literal
  text: Pandoc reads it as math and markdown-it as code, so neither reads it as HTML.

Complete active elements such as `script`, event handlers, prohibited URI schemes, and raw Pandoc
attributes fail validation. Set the policy to `reject` to reject raw HTML. Select **Fail on HTML
warnings** in the browser, submit `strict=true` to the conversion API, or use `markweave convert
--strict` to fail a job when the HTML policy would otherwise return a warning. Warnings use
content-free categories and include a line and column when available.

## Table of contents, section numbering, and page breaks

Enable the table of contents or numbered sections under **Document structure**. Word templates
can supply defaults, and each conversion can override them. The built-in settings turn off
both options and include up to three heading levels when the table of contents is enabled.
Choose a depth from 1 through 6. Section numbering follows the Markdown heading hierarchy.

DOCX contains an editable table-of-contents field. In Word, use **Update Table** to populate
or refresh it after editing. PDF export populates entries and their page numbers before rendering.

To start a new page, insert the following empty fenced div at the top level with blank lines
around it.

```markdown
::: {.page-break}
:::
```

The marker also works in Markdown inside a resource archive. Markers in code blocks are literal.
The bundled filter emits a Word page break for the empty div and only uses fixed OpenXML.

## Math

The reader's `tex_math_dollars` extension turns `$...$` into inline math and `$$...$$` into display
math. Pandoc 3.10.2 converts both to native Word equations (OMML): inline math becomes an
`m:oMath` element inside the paragraph, and display math becomes a centered `m:oMathPara`. The
equations stay editable in Word and need no image, font, or network resource.

```markdown
Inline $E = mc^{2}$ in a sentence.

$$
\int_{0}^{1} x \, dx = \frac{1}{2}
$$
```

Raw TeX outside dollar delimiters, such as `\textbf{bold}` or `\begin{equation}`, is ordinary
text: the reader has no raw TeX support, so it is neither interpreted nor rejected.

Malformed TeX does not fail the conversion. When Pandoc cannot parse an expression such as `$x^$`,
`$\undefinedmacro{x}$`, or `$$\begin{matrix} a$$`, it keeps the original source, including its
dollar delimiters, as literal text and continues. The DOCX is still produced; Pandoc's warning is
not reported to the user because the adapter discards engine output. Pandoc is lenient with some
incomplete input; for example, `$\left( x$` still produces an equation.

PDF output renders the DOCX equations through LibreOffice Math. Without the LibreOffice Math module,
LibreOffice silently drops the equations from the PDF while the DOCX keeps them. The final image
installs the module, and its smoke test fails when equations are missing from the PDF.

## Cross-references

Give a standalone figure, pipe table, or display equation a label to number it.
Use the same label after `@` to cite it anywhere in the document, including before its
definition. Figure, table, and equation numbers each start at 1 and follow document order.

```markdown
See @fig:sample, (@tbl:results), and @eq:energy.

![Sample image](sample.png){#fig:sample}

| Measurement | Value |
|-------------|------:|
| Sample      |    42 |

: Measured values {#tbl:results}

$$
E = mc^2
$$ {#eq:energy}
```

A figure image must be alone in its paragraph. Include the local image in the source ZIP.
Put the table caption, starting with `: ` or `Table: `, in the paragraph immediately after
the table. Put the equation label on the same line as the closing `$$`. Label suffixes start
with an ASCII letter or digit and may also contain hyphens and underscores. Labels are
case-sensitive. Use each label once. If repeated, references use the first target.

DOCX, PDF, and editable PowerPoint show the same caption and reference numbers. References
are rendered as text, such as **Figure 1**, and equation numbers appear below the equation.
An unresolved reference keeps its original text and adds one conversion warning. Use a code
span or code block to show literal reference syntax.

## Process boundary

Each conversion uses a new temporary workspace containing only the Markdown input, approved
normalized resources, generated normalized Mermaid PNG resources, an opaque reference DOCX when
versioned-template mode is selected, isolated home/cache/config/data/temp directories, and
generated output. Pandoc receives no shell,
no standard input or captured document output, a
process group of its own, and only the explicitly supplied `PATH`, fixed `LANG=C.UTF-8`,
`LC_ALL=C.UTF-8`, and `TZ=UTC`, plus workspace-local directory variables. Host locale, timezone,
and unrelated environment values are not inherited.

The arguments are fixed to the approved reader, DOCX writer, workspace resource path, and fixed
input/output names. Versioned-template mode adds the workspace reference document; Pandoc-default
mode omits `--reference-doc`. The approved document options add fixed switches and the internal
page-break filter receives no user-selected arguments or include files.
Conversion and termination-grace timeouts are required configuration; the adapter does not select
production values. A timed-out process group is
terminated and then killed after its configured grace period.

LibreOffice uses the same isolated launcher and a fresh user profile for every PDF export.
An export with a Word table-of-contents field uses a fixed UNO script via a Unix-domain socket
in a private conversion directory. The script disables macros and external link updates and
updates document indexes before export. Other PDF jobs use LibreOffice's direct conversion mode.

## Stable failures

The component exposes content-free categories suitable for later API/job translation:

- `validation`: empty input, invalid YAML metadata, raw HTML, a Pandoc raw-code attribute, forbidden
  resource destination, or an image not materialized and approved by the input-package boundary;
- `workspace_failure`: workspace creation, preparation, output read, or cleanup failure;
- `pandoc_unavailable`: the configured executable cannot start;
- `pandoc_timeout`: conversion exceeds its configured deadline;
- `pandoc_failure`: Pandoc exits unsuccessfully;
- `invalid_docx`: successful execution returns an unsafe or structurally incomplete DOCX archive.

Errors do not include Markdown, template bytes, subprocess output, or workspace paths.

## Ownership boundaries

When no reference DOCX is supplied, the adapter omits Pandoc's `--reference-doc` option so Pandoc
uses its native default reference document. A supplied reference DOCX is intentionally opaque to
this adapter. Template validation owns fonts and
style policy. The archive/image, Mermaid, PDF, and resource-policy boundaries supply the validated inputs
and production limits. The generated DOCX check here is therefore limited to
safe ZIP member names and the minimum required OpenXML parts; it is not a substitute for template
validation.

The real integration suite uses the exact approved Pandoc 3.10.2 artifact, converts the T04 corpus,
and inspects the resulting OpenXML for headings, lists, links, tables, footnotes, code styles,
attributes, Unicode text, Mermaid media, inline and display math as OMML, malformed-math
literal fallback, and reference-document style propagation. CI downloads the
official Pandoc and Chrome artifacts, verifies their locked SHA-256 values, and installs Mermaid
from the T00 lock with Puppeteer downloads disabled. Final-image E2E additionally covers the
user-visible asynchronous conversion workflow in both storage profiles.
