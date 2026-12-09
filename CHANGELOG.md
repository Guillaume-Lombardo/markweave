<a id="changelog"></a>

# Changelog

All notable user-visible, operational, security, compatibility, and deprecation
changes are recorded here. Entries use the release version as their stable link
target. Internal ticket choreography is intentionally excluded.

Use the [upgrade guide](docs/upgrading.md) for supported transitions and rollback, the
[release process](docs/releasing.md) for artifact evidence, the [security policy](SECURITY.md) for
private reporting, and the [support policy](SUPPORT.md) for help with a published release.

## [Unreleased]

<a id="release-0-11-0"></a>

## [0.11.0] - 2026-12-09

### Added

- The browser **2docx** workspace offers **HTML** and **ODT** outputs alongside DOCX, PDF, and
  DOCX + PDF. Word template styles do not apply to HTML.

- `MARKWEAVE_PUBLIC_BASE_PATH` serves Markweave below a path prefix such as `/markweave` on a
  shared host, behind a reverse proxy that either forwards or strips the prefix. Set the same
  value on the API, the frontend, and the router; the published images serve both root and
  prefixed deployments. Below a prefix, cookies are scoped to it, the CSRF and SSO flow cookies
  are named `__Secure-md_converter_csrf` and `__Secure-markweave_oidc`, and the OIDC redirect URI
  includes the prefix. See
  [Serving under a path prefix](docs/container-deployment.md#serving-under-a-path-prefix).
- `markweave convert --local --to pptx` builds an editable PowerPoint deck without a server,
  alone or with document outputs, in single, batch, and watch mode. It uses the service's
  presentation pipeline and rules, accepts `--slide-level`, `--presentation-dialect`, and a
  local PowerPoint `--template`, refuses a Word template for PPTX output, and records the
  presentation settings and actual engine versions in the traceability manifest.
- The GitHub Action's `formats` input accepts `pptx`. It takes effect once the Action pins a
  published image with local PPTX conversion; until then a `pptx` request fails before
  conversion with an actionable message.
- The local traceability manifest records the template `kind` (`docx` or `pptx`).
- The GitHub Action exposes the uploaded artifact's ID as the `artifact-id` output, so a later
  step can download that exact upload with `actions/download-artifact` `artifact-ids`.
- `MARKWEAVE_REVERSION_WORKER_MAX_LEASE_RECOVERIES` (from 0 to 1,000, provisional default 3) caps
  how many times an experimental 2md job is requeued after losing its lease. The last allowed
  attempt that loses its lease ends the job as `failed` with `lease_recovery_exhausted`. The
  broker termination proof is still required before an attempt that reserved a create intent is
  requeued or failed, and a durable cancellation request still wins.

### Changed

- Failed conversion jobs and Composer generations report more `error_detail` values.
  `invalid_pandoc_ast` identifies Pandoc output with an invalid document structure. It is reported
  under `pandoc_failure` with the message "Pandoc produced an invalid document structure." because
  it is an engine fault, not a problem in the Markdown. Earlier builds reported it as raw HTML
  under `validation`.
  Template failures under `template_integrity` carry one detail per validation code:
  `template_invalid_package`, `template_limit_exceeded`, `template_active_content`,
  `template_external_relationship`, `template_required_styles`, `template_font_contract`,
  `template_engine_unavailable`, `template_engine_timeout`, and `template_engine_failure`. A
  `template_required_styles` message names the missing product-required Word style or PowerPoint
  layout; names taken from the template are never included.
- A worker that shuts down gracefully stops processing and hands its job back to the queue
  without using the job's lease recovery allowance; only a lease left to expire uses it. Forward
  processing leases use database time for claim, renewal, fencing, and recovery. Keep the clocks
  of every API replica and worker synchronized, since result retention, cleanup claims, and
  webhook delivery deadlines still use host time. Migration `20261208_39` records these graceful
  releases separately from conversion attempts.
- Cancelling an in-flight Composer model step waits up to 500 ms for the call to release its
  egress slot on the same replica. When that wait times out, the `DELETE` returns
  `503 COMPOSER_SERVICE_UNAVAILABLE`; the cancellation is already durable and the same request
  can be retried to confirm the release.
- The Composer preview toolbar keeps a stable layout across revisions, disables zoom until a
  preview is displayed and at each zoom bound, gives phone controls 40 px touch targets, and
  shows which revision is being prepared or failed. DOCX previews use Letter size and one-inch
  margins when the document omits them.

### Fixed

- Convert a document that starts with a `-` list item whose first line holds two more hyphens,
  such as `- a--b item` or `- ---`, instead of refusing it as invalid YAML front matter.
  Front matter is recognized only at the start of the document, as Pandoc reads it, and the web
  client now packages images in such an item.
- Convert Markdown with HTML after spaced bullet markers, inside footnotes or definition lists,
  and at the edge of a quotation or list. Supported formatting is kept and unknown tags are
  displayed as text with a located warning. Complete active markup still fails validation.
- Convert HTML on a line that only lazily continues a list item or quotation paragraph, such as
  a tab-indented `> <b>x</b>` after `   ii. x`, instead of rejecting the document without a
  location. Browser uploads now find images in spaced bullet items, fancy list markers,
  definition lists, spaced footnote labels, and outdented HTML blocks the way the service does.
- Invalid 2md attempt output fails that conversion while the isolation broker continues
  serving other attempts. Runtime and inventory faults still require reconciliation.
- Stop combined local document and PowerPoint conversion before preparing the slides when the
  run has been cancelled or the deadline has passed.
- Show the same external-relationship error for Word and PowerPoint templates.
- `markweave validate` and CLI Markdown packaging honor the configured blockquote limits and
  share the CPU-time budget across all parsing passes in each operation. Both report a
  blockquote limit refusal as `markdown_blockquote_complexity`.
- Keep footnote references live in headings, lists, and block quotes that follow a footnote
  definition without a blank line. Fenced code also ends the definition. An initial `---`
  followed by a blank line renders as a horizontal rule, even when the document has later rules.
- Unfinished active HTML, such as `<script` or `<!DOCTYPE`, now renders as text with an
  `html_literal` warning in sanitize mode. Complete active markup still fails validation.
  Browser uploads include images after these fragments, and PowerPoint keeps subsequent
  Marp speaker notes.
- PowerPoint keeps a Marp speaker note that follows an unfinished `<pre`, a `<pre>` without a
  closing tag, or a declaration such as `<!ELEMENT`, which render as text with an `html_literal`
  warning. A Marp comment that shares an HTML block with other content, such as
  `<!-- note --> text`, is still not a speaker note, and now produces a `marp_note_dropped`
  warning.
- Authenticate GitHub release metadata reads in manual, scheduled, and release CI runs.
  Retry transient responses with bounded backoff and report the HTTP status when a read fails.
  The release workflow makes anonymous public reads when its job token is absent or blank.
- When `markweave mcp` runs with `--allow-dir` from a working directory that was deleted, the
  error no longer claims that `--allow-dir` is required.
- Display an unfinished HTML tag, such as `<b onclick=x` without a closing `>`, literally with a
  warning instead of rejecting the document. Complete tags with event handlers or prohibited URIs
  are still rejected.
- Keep `<` comparisons in math intact when a comment line inside quoted math is removed or a later
  paragraph holds HTML-like text, instead of escaping them with a warning.
- Accept a no-break space inside an unquoted HTML attribute value, such as a link `title`, instead
  of rejecting the document.
- Keep two code runs apart in display math when an HTML comment between them is removed.
- Translate supported HTML in a setext heading, and after a leading line that holds only
  spaces such as U+00A0, instead of rejecting the document.
- Reject named pipes (FIFOs) configured as Composer or webhook key files during startup.
- The web client retries a presentation preview refused with
  `PRESENTATION_PREVIEW_USER_LIMIT_EXCEEDED` up to twice in each open page. Each wait lasts at
  least `Retry-After`, plus a random delay. All the waits for one preview share a budget of 5
  seconds, and the client shows the refusal when the next `Retry-After` does not fit in what is
  left, however large it is. An abandoned preview that the API is still stopping therefore no
  longer blocks the next preview, provided it ends within those retries.
- A presentation preview whose outline exceeds the output bound now returns HTTP 422 instead of a
  retryable HTTP 503. The memory-cap message asks the user to split or shrink the document, and
  names `MARKWEAVE_PRESENTATION_PREVIEW_MEMORY_LIMIT_BYTES` as the setting an administrator can
  raise. A `SIGKILL` that the API did not send still returns the retryable HTTP 503, and is now
  logged with the `killed` preview failure. The output bound of a ZIP preview is now
  `1 MiB + 8 × max(ZIP size, Markdown entry cap)`, so a highly compressible archive with many
  slides is no longer refused, and the bound never exceeds the bound for a direct Markdown upload.
  [Configuration](docs/configuration.md) explains how `RLIMIT_AS` and the container's memory limit
  differ, and how to size `MARKWEAVE_PRESENTATION_PREVIEW_MEMORY_LIMIT_BYTES` below the
  container's free memory.
- Keep the isolation broker ready when a reverse attempt publishes its response while the broker
  copies the response marker. Podman could read the marker size before the replacement and its
  content after it. When that copy command fails, the broker now copies the marker once more
  after revalidating the live container, and still fails if the second copy fails.
- Keep the isolation broker running when its deadline watchdog starts late, after a dispatch had
  already finished in time. The watchdog now judges the instant the dispatch ended, and a
  dispatch that really outlives its deadline still stops the broker.

### Security

- Markdown blockquote parsing is bounded. Some quotation shapes took quadratic time: a 44 KB
  document could hold a parser for about 24 seconds. Each parse now limits visits to each line
  and the total work, and a shared CPU-time budget covers the parses of one submission, worker
  job, presentation preview, or local conversion. A document that exceeds either bound fails
  with `markdown_blockquote_complexity`. `MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS`
  (default 256, up to 65,536) and `MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS` (default 3)
  raise the bounds for quote-heavy documents; set the same values on the API and the workers.
  See [conversion and engine limits](docs/configuration.md#conversion-and-engine-limits).
- The frontend's `404` for `/_next/image` sends `X-Content-Type-Options: nosniff` and the
  standard `Referrer-Policy`.
- Every Pandoc process runs with a heap cap. A document that reaches it fails at once with
  `pandoc_failure` and the new `memory_limit` error detail instead of exhausting the worker's
  memory and being retried. The writer cap defaults to half the worker memory budget, clamped
  between 256 MiB and 640 MiB (384 MiB at the default 768 MiB budget), and 1 GiB locally.
  `MARKWEAVE_CONVERSION_PANDOC_HEAP_MAX_BYTES` overrides it, but never above the budget minus
  256 MiB.
- A footnote reference inside a footnote definition no longer makes Pandoc grow without bound. It
  is kept as literal text with a located `footnote_nested` warning, and strict mode refuses it.
  Repeated references to long footnotes that would copy more note text than the largest admitted
  source fail validation with the content-free `footnote_expansion` category. Every reference to
  a defined footnote counts, including one in inline code or a code block.
- A YAML metadata string whose footnote references another footnote fails validation with the
  content-free `footnote_metadata` category.
- Validation removes every leading byte-order mark, as Pandoc removes one, so extra marks can no
  longer hide the first footnote definition or the front matter from validation.
- A line shaped like a footnote definition directly after a text line no longer hides a footnote
  reference when it is indented four or more columns or starts with an ordered list marker other
  than 1, such as `2.`. Pandoc can read such a line as paragraph text, so validation treats its
  label as a reference: it is kept as literal text inside a footnote and counts toward the
  `footnote_expansion` budget elsewhere. A `>` indented four or more columns is also paragraph
  text, so a line holding it no longer ends a quoted footnote or counts as blank. A document of
  a few dozen bytes could otherwise bypass nested-reference neutralization, and a small one
  could bypass the expansion budget. The `footnote_nested` warning now reads "A footnote
  reference or definition inside a footnote was kept as text."
- A footnote label longer than 999 characters no longer hides its footnote from validation.
  Pandoc accepts labels of any length on one line, so nested references with such labels are
  kept as literal text and their repeated references count toward the `footnote_expansion`
  budget. A 3 KB document could otherwise bypass both checks.
- Validation converts every carriage return to a line feed before parsing. A lone carriage return
  split a line for validation, but Pandoc deleted it and joined the lines, so it could hide front
  matter or a nested footnote reference from validation.
- YAML front matter that uses anchors or aliases fails validation with the `yaml_front_matter`
  category. Pandoc parsed every alias as a separate copy, so nested aliases could multiply
  metadata and footnote copies past the validation budget. Presentations follow the same rule.
- YAML front matter must close with `---` or `...` at the start of a line. Validation stopped at an
  indented delimiter, while Pandoc kept reading the following lines as metadata, so those lines
  escaped every metadata check; such front matter now fails with `yaml_front_matter`.
- The local CLI converts UTF-16 Markdown files with a byte-order mark instead of failing after
  validation.
- Markdown validation reads footnote references in linear time. A long run of `[^` without
  spaces, such as `[^[^[^…`, in a document that defines a footnote once took quadratic time: a
  20 KB source held a worker for about 23 seconds. A footnote label now ends at an unescaped `[`,
  as Pandoc reads it, so no reference that Pandoc reads as a live footnote changes.
- A footnote label can no longer hide a link or an image from the link and image policy. With a
  definition such as `[^a[x]: n`, validation read `[^a[x](javascript:alert(1))` as a footnote
  reference and accepted it, while Pandoc rendered the link. Such links and images are now
  refused, kept as text, or replaced with their description, like the same link or image
  written directly.
- The web client matches raw HTML opening tags in linear time when it packages a selected
  Markdown file with its local images, which bounds HTML tag matching time in the browser tab.
- The web client reads footnote references in linear time when it packages a selected Markdown
  file with its local images. A long run of `[^` without spaces, such as `[^[^[^…`, in a file
  that defines a footnote once froze the browser tab: 160 KB took about 32 seconds. A footnote
  label now ends at an unescaped `[`, as the service reads it, so the browser no longer omits an
  image that such a label hid, such as `![x](image.png)` after a definition `[^a![x]: n`.
- The web client builds inline footnotes in linear time when it packages a selected Markdown file
  with its local images. A long run such as `[x][^[x][^…` without spaces holds one inline note
  per repetition, and the browser copied the whole token list once per note: 64 KB took about
  3 seconds and the time grew quadratically. An inline note nested in another, such as
  `^[a ^[![j](image.png)] b]`, now keeps its own note, so the browser packages its image as the
  service expects instead of omitting it.
- Presentation previews parse Markdown in a short-lived process outside the API process, so large
  or concurrent previews no longer slow down other API requests.
  `MARKWEAVE_PRESENTATION_PREVIEW_MAX_PROCESSES` (default 1) bounds how many run at once, and
  `MARKWEAVE_PRESENTATION_PREVIEW_MAX_PER_USER` (default 1) refuses further previews from the same
  user with HTTP 429 `PRESENTATION_PREVIEW_USER_LIMIT_EXCEEDED`.
  `MARKWEAVE_PRESENTATION_PREVIEW_TIMEOUT_SECONDS` (default 120) bounds the wait and the preview,
  and `MARKWEAVE_PRESENTATION_PREVIEW_MEMORY_LIMIT_BYTES` (default 1 GiB) caps each process. A
  preview that times out, stops early, or whose client disconnects has its process killed; the
  first two return HTTP 503 `PRESENTATION_PREVIEW_UNAVAILABLE` with `Retry-After`.

### Release notes

- Migration `20261208_39` follows `20261207_38`. See the
  [upgrade guide](docs/upgrading.md#upgrading-to-0110) before upgrading.
- The OpenAPI contract has no incompatible change from `0.10.0`; no API compatibility exception
  applies. Clients that branch on `error_code` should expect invalid Pandoc document structure
  under `pandoc_failure` with `error_detail` `invalid_pandoc_ast` instead of `validation`.
- Repository Compose and quickstart defaults use the verified `0.10.0` backend and frontend
  digests until the `0.11.0` images are published and their exact receipts are adopted.

<a id="release-0-10-0"></a>

## [0.10.0] - 2026-12-07

### Added

- Let local and HTTP CLI batches package images anywhere inside the batch root, such as
  `../shared/logo.png`, with the same symbolic-link, mount, and output-alias checks. Images
  outside the batch root fail their document with a message naming the reference. The uploaded
  package names the Markdown file's directories with placeholders, never local folder names. Watch mode
  regenerates documents when a shared image changes. Single-document conversion keeps its
  directory boundary.
- Figures, tables, and display equations can be numbered and referenced by number in DOCX, PDF,
  and editable PowerPoint.
- Citations and a bibliography render in DOCX and PDF from a Markdown archive with a local BibTeX
  or CSL-JSON file and a versioned CSL style.
- PDF conversions can produce PDF/A-2b for archival workflows or a tagged PDF with document
  structure for assistive technology.
- Scoped, expiring, and revocable API tokens give scripts and CI access to the HTTP API.
- Organizations can sign in through an OpenID Connect provider and map administrator access from
  provider groups.
- Operators can enable signed job-completion webhooks. Owners register endpoints that receive
  content-free notifications when their forward conversions succeed, fail, or are cancelled.
- A scoped stdio MCP server converts Markdown and discovers templates through the public API.
- Failed conversion jobs and Composer generations can include the optional `error_detail` field.
  The first value, `raw_html`, identifies raw HTML rejection independently of the error message.
- Local mode converts a directory or quoted glob in one command, and a watch mode regenerates
  outputs as Markdown and related assets change.
- A GitHub Action builds DOCX and PDF from Markdown, and the `markweave validate` command and
  `markweave-validate` pre-commit hook check staged Markdown before commit.
- Document conversions can produce one self-contained HTML file or an ODT file through the API,
  the CLI (`--output html|odt`, or `--to html,odt` in local mode), and MCP. HTML embeds images and
  Mermaid diagrams, carries a restrictive Content Security Policy, loads no remote resource, and
  removes unsupported attributes with a warning. ODT is exported by LibreOffice from the
  template-styled DOCX. See [HTML and ODT outputs](docs/html-odt-outputs.md).
- `MARKWEAVE_CONVERSION_HTML_MAX_BYTES` optionally bounds HTML output; it defaults to
  `MARKWEAVE_CONVERSION_PDF_MAX_BYTES`.

### Changed

- Report a warning when a `--batch` or `--watch` pattern matches an existing path literally,
  instead of silently narrowing the selection.
- Inline HTML in Markdown is sanitized during conversion: familiar formatting converts, literal
  angle brackets render as text with a warning, and active markup stays blocked. Operators can
  restore rejection with `MARKWEAVE_CONVERSION_HTML_POLICY=reject`. A per-job strict option in
  the API, the CLI (`--strict`), and the browser turns input warnings into failures.
- README-style Markdown and common archive layouts are accepted for DOCX, PDF, and editable
  PowerPoint.
- Forward conversion tolerates ignorable styling and configuration: it strips diagram directives,
  skips empty Mermaid fences, unwraps unsupported PowerPoint fenced divs, and sanitizes attached
  template relationships. Warnings explain each applied change, and YAML and document validation
  errors report their source location.
- Refresh the browser interface libraries, including the Markdown parser and native Composer
  PDF and PowerPoint renderers. The preview continues to ship the full upstream license notices.
- The browser uses a shared navigation, layout, and status design across conversion, Composer,
  and administration.
- Forward jobs stop retrying after the configured worker lease recovery limit. Webhook delivery
  recovery and expiration use bounded, indexed batches.

### Fixed

- A worker metrics scrape releases its connection admission before sending the response, so an
  immediate reconnect at the connection limit no longer receives `503`.
- Composer uses `error_detail` to show raw HTML guidance. Conversion job template failures use
  safe summaries, including for previously stored errors.
- Keep the conversion retry warning visible when a template search starts or fails.
- Composer shows failed generation status and its available error message.
- Local batch mode reports inaccessible assets with mount guidance and treats existing paths
  containing glob characters as literal paths.
- MCP advertises the installed service version and imports cleanly from the standalone CLI.
- Reverse job error messages are bounded before storage and reporting.
- OpenAPI generation preserves upload schemas even when FastAPI emits no components.
- The browser image serves bundled images without using the Next.js image optimizer.
- Keep math comparisons such as `$a<c+ onx$` and `$$a<b $$` intact after an HTML comment is
  removed, instead of rejecting the document or escaping `<` inside the equation. Read HTML tags
  continued on blockquote lines without the `>` markers, so their attributes are translated and
  validated instead of leaking into the text.
- Stop external workers promptly on SIGTERM while PostgreSQL is unreachable. Each PostgreSQL
  connection attempt now ends within `MARKWEAVE_DATABASE_CONNECT_TIMEOUT_SECONDS` (default 5 s)
  instead of the driver's 130-second default, which outlasted container stop grace periods.

### Security

- The frontend image omits the Next.js build cache and generated framework keys. At startup the
  frontend derives keys from a deployment-specific seed. Quickstart preserves the seed across
  restarts. Kubernetes deployments share it across replicas through the `md-converter-frontend`
  Secret. See [container deployment](docs/container-deployment.md).
- Update Zod to 4.6.7 in the Mermaid toolchain of the backend image and in the frontend
  development tooling. This fixes the high-severity memory exhaustion advisory for oversized
  constrained collections. The Mermaid toolchain also moves to Puppeteer 25.19.0.
- Match raw HTML opening tags in linear time in every Markdown parser of the service and the
  CLI packager. A tag with many unquoted attributes separated by Unicode spaces, such as a
  no-break space, could occupy a worker for seconds to minutes from a few hundred bytes.
- Update DOMPurify to 3.5.1 in the isolated Mermaid toolchain.
- Outbound webhook delivery uses the shared egress path, which rejects user-supplied destinations
  that resolve to internal services.
- MCP verifies requested file roots against the resolved home directory before accepting them.
- Patch cross-spawn, minimatch, and Vite in the frontend development toolchain.

### Release notes

- Conversion responses and history can return `html` and `odt` in `output`. Clients that
  exhaustively validate the former output set must regenerate their bindings or accept these
  values before upgrading. See
  [API compatibility in 0.10.0](docs/html-odt-outputs.md#api-compatibility-in-0100).
- Migrations `20261206_30` through `20261207_38` follow `20261127_29`. See the
  [upgrade guide](docs/upgrading.md#upgrading-to-0100) before upgrading.
- Repository Compose and quickstart defaults use the verified `0.9.1` backend and frontend
  digests until the `0.10.0` images are published and their exact receipts are adopted.

<a id="release-0-9-1"></a>

## [0.9.1] - 2026-11-28

### Added

- Word and PDF conversions support tables of contents, numbered sections, and explicit page
  breaks. Word templates can set defaults that individual browser, CLI, and API jobs can override.
  The effective options are recorded in conversion manifests.

### Fixed

- The production router returns an API response that arrives before a large request body has
  finished uploading, such as `401` for an expired session, instead of answering `502` after the
  upstream timeout. The request ceiling still answers `413`.
- Distributed restore preserves retained conversions that reference superseded template versions.
- Routine pull request CI checks release metadata locally and contacts public release services
  only when the source version, release attempt, or deployment pins change.
- Main CI failure tracking resolves the current repository name before creating or updating
  the alert issue, so a repository rename no longer causes a redirected write.
- The Compose quickstarts and bundled local conversion example now allow up to 50 pages per
  PDF, up from 5.

### Security

- Each API process limits concurrent authenticated forward-conversion uploads before reading
  multipart data. Saturated requests return HTTP 503 with `Retry-After` and leave no job or spool.
  Forward upload bodies also have a configurable deadline to release stalled slots.

### Release notes

- Migration `20261127_29` follows `20261126_28`. See the
  [upgrade guide](docs/upgrading.md#upgrading-to-091) before upgrading.
- Repository Compose and quickstart defaults use the verified `0.9.0` backend and frontend
  digests until the `0.9.1` images are published and their exact receipts are adopted.

<a id="release-0-9-0"></a>

## [0.9.0] - 2026-11-27

### Added

- Forward conversions resize oversized raster images proportionally by default to fit the
  configured width, height, and pixel limits. The job API, browser, and CLI report the
  original and resized dimensions. A separate hard pixel limit applies before decoding.
  Operators can restore strict rejection with `MARKWEAVE_CONVERSION_IMAGE_OVERSIZE_POLICY=reject`.
- Forward uploads can exceed the standard upload or uncompressed ZIP total after explicit
  confirmation, up to configurable hard ceilings. Accepted overrides are audited with the
  actor, measured sizes, limits, and job ID. Scanning, quotas, and per-member limits still
  apply. See the [upgrade guide](docs/upgrading.md#upgrading-to-090) for configuration and
  migration `20261126_28`.

### Changed

- The canonical [GitHub repository](https://github.com/Guillaume-Lombardo/markweave) is now
  `Guillaume-Lombardo/markweave`. Source links, clone commands, issue and support URLs, and
  release verification use the new location. Existing GitHub URLs redirect, and older
  release attestations retain their original signing identity. PyPI and GHCR package names
  stay the same.
- The weekly release qualification dry-run builds and tests the final images, generates SBOMs,
  and checks for Critical vulnerabilities without publishing artifacts.
- Refresh Python runtime dependencies, including FastAPI `0.165.0`, PyYAML `6.0.4`,
  pypdf `7.1.1`, boto3 `1.44.9`, python-multipart `0.0.34`, pydantic-settings `2.16.3`,
  and SQLAlchemy `2.1.9`. The frontend workspace accepts Node.js `>=24.19.0 <25`.
  The published images still use the pinned Node.js `24.19.0` runtime.

### Release notes

- Repository Compose and quickstart defaults use the verified `0.8.0` backend and frontend
  digests until the `0.9.0` images are published and their exact receipts are adopted.

<a id="release-0-8-0"></a>

## [0.8.0] - 2026-11-21

### Added

- Composer adds reviewed Office edits on exact revisions. The model can propose text edits for
  DOCX paragraphs and PPTX slide and speaker-notes text, and bounded structure edits change DOCX
  paragraph styles, reorder PPTX slides, and replace scanned images. Each edit is applied only
  after a human accepts it in the browser or the CLI, with preservation checks. A permissioned
  reference library lets proposals cite reviewed sources. Model assistance still requires
  `MARKWEAVE_COMPOSER_ENABLED=true` and its policy settings; permitted users keep drafts,
  revisions, and exports without a model connection. Migration `20261021_27` adds the library
  and citation state. Composer and the experimental 2md reverse conversion are now
  feature-frozen: only fixes, security and dependency updates, and removals are accepted.

### Security

- Update the reverse-attempt image to `firecrawl-anydoc==0.2.5` and Rust `zip` 9.5.1 to
  address GHSA-m665-v7pm-7grj. Drain queued and running reverse jobs before switching to the
  matched release images so jobs complete with the engine version they recorded at submission.
- Container images adopt the reviewed Red Hat UBI `mod_http2` and `ca-certificates` updates, and
  Pillow moves to version 13.
- The backend Mermaid toolchain adopts DOMPurify `3.4.17`, which fixes GHSA-cg2g-xh64-v4q7.
- The Next.js frontend moves from `16.3.8` to `16.4.6`, fixing the Critical advisories
  GHSA-2464-fhr4-w9xw and GHSA-673q-mjm6-r5xr, which have no `16.3` backport.
- The frontend runtime image applies the fixed UBI `ca-certificates` build for the Critical
  CVE-2026-114406.

### Changed

- Accept UBI RPM version updates within the reviewed package and license baseline, refresh Python
  and Mermaid dependencies, and track main CI failures in one GitHub issue.
- The backend image ships Mermaid CLI `12.2.0`, and job traceability records that version.
- Python images no longer ship the uv build cache.

### Fixed

- The Compose router healthcheck sends the public `Host` header, so a deployment with a public
  origin reports healthy.
- Composer generation waits for the template catalog, and reverse-conversion broker readiness and
  termination are more reliable under load.
- Image builds fetch the pinned LibreOffice `26.2.5` archives from the permanent Document
  Foundation archive, because the stable mirror no longer serves that release. The bytes and
  SHA-256 pins are unchanged.

### Removed

- The experimental `kubernetes` extra and the `markweave-kubernetes-attester` executable. Use the
  rootless Podman broker for reverse conversion.
- Legacy `MD_CONVERTER_*` configuration aliases now prevent startup. Rename each
  `MD_CONVERTER_<SUFFIX>` variable to `MARKWEAVE_<SUFFIX>` and remove the old
  definition, including empty or duplicate entries. Startup errors list the
  replacements without exposing their values. See the
  [configuration migration table](docs/upgrading.md#configuration-compatibility).

### Release notes

- Repository Compose and quickstart defaults remain pinned to the verified `0.7.5` backend and
  frontend digests until the `0.8.0` images are published and their exact receipts are adopted.

<a id="release-0-7-5"></a>

## [0.7.5] - 2026-10-12

### Security

- The Next.js frontend moves from `16.3.4` to `16.3.8`, fixing the Critical advisory
  GHSA-vcvr-r3jv-pc5j and the High advisory GHSA-cjq9-62q9-8jv4 together with lower-severity
  Next.js advisories. `eslint-config-next` follows the same patch.
- The frontend lockfile adopts fixed releases of `sharp` `0.35.5`, `undici` `7.30.0`,
  `brace-expansion` `1.1.21` and `5.0.12`, `js-yaml` `4.3.2` and `source-map-js` `1.2.2`. No High
  or Critical advisory with an available fix remains in the frontend dependency tree.
- The backend image adopts the reviewed Red Hat UBI curl `7.76.1-40.el9_8.8` update
  (`curl-minimal`, `libcurl-minimal` and `libcurl-devel`), which fixes CVE-2026-8924 and
  CVE-2026-11856.

### Release notes

- Version 0.7.4 was published to PyPI only. Its container release stopped at the
  Critical-vulnerability gate before any image was published, so no `0.7.4` backend, frontend or
  reverse-attempt image exists. Version 0.7.5 contains every 0.7.4 change and supersedes it for
  container deployments: upgrade containers from `0.7.3` directly to `0.7.5`. Never invent
  `0.7.4` image digests or run a `0.7.4` or `0.7.5` package against `0.7.3` images.
- Repository Compose and quickstart defaults remain pinned to the verified `0.7.3` backend and
  frontend digests until the `0.7.5` images are published and their exact receipts are adopted.

<a id="release-0-7-4"></a>

## [0.7.4] - 2026-10-11

### Added

- `markweave convert SOURCE --local` converts a local file without a server, an account or ClamAV.
  It runs the service's validation, archive, image, Mermaid, Pandoc and LibreOffice adapters with
  the same `MARKWEAVE_*` limits, records the engine versions it used in a content-free
  traceability manifest, fails clearly when a required engine is missing, and warns when an engine
  version differs from the approved pin; `--require-pinned` turns that warning into a failure. A
  documented container invocation runs it with the bundled engines.
- The **2docx** and **2pptx** workspaces accept several files, a selected folder or a dropped
  folder, and remote `markweave convert` collects the local images referenced by a Markdown path.
  Both clients package the Markdown and its referenced images in the approved archive layout before
  upload; the service still applies every archive, path, image, size, count and scanning rule.
- An optional, permission-gated Composer workspace foundation: secure instance and personal model
  connections, administrator **LLM settings**, chat-driven proposals and questions with human
  accept or reject decisions, immutable Markdown and source revisions with native DOCX and PPTX
  revision previews, permissioned author knowledge, and typed DOCX template filling. Composer ships
  disabled by default; enabling model access requires `MARKWEAVE_COMPOSER_ENABLED=true` and the
  documented policy settings, which an administrator policy can narrow but not expand. Composer is
  not yet qualified as a complete product: its Office editing tools, complete cross-cutting
  acceptance and the 0.8.0 minor release remain pending. Migrations 20 to 26 add its persistent
  state.
- Inline, display and malformed TeX math are documented and covered by DOCX, PDF and PowerPoint
  golden tests; the final-image smoke fails when LibreOffice Math is missing.

### Changed

- `markweave restore` accepts recovery sets created by an earlier supported schema. It verifies a
  set against the schema of its recorded revision, migrates it to the current head and verifies
  stable object references again. Supported sets start at schema revision `20260829_14`
  (release 0.5.0); older, unknown or newer revisions are refused with stable errors.
- The Compose quickstart files are consolidated from ten to seven. The Next.js browser tier is part
  of `compose.yaml`, and the Podman browser settings are part of `compose.podman.yaml` and
  `compose.podman-trusted-upstream.yaml`; `compose.nextjs.yaml`, `compose.nextjs-podman.yaml` and
  `compose.nextjs-podman-trusted-upstream.yaml` are removed. Every supported helper mode renders the
  same configuration as before.
- Admission, workers and job traceability record Mermaid CLI `11.17.0`, the version the final image
  ships, and the final-image smoke compares every recorded engine version with its executable.
- User and session settings share one navigation entry, and the primary header and Administration
  setup are more compact.
- The documentation index exposes a conversion capability matrix, and the package metadata
  describes the PowerPoint and experimental document-to-Markdown workflows.
- Container images adopt the reviewed Red Hat UBI OpenSSL `3.5.8-2.el9_8` package update.

### Fixed

- Composer decisions no longer fail with HTTP 412 when a model step commits a new proposal or
  question while the workspace loads; the workspace reads one version-consistent draft snapshot.
- Restore verification accepts a missing upload only when its retention cleanup completed; a
  missing active, unexpired or cleanup-incomplete upload still fails verification.
- Distributed restore inserts template version pointers in dependency order with integrity triggers
  enabled, and standalone restore accepts recovery-set paths containing `#`, `?` or `%`.

### Known limitations

- A distributed recovery set that contains a retained conversion job referencing a superseded
  template version cannot be restored yet.

### Release notes

- Repository Compose and quickstart defaults remain pinned to the verified `0.7.3` backend and
  frontend digests until the `0.7.4` images are published and their exact receipts are adopted.

<a id="release-0-7-3"></a>

## [0.7.3] - 2026-09-22

### Fixed

- Reverse-recovery qualification selects the exact synthetic first attempt before fault injection,
  preserving strict runtime identity checks when several conversions are queued.

### Release notes

- Continues the incomplete 0.7.2 release with a fresh matched image set. The 0.7.2 Python package
  remains published; its container qualification failed before image publication or retention.
  Deployments remain on the verified 0.7.1 image digests until 0.7.3 publication and adoption pass.

<a id="release-0-7-2"></a>

## [0.7.2] - 2026-09-22

### Added

- Experimental structured `.pptx` extraction can produce slide-oriented Markdown or the documented
  Marp subset through the API, browser, and CLI. Presenter notes and normalized images default to
  enabled for structured modes; meaningful unsupported presentation content receives warnings or
  placeholders. Ordinary anydoc extraction remains the default.

### Changed

- Conversion history supports output-family filtering through the API and browser.
- Reverse-job traceability persists structured extraction options in migration 19.

### Fixed

- CLI reverse waits preserve their deadline classification at the final HTTP poll.
- Reverse reconciliation uses a consistent inventory snapshot during verification.
- Reverse workers resume interrupted attempts only after durable termination acknowledgement is
  ordered ahead of recovery.

<a id="release-0-7-1"></a>

## [0.7.1] - 2026-09-20

### Changed

- Split oversized broker, runtime, reverse-job persistence and private anydoc
  compatibility modules into explicit responsibilities while preserving public
  imports, conversion output, security checks and database transaction boundaries.

<a id="release-0-7-0"></a>

## [0.7.0] - 2026-09-20

### Fixed

- Progress-to-download transitions preserve the status column height.

- File selection displays the selected document consistently for picker and drag/drop in every conversion workspace.
- Download buttons match the primary conversion action; recent history shows source names with conversion identifiers in tooltips.
- PowerPoint slide settings start collapsed and can be expanded on demand.

### Added

- Markweave branding and a dedicated browser tab icon.

- The `2pptx` workspace generates editable PowerPoint from Markdown, a documented Marp
  subset or ZIP assets, with optional PowerPoint templates, outline preview and source bundles.
  Omitted templates use Pandoc’s native reference presentation.

### Changed

- Navigation tabs are now `2docx`, `2md`, and `templates`.
- The primary navigation shows the Markweave release version directly below the `eave` suffix of the product name.
- Recent conversion lists hide expired conversions, including jobs whose updated
  status reports expiration while the workspace is open.

<a id="release-0-6-4"></a>

## [0.6.4] - 2026-09-20

### Fixed

- Release commands reliably reap orphaned subprocesses and clean up their process groups.
- The Kubernetes WebSocket adapter supports the updated SDK protocol and channel state.

### Changed

- Reverse persistence and broker codecs are split into smaller components.
- Local distributed-test services have an automated setup, and asset permission tests work
  across checkout locations.

<a id="release-0-6-3"></a>

## [0.6.3] - 2026-09-19

### Changed

- Navigation tabs are now `md 2 docx`, `x 2 md`, and `template docx`. Reverse
  conversion retains its Experimental badge; routes and supported outputs are unchanged.
- The reverse-service unavailable message now identifies a service/configuration problem
  instead of suggesting an unsupported uploaded document.

### Fixed

- Reverse job polling and timer cleanup no longer raise browser `Illegal invocation` errors.
- The container inventory pin now matches the reviewed UBI Mesa RPM update.
- Reverse-worker mTLS certificate pins now load from their documented JSON environment value.
  Forward and reverse uploads remain independent, with navigation and late-response regressions.

<a id="release-0-6-2"></a>

## [0.6.2] - 2026-09-11

### Added

- An experimental reverse-conversion workflow converts supported office documents to Markdown
  with bounded asset extraction through the browser, HTTP API, and CLI.
- Durable reverse jobs run through an authenticated rootless Podman isolation broker, with an
  optional Kubernetes backend and node-level runtime attestation foundation.
- Public security and support policies document vulnerability reporting and supported releases.

### Changed

- JavaScript tooling now uses one deterministic pnpm workspace for the frontend and toolchain.
- Reverse queue metrics, audit events, recovery state, cancellation, and result retention are
  available in both standalone and distributed storage profiles.

### Fixed

- Rootless Podman quickstarts route the browser and API correctly from the host without weakening
  their loopback-only exposure.
- Mutation campaigns retain exact idle-expiry coverage while avoiding out-of-scope generated
  mutants.

<a id="release-0-6-1"></a>

## [0.6.1] - 2026-09-03

### Fixed

- Frontend release images now retain their exact OCI config identity through staging, allowing the
  paired backend/frontend supply-chain evidence to be verified before registry publication.
- Final-image admission and simple Podman Compose lifecycle checks now use deterministic dedicated
  connections and private-socket teardown behavior.

<a id="release-0-6-0"></a>

## [0.6.0] - 2026-09-03

### Added

- A separate rootless Next.js frontend image and same-origin production router now serve the
  complete browser workflow while FastAPI remains the sole API and operational authority.
- Release evidence binds the exact tested backend and frontend image bytes, SBOMs, scans,
  provenance, publication receipts, source revision, version, and frontend lockfile.

### Changed

- Browser pages, framework assets, and unknown browser paths route to Next.js; exact API,
  download, OpenAPI, health, readiness, and metrics paths route directly to FastAPI.
- Standalone and distributed deployment examples and quickstarts accept only a matched immutable
  backend/frontend pair. Public defaults remain on the last published pair until the
  post-publication digest-adoption pull request.

### Removed

- The legacy FastAPI-rendered pages and their static browser assets. The backend no longer serves
  `/`, `/login`, `/change-password`, `/convert`, `/templates`, `/logout`, or `/static/**`.

<a id="release-0-5-2"></a>

## [0.5.2] - 2026-09-01

### Changed

- Completed DOCX, PDF, and combined ZIP downloads now preserve the uploaded source filename stem,
  including safe RFC 5987 encoding for non-ASCII names. Retained legacy jobs without source
  metadata continue to use the `conversion-<job-id>` fallback.

<a id="release-0-5-1"></a>

## [0.5.1] - 2026-08-31

### Security

- Markdown conversions now accept strictly validated absolute HTTP(S) hyperlink destinations
  without permitting Pandoc or the document to load remote resources. Remote images and unsafe,
  malformed, credential-bearing, or non-HTTP(S) destinations remain rejected.

<a id="release-0-5-0"></a>

## [0.5.0] - 2026-08-31

### Added

- The installed `markweave` CLI now covers authentication and session profiles,
  conversion and job lifecycles, template administration, user administration,
  audit and health operations, and the local runtime and recovery commands.
- Python installations can select the supported server, standalone, distributed,
  or complete dependency extras without changing the public import surface.

### Changed

- Final source-built containers and their deployment, recovery, smoke, and E2E
  workflows now enter through the supported `markweave` commands.
- The reviewed final-image RPM inventory now includes the UBI `tar` maintenance
  update from `1.34-11.el9` to `1.34-13.el9_8`.
- `MARKWEAVE_*` is now the canonical configuration namespace. During 0.x,
  matching validated `MD_CONVERTER_*` aliases remain compatible; conflicting
  dual definitions fail closed.

### Deprecated

- `MD_CONVERTER_*` configuration aliases are deprecated and will be removed in
  1.0. Migrate to the equivalent `MARKWEAVE_*` settings before that release.

<a id="release-0-4-0"></a>

## [0.4.0] - 2026-08-29

### Added

- Startup CSV user provisioning can create or update local accounts atomically.
- Administrators can require password renewal; affected users receive a restricted
  session until they choose a new password and sign in again.

### Security

- Provisioning updates advance account authentication state and revoke existing
  sessions, preventing stale credentials from retaining access.

<a id="release-0-3-5"></a>

## [0.3.5] - 2026-08-28

### Added

- A loopback-only insecure SSH-tunnel evaluation mode is available for temporary
  testing. It is not a production deployment mode.

<a id="release-0-3-4"></a>

## [0.3.4] - 2026-08-28

### Security

- Quickstart login-origin validation now preserves explicitly configured custom
  loopback ports and same-host reverse-proxy origins.

<a id="release-0-3-3"></a>

## [0.3.3] - 2026-08-27

### Changed

- The trusted-upstream antivirus quickstart uses `slirp4netns` where rootless
  Podman cannot provide the required CNI port mapping.

<a id="release-0-3-2"></a>

## [0.3.2] - 2026-08-27

### Added

- An explicitly configured trusted-upstream malware-scanning boundary is
  supported for the rootless Podman quickstart.

### Security

- The default local ClamAV boundary remains fail closed; trusted upstream mode
  requires an operator-controlled proxy that scans every upload and prevents
  direct application access.

<a id="release-0-3-1"></a>

## [0.3.1] - 2026-08-26

### Fixed

- Release-publication recovery handles a queued publication without changing the
  released package contract.

<a id="release-0-3-0"></a>

## [0.3.0] - 2026-08-25

### Added

- The first approved public Markweave release delivered the browser and HTTP API
  workflow for authenticated Markdown conversion, immutable Word templates,
  asynchronous job status, cancellation, and result download.
- Standalone SQLite/PVC and distributed PostgreSQL/S3-compatible storage
  profiles share the same durable queue and recovery contract.

### Security

- Uploads are scanned by ClamAV before durable processing, unsafe archives and
  remote document resources are rejected, and the final image runs rootlessly
  with a read-only root filesystem and no added capabilities.

### Operations

- Protected automatic package and container publication is bound to an exact
  `main` version transition, verified artifacts, provenance, and release
  evidence.

## Link targets

- [Changelog top](#changelog)
- [0.6.4](#release-0-6-4)
- [0.6.3](#release-0-6-3)
- [0.6.2](#release-0-6-2)
- [0.6.1](#release-0-6-1)
- [0.6.0](#release-0-6-0)
- [0.5.2](#release-0-5-2)
- [0.5.1](#release-0-5-1)
- [0.5.0](#release-0-5-0)
- [0.4.0](#release-0-4-0)
- [0.3.5](#release-0-3-5)
- [0.3.4](#release-0-3-4)
- [0.3.3](#release-0-3-3)
- [0.3.2](#release-0-3-2)
- [0.3.1](#release-0-3-1)
- [0.3.0](#release-0-3-0)
