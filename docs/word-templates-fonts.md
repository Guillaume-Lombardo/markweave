# Word template and font validation

The service validates untrusted DOCX reference templates before storing or activating a version. The
validator first checks explicit deployment-owned byte, entry, expansion, XML element, depth, attribute,
and font-declaration bounds. It reads ZIP members in bounded chunks without extraction, rejects
encrypted or non-regular members and normalized path collisions, parses every XML relationship
part with entity expansion disabled, and verifies the internal OPC graph.

Macro-enabled content types, VBA, ActiveX, embedded packages, `altChunk`, OLE objects,
frames, subdocuments, and external images fail validation. External relationships are allowed
only for HTTPS, HTTP, or single-address `mailto:` hyperlinks that pass destination validation.
An attached Word template is removed from the copy passed to the engines. Conversions using that
reference report the removal in their warnings. The uploaded version retains its original bytes
and checksum for download and traceability.

Every Pandoc reference style is checked by identifier, Word name, and type. Template validation
identifies the missing style, font, or PowerPoint layout. The expected font declaration is stored
alongside the immutable version. Referenced fonts must resolve through the approved font policy.

Only after static validation does the activation probe run Pandoc 3.10.2 with a truly empty private
Markdown input. It validates that generated DOCX with the same security, style, and font contract,
then asks LibreOffice 26.2.5.2 to open and rewrite it using an isolated user profile and output
directory. Both engines run without a shell in a disposable workspace with an allowlisted
environment, deadlines, whole-process-group termination, and bounded regular-file outputs.
LibreOffice adds application-default font names to its rewritten package even when those fonts are
not installed or used by the source. The rewritten package is therefore rechecked for structure,
active content, relationships, and required styles; the original candidate remains authoritative
for expected fonts.

## Document structure defaults

For a Word template, set the table of contents, heading depth, section numbering, and PDF output
profile in the template's **Document structure** fields when creating or updating it.
These settings apply to new jobs that select the template. A conversion can override individual
fields. Editing the settings leaves queued jobs with the values resolved at submission.
LibreOffice embeds the fonts it uses in the PDF/A-2b and tagged profiles. Existing font substitution
rules still determine which installed font is used to render each glyph.

## Pinned fonts

The rootless toolchain installs exactly 32 upstream TTF files and exposes no system or LibreOffice
fonts through its isolated Fontconfig configuration:

- Liberation Sans, Serif, and Mono 2.1.5: twelve faces from the official release attachment,
  SHA-256 `7191c669bf38899f73a2094ed00f7b800553364f90e2637010a69c0e268f25d0`;
- Carlito 1.104: four faces from PGP-verified upstream commit
  `3a810cab78ebd6e2e4eed42af9e8453c4f9b850a`;
- Caladea 1.001: four faces from PGP-verified upstream commit
  `336a529cfad3d103d6527752686f8331d13e820a`;
- DejaVu 2.37: twelve faces from the upstream archive, publisher SHA-256
  `fa9ca4d13871dd122f61258a80d01751d603b4d3ee14095d65453b4e846e17d7`.

The installer verifies every archive, raw font, and notice before use. Liberation, Carlito, and
Caladea retain their complete SIL OFL 1.1 notices. DejaVu retains the complete combined Bitstream
Vera, DejaVu, and Arev license. Liberation and DejaVu provide no detached signature; Carlito and
Caladea use GitHub-verified signed commits. Exact sources and per-file checksums live in
`toolchain/document-engines/fonts/manifest.json` and `install-fonts.sh`.

Fontconfig resolves Arial to Liberation Sans, Times New Roman to Liberation Serif, Courier New and
Consolas to Liberation Mono, Calibri/Aptos/Aptos Display to Carlito, Cambria to Caladea, and Cambria
Math to DejaVu Serif. Generic sans, serif, and monospace chains begin with Liberation Sans,
Liberation Serif, and Liberation Mono respectively and retain DejaVu as fallback. The approved
corpus currently requires Latin and Greek only, so no Noto family is installed. Unknown families or
new script requirements fail activation until an administrator-approved pinned font image is built
and reviewed.

Word and PowerPoint ignore unused non-Latin script font mappings in Office themes. Concrete
font references and the Latin theme defaults still require approved families.

Template publication calls this validator before atomic activation. In both storage profiles, the
final-image E2E matrix covers successful publication of a valid template and its use by DOCX, PDF,
and combined conversions. It also submits bounded macro, external-relationship, missing-style, and
unsupported-font candidates through the final-image HTTP endpoint, requires their exact stable
rejection categories, and proves that none enters the template catalog. Focused rootless
real-engine integration tests retain the more detailed activation-boundary evidence.
