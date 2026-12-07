# HTML and ODT outputs

Markweave can deliver a document conversion as one self-contained HTML file or as an OpenDocument
Text (ODT) file. Both use the same validated Markdown, archive, image, Mermaid, document-option,
and limit pipeline as DOCX and PDF. Select them with `output=html` or `output=odt` in the HTTP API,
`--output html|odt` for a server conversion, `--to html,odt` with `convert --local`, or the MCP
`convert_markdown` tool.

## Self-contained HTML

Pandoc writes one HTML5 file from the validated document. The file contains no reference to a
remote resource:

- Images from a ZIP archive and rendered Mermaid diagrams are embedded as `data:` PNG, JPEG, GIF,
  or WebP images. SVG sources are rasterized by the image pipeline first, so no SVG markup is
  embedded.
- A fixed internal template supplies an inline stylesheet and a Content Security Policy:
  `default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'`.
  The page cannot load scripts, frames, fonts, stylesheets, or remote images, even if it is opened
  from a web server.
- Links stay as ordinary navigation to the external destinations that input validation accepts
  for every output, and to in-document anchors.
- Markdown element attributes keep validated language tags, text direction (`ltr`, `rtl`, or
  `auto`, regardless of case), image dimensions, code-block start lines, and Pandoc custom-style
  and wrapper data.
  The same language and direction checks apply to YAML front matter. The table of contents uses
  a fixed ID. Unsupported attributes and template metadata are removed with one
  `[html_attributes_removed]` warning. Strict conversion treats the warning as an error.
- Before publication, a fail-closed validator parses the whole file against an element, attribute,
  URL, and stylesheet allowlist. Output outside that policy fails with `invalid_html`; it is never
  delivered.

Table of contents and section numbering follow the document options. Word templates do not apply
to HTML: when a template is selected, its document options are used, its styles are not, and the
conversion reports a `[template_not_applied]` warning.

The HTML size is bounded by `MARKWEAVE_CONVERSION_HTML_MAX_BYTES`, which defaults to
`MARKWEAVE_CONVERSION_PDF_MAX_BYTES`. Base64 encoding adds about 33% to the size of embedded
image data. Outputs above the cap fail with `html_limit_exceeded`.

## ODT

ODT is exported by LibreOffice from the same template-styled DOCX that the DOCX output delivers, so
the Word template's styles, fonts, and page layout carry over. With a table of contents, the export
uses the same private Writer session as the PDF export to populate the index before saving. The
export runs with the same isolation, timeout, cancellation, and DOCX input limits as PDF.

Word stores an SVG picture together with a PNG fallback. The ODT export keeps only the PNG
fallback, so no SVG markup reaches the ODT file, and the conversion reports one
`[odt_svg_fallback]` warning.

Before publication the ODT package is validated: the `mimetype` member must come first, be stored
uncompressed, and declare an OpenDocument text document; the archive must respect the DOCX entry,
size, and compression limits derived from `MARKWEAVE_CONVERSION_MAX_DECOMPRESSED_BYTES`; it must not
contain Basic or script libraries, scripts, event listeners, macro or DDE elements, OLE objects, or
SVG pictures; and every image must point to a member inside the package. The validator checks every
XML member, including embedded documents and XML types declared in the manifest. A violation
fails with `invalid_odt`. Engine failures use `odt_failure`, `odt_timeout`, `odt_cancelled`, and
`odt_limit_exceeded`.

## Downloads and traceability

Results download as `application/octet-stream` with `X-Content-Type-Options: nosniff` and an
attachment disposition, so a browser saves the HTML file instead of rendering it in the
application's origin. Jobs with document options record a schema-version-3 manifest with
`output_format` set to `html` or `odt` and the matching `output_html_sha256` or
`output_odt_sha256`; the ODT manifest also records the source DOCX digest and the LibreOffice
version. In job history, HTML and ODT belong to the `document` output family.

Local mode writes `NAME.html` and `NAME.odt` next to the other outputs and records them in the
local traceability manifest. LibreOffice is required only when ODT or PDF is requested.

## API compatibility in 0.10.0

Starting with `0.10.0`, conversion responses and job history can return `html` and `odt` in
`output`. Clients that exhaustively validate the former
`docx|pptx|pdf|both|pptx-bundle` set must regenerate their bindings or accept these two values
before upgrading. Existing requests and output formats are unchanged.

The OpenAPI gate classifies this response enum expansion as incompatible. The owner-approved
exception covers the exact `0.9.1` to `0.10.0` versions and enum sets. See the
[release migration history](archive/evidence/release-migration-history.md#html-and-odt-0100-api-exception).
