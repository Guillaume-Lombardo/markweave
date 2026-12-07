# Conversion and job CLI

The installed `markweave` client submits conversions and manages the current user's jobs only
through the authenticated `/api/v1` HTTP API. Sign in first with `markweave login`; every command
uses the selected owner-only connection profile and never opens server repositories, object stores,
or worker services.

## Submit a conversion

Submit Markdown or a ZIP archive and select DOCX, PDF, both, self-contained HTML, or ODT
(`--output html|odt`, see [HTML and ODT outputs](html-odt-outputs.md)):

```text
markweave convert source.md --output docx
markweave convert bundle.zip --output both --idempotency-key deployment-42-document-7
```

The default output is DOCX. The client sends a canonical private upload name based only on the
`.md` or `.zip` kind; it does not print or log the local source name or document content. Successful
output includes the job identifier, durable correlation identifier, and server-provided polling
delay. Keep the correlation identifier when reporting a problem.

Use `--toc true`, `--toc-depth 2`, and `--number-sections true` to add a table of contents
and numbered headings. Boolean options also take `false`, which overrides an enabled template
default. The depth accepts 1 through 6. The same flags work with `convert --local` and with
`templates create` or `templates update` to set Word template defaults. When updating a template,
provide all defaults you want to keep if you pass any of these flags.
Use `templates update --reset-document-options` to restore the built-in defaults.

Use `--pdf-profile pdf-a-2b` for archival output or `--pdf-profile tagged` for structural
tags. The flag also works with `convert --local` and Word template commands. Choose
`--pdf-profile standard` to override a template profile. If the requested profile cannot be
applied, the CLI can still return a safe PDF with a `pdf_profile_unavailable` warning, including
with `--strict`. If a script requires the selected profile, check that `pdf_profile_applied` is
`true` in the job manifest or in the local manifest's `pdf` object. A tagged export carries no
PDF/UA conformance claim.

## Markdown with local images

When a Markdown source references local images, `markweave convert` collects them and uploads a
ZIP package instead of the bare Markdown file (specification section 3.7, decision D2):

```text
uv tool install 'markweave[packaging]'
markweave convert ./report/report.md --output docx
```

The references are found and resolved by the service's own Markdown parser module, so the client
packages exactly what the service validates. That parser needs the optional `packaging` extra (see
[Python distribution](python-distribution.md#installation-profiles)); the final image includes it.
On a base installation, a Markdown source containing image syntax (`![`), or starting with YAML
front matter and containing a backslash (a double-quoted YAML escape such as `\x21` can decode
into image syntax), fails before upload with `packaging_unavailable` and installation guidance.
`--no-package` uploads any Markdown source unchanged, as earlier releases did.

The client places the Markdown at the root as `document.md` and each referenced PNG, JPEG, SVG,
GIF, or WebP image at its referenced relative path, in a deterministic uncompressed ZIP. Repeating
the same command with the same idempotency key therefore sends the same payload. Only referenced
images are read, and only from the Markdown file's directory tree (in a batch, from the batch
root, as described in [shared assets in a batch](#shared-assets-in-a-batch)). That directory is opened once,
before the Markdown is read, and the Markdown and every image are read through it, so renaming or
replacing the directory or an ancestor afterwards cannot redirect reads. Each image path component
is opened relative to its already-open parent directory without following symbolic links, so any
symbolic link in an image path, including one swapped in during packaging, is refused with
"Markdown image path escapes the archive." Before reading images the client reads the service's upload limit
from `conversion-options` and refuses a package that would exceed it with the service's
`conversion_request_invalid` error: file sizes are checked before reading, and the built archive
is checked before upload. Remote image URLs are
never fetched. The service replaces HTTP(S) images with their descriptions and approved HTTPS links. Markdown without local image references is uploaded
unchanged.

Successful output reports `packaged_images` in JSON and the packaged image count in human output.
Missing, escaping, absolute, or otherwise invalid image references fail before any upload with the
service's stable `validation` code and message, for example:

```text
Markdown image is missing or unapproved.
Markdown image path escapes the archive.
Markdown image path is invalid.
```

The service applies every archive, path, image, SVG, size,
count, and malware-scanning rule to the package; a package above the configured upload limit is
refused with `conversion_request_invalid` or `conversion_request_too_large`, and image limits fail
the job with the stable `validation` error.

## Template selection

Omit both template options to use Pandoc's default reference document. To pin styling, provide the
visible template identity and its exact current immutable version together:

```text
markweave convert source.md \
  --template-id 11111111-1111-4111-8111-111111111111 \
  --template-version-id 22222222-2222-4222-8222-222222222222
```

An explicit idempotency key is owner-scoped and payload-sensitive. Repeating the same request with
the same key returns the original job; changing its source or parameters returns the server's
stable conflict. `--retries COUNT` retries only ambiguous network failures, accepts at most five
retries, and requires an explicit idempotency key.

Use `--profile NAME` on any remote command to select a non-default connection profile. Global
options such as `--json` and `--timeout` precede the command name.

## Convert a batch

Use `--batch` with a directory, file, or quoted glob. An existing path is matched literally,
including names such as `'report[1].md'`. When the glob characters you typed match an existing
path literally, the report adds the warning `pattern matched an existing path literally; it was
not expanded as a glob`, so a narrower selection than intended is visible. If such a path is not
a Markdown or ZIP input, the `batch_empty` error says that the pattern matched literally. A
directory is searched recursively. A glob matches
relative paths, and `**` includes subdirectories. Batch inputs can be Markdown (`.md`,
`.markdown`, `.mkd`) or ZIP files.

```text
markweave --json --timeout 120 convert 'reports/**/*.md' --batch --concurrency 2 --output docx
markweave convert reports --local --batch --concurrency 2 --to docx,pdf -o out/
```

The default is one conversion at a time. Use `--concurrency` to select between one and eight.
Each document has its own outcome, and the final exit code is 1 if any document failed. The JSON
report has `succeeded` and `failed` counts and an `items` array with one result or error per input.
Reports identify local inputs by their path relative to the selection root. Confirm larger
archives in advance with `--allow-large-archive` when needed. Ctrl-C or SIGTERM cancels work
that the client is still handling. An already accepted HTTP job remains available to inspect
or cancel on the server.

An HTTP batch waits for each job's terminal state. Supply `--timeout` as a per-document deadline
for service requests and polling. The client shares the server's `Retry-After` delay across the
batch and retries quota and capacity responses within each document's deadline. A successful
item provides the job ID for `markweave jobs download`. If a job was accepted but could not be
waited on, its ID is still included so you can inspect or cancel it. A timeout does not cancel
a server job. When using `--idempotency-key`, repeat the same key and selection to resume with
the same job IDs. The client derives an individual key from the supplied key and each relative
input path. With no supplied key it generates new keys for the current batch, so retries within
that batch can safely reuse them.

Local batches package referenced images and local bibliography files with their Markdown
before validation. Outputs share the directory given by `-o`. Inputs with identical filename
stems or stems that differ only in case or Unicode normalization fail with
`batch_output_collision`. Give the inputs distinct stems or convert them in
separate batches with different output directories. Use an output directory outside the
input tree with `--overwrite` so batch outputs cannot replace a referenced asset.
Replacement requires a complete check of the input tree for aliases of the output directory.
If the check cannot finish, the command stops before writing any outputs. The scan is
best-effort under concurrent renames. A rename can move an alias into a directory after that
directory has been scanned. Keep the input tree's directory layout stable during replacement.
Local and HTTP batches skip mounted subtrees, including bind mounts, and report each mount once by its
path relative to the input root. The warning reads `skipped: separate filesystem; run a batch
with it as its own root`. JSON reports include these warnings in `skipped_mounts` when present.
Skips alone leave the exit status successful. You can select a mount as the input root. If a
document requires an asset on a skipped mount, its error names the referenced asset and the
rest of the batch continues. Symlinked sources and unreadable or depth-limited subdirectories
are reported in `warnings` and skipped. An explicitly selected root, output directory or local
template can use a symbolic link. Links encountered inside the input tree are not followed.

### Shared assets in a batch

In a local or HTTP batch, an image can be anywhere inside the batch root, the directory the
selection starts from. A common layout keeps shared images beside the documents:

```text
reports/
├── shared/logo.png
├── q1/summary.md      references ../shared/logo.png
└── q2/summary.md      references ../shared/logo.png
```

`markweave convert reports --local --batch -o out/` packages each summary with the shared logo.
The client keeps the Markdown file's depth below the highest directory its images reach, for
example `markweave-directory-1/document.md` and `shared/logo.png`, so the service sees the
references unchanged. The Markdown file's own directories get these placeholder names, so local
folder names never reach the service and never make the package invalid. The client picks
placeholder names that none of the document's references uses. An absolute image path fails with
a message that names it.
Bibliographies stay beside or below their Markdown file. The batch boundary rules apply to every
shared image. Paths are opened from the batch root descriptor without following symbolic links,
separately mounted directories are refused, and directories that alias the output directory are
refused. The Markdown file and its shared images are opened separately from the batch root, so
a concurrent rename inside the root can change which file inside the root is read, but never
makes the client read outside it. An image outside the batch root fails its document with
`Referenced asset '../../logo.png' is outside the batch root.`, which names the reference. A symbolic link in a
shared image path fails with a message naming the reference. The rest of the batch continues. To
include assets from a higher directory, select that directory or a glob that starts there as the
batch root. A single-document conversion still reads images only from the Markdown file's
directory tree.

## Watch a local input tree

```text
markweave --json convert drafts --local --watch -o rendered/
markweave convert 'drafts/**/*.md' --local --watch --concurrency 2 -o rendered/
```

`--watch` also accepts one file beneath the watched root. Use an existing, dedicated output
directory separate from the input tree. An explicitly selected template can be outside the input
tree and is read from its originally selected directory.
The same mount boundary applies during watch mode.
The watcher converts the initial selection, then waits for changes to settle before regenerating
documents affected by an edit to a source, a referenced image or bibliography, or the selected
template. Referenced assets can be anywhere inside the watched root, as in a batch, and a change
to a shared image regenerates every document that references it. Symlinked
directories and sources are skipped. A referenced asset through a symlink fails its document. When a missing resource
appears, its document is retried. Outputs stay available when a later conversion fails or the
source is removed. If an alias check cannot finish, the watcher reports and skips that
cycle, then retries discovery. It tracks up to 256 referenced assets per document and warns if
it reaches that limit. The polling interval grows with the size and scanning time of the tree.

Watch mode atomically replaces files it generates during the session and preserves files another
conversion replaced in the meantime. Pass `--overwrite` to replace existing outputs explicitly.
With `--json`, each conversion cycle emits one JSON
report on its own line. Stop the watcher with Ctrl-C or
SIGTERM. Its exit code is 1 if any conversion failed during the session.

## Inspect and control jobs

```text
markweave jobs list --offset 0 --limit 50
markweave jobs show JOB_ID
markweave --timeout 300 jobs wait JOB_ID --poll-interval 2
markweave jobs cancel JOB_ID
```

Lists are owner-scoped and bounded to 100 entries per request. `jobs wait` requires the global
positive finite `--timeout`, bounds each HTTP request by the remaining deadline, and polls no more
frequently than its positive `--poll-interval`. It succeeds only for `succeeded`; safe failed,
cancelled, expired, authorization, quota, capacity, and service errors retain their stable message
and correlation identifier.

## Download results and manifests

```text
markweave jobs download JOB_ID ./result.docx
markweave jobs manifest JOB_ID ./traceability.json
```

The destination parent must be a real directory. Downloads stream into a private temporary file,
flush it, and publish it atomically. A partial or interrupted transfer is removed. Existing paths
are refused by default; `--overwrite` may atomically replace only an existing regular file and
never follows a symlink. The result extension remains the operator's explicit destination choice.

Manifest downloads are available for successful PDF and combined jobs. DOCX-only, failed,
cancelled, unavailable, and expired jobs retain the server's safe error contract. Human output
never prints the destination or source name; JSON output reports only job, byte-count, result type,
status, and a validated correlation identifier when the response provides one.

## Confirm a larger input

The CLI prompts on a terminal when an upload or uncompressed ZIP exceeds the standard
limit. In a script, pass `--allow-large-archive` to confirm in advance. Hard ceilings still
apply. `markweave jobs show` and `markweave jobs wait` display conversion warnings, including
image resizing and skipped Mermaid diagrams, on standard error or in the `warnings` field
with `--json`. Pass `--strict` to `markweave convert` to fail on input warnings in both
local and remote conversions.

## Convert locally without a server

`markweave convert SOURCE --local` converts your own local file on this host without the HTTP API,
an account, persistence, or ClamAV (product decision D1). It runs the same input validation,
archive, image, Mermaid, Pandoc, LibreOffice, and editable PowerPoint presentation adapters as the
service (decision D22 for PPTX), with the same `MARKWEAVE_*` limits, inside the same per-engine
network isolation. Without `--local`, `convert` keeps its HTTP-only submission behavior; remote
options such as `--output`, `--profile`, `--template-id`, and `--idempotency-key` are refused in
local mode, and local options are refused without `--local`. `--presentation-dialect` and
`--slide-level` work in both modes. Abbreviations accepted before local mode keep their remote meaning: a prefix
shared with a remote option, such as `--out` or `--r`, still selects `--output` or `--retries`, so
spell local options in full.

Local mode is meant for trusted input you own. It does not scan for malware.

### Run it on a Linux host

The engine launcher requires a Linux kernel and a runtime policy that lets it create private
user and network namespaces and apply a seccomp filter. Use the
[bundled image](#run-it-with-the-bundled-engines) in a Linux/AMD64 Podman environment on macOS.
On a suitable Linux host, install `markweave[server]` and the required engines. Load the
[local conversion settings](#configuration) and create the output directory before running a
host command.

```text
markweave convert doc.md --local --to docx,pdf --template template.docx -o out/
markweave --timeout 300 convert bundle.zip --local --to pdf --require-pinned -o out/
markweave --json convert doc.md --local --overwrite -o out/
markweave convert deck.md --local --to pptx --template brand.pptx --slide-level 2 -o out/
```

### Run it with the bundled engines

The final image is the documented way to run local mode with the approved engines. Mount the
directory containing your files under `/work`, pass the example settings, and keep the hardened
runtime options of the [container deployment guide](container-deployment.md), including the
reviewed Chromium seccomp profile. With rootless Podman, `--userns=keep-id` keeps the outputs owned
by your user:

```bash
podman run --rm --userns=keep-id --user "$(id -u):0" \
  --read-only --cap-drop=all --security-opt=no-new-privileges \
  --security-opt=seccomp=toolchain/document-engines/chrome-seccomp.json \
  --network=none --memory=1g --pids-limit=256 \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777 \
  --tmpfs /work:rw,nosuid,nodev,size=256m,mode=0770 --shm-size=256m \
  --env-file examples/local-conversion.env \
  --volume "$PWD:/work/documents:Z" \
  ghcr.io/guillaume-lombardo/md-converter:VERSION@sha256:DIGEST \
  convert /work/documents/doc.md --local --to docx,pdf \
  --template /work/documents/template.docx --require-pinned -o /work/documents/out
```

Replace the image placeholder with the immutable published reference of a release that includes
local mode, as pinned in the quickstart Compose file. The output directory must already exist.

### Configuration

Local mode uses the service's `MARKWEAVE_*` conversion, engine, and template variables with the
same names and constraints. Starting in 0.8.0, the presence of a former `MD_CONVERTER_*` alias
fails configuration loading and reports its canonical replacement. The repository provides
[`examples/local-conversion.env`](../examples/local-conversion.env) with the quickstart evaluation
values from `compose.yaml`, including a 50-page PDF limit. Size these limits separately for
production workloads.

```bash
set -a; . examples/local-conversion.env; set +a
export MARKWEAVE_CONVERSION_FONT_MANIFEST_PATH="$PWD/toolchain/document-engines/fonts/manifest.json"
```

The example file sets the final image's engine paths and font manifest. On a Linux host, adjust
`MARKWEAVE_TEMPLATE_PANDOC_EXECUTABLE`, `MARKWEAVE_TEMPLATE_LIBREOFFICE_EXECUTABLE`,
`MARKWEAVE_CONVERSION_MERMAID_EXECUTABLE`, and `MARKWEAVE_CONVERSION_CHROMIUM_EXECUTABLE` as
needed. `MARKWEAVE_CONVERSION_FONT_MANIFEST_PATH` is required only for PDF output, whose
traceability records its digest. A missing, invalid, conflicting, or removed variable fails with
`local_configuration_invalid` and names the variables, never their values.

### Inputs, outputs, and templates

`SOURCE` is a `.md`, `.markdown`, `.mkd`, or `.zip` file in the [approved layout](archive-images.md). The local
file is read without following a final symbolic link, must be a non-empty regular file, and is
bounded by `MARKWEAVE_CONVERSION_UPLOAD_MAX_BYTES` by default. Local mode also honors
`--allow-large-archive` and the configured hard ceilings. For a single local conversion without
`--batch` or `--watch`, package Markdown and its local images together as a ZIP archive.
`--template` accepts a reference document bounded by `MARKWEAVE_TEMPLATE_MAX_ARCHIVE_BYTES`; it
passes the same static package, active-content, relationship, style or layout, and approved-font
checks as template activation. A Word `.docx` template styles the `docx`, `pdf`, `html`, and `odt`
outputs. A PowerPoint `.pptx` template styles `--to pptx` and is accepted only when PPTX is the
only requested output. A Word template with PPTX output, or a PowerPoint template with a document
output, fails with `template_type_invalid` before any engine runs; convert presentations and
documents in separate runs when each needs its own template. Without `--template`, Pandoc's
default reference document is used.

`--to` takes a comma-separated list of `docx`, `pdf`, `html`, `odt`, and `pptx` and defaults to
`docx`. Outputs are named after the source stem, for example `doc.docx`, `doc.pdf`, `doc.html`,
`doc.odt`, `doc.pptx`, and `doc.traceability.json`, in the
existing real directory given by `-o`/`--output-dir` (default: the current directory). Outputs are
published as one set with owner-only `0600` permissions: every file is first written to a private
temporary file in that directory and synchronized, and only then are the names published. Existing
outputs are refused before conversion starts, and a name created concurrently is never replaced.
`--overwrite` replaces only existing regular files and keeps each original until the whole set is
published. A failure, the global timeout, or cancellation while files are written or published
restores the previous set (or removes the new files) and reports the failure; a signal that arrives
after the directory is synchronized no longer withdraws the result. Publications into the same
output directory are serialized with an exclusive lock on that directory: a second run waits, still
honoring cancellation and `--timeout`, for at most the global timeout or, without one,
`MARKWEAVE_TEMPLATE_ENGINE_TIMEOUT_SECONDS`, and then fails with `output_busy`. A rollback only
touches names that still hold this run's files. If another process changed one meanwhile, that file
is kept, the original stays in a hidden `.markweave-local-*.previous` file, and the command fails with
`output_conflict`; if an original cannot be restored, it fails with `output_rollback_failed` and keeps
the same copy. The output directory's file system must support `flock` on directories. There is no
unlocked fallback: where it is unavailable, for example on some network mounts, publication fails
with `output_write_failed` before any file is written or published.

### Editable presentations (PPTX)

`--to pptx` builds an editable PowerPoint deck through the service's presentation pipeline
([PowerPoint presentations](powerpoint.md)): the same validation, documented Marp subset, slide
planning, speaker notes, D17 limits, Mermaid rules (D20), raw HTML policy (D3), and link and image
rules (D18) as a `--output pptx` job. It works alone, with document outputs such as
`--to docx,pdf,pptx`, and in `--batch` and `--watch` mode.

- `--slide-level N` (1 to 6, default 2) starts a slide at each heading of that level when the
  source has no explicit `---` slide breaks. Explicit breaks, including Marp separators and
  `.page-break` divs, take precedence.
- `--presentation-dialect auto|markdown|marp` (default `auto`) selects how Marp front matter,
  directives, and HTML comments are read. With Marp, comments become speaker notes; `::: notes`
  divs work in every dialect.
- Word options (`--toc`, `--toc-depth`, `--number-sections`, `--pdf-profile`) are refused with
  `--to pptx` alone, and presentation options are refused without PPTX output. Both fail with
  status `2`.

Warnings and validation errors carry the content-free category and, when known, the
`line:column` location, for example `[presentation_div at 3:1] Unsupported fenced div was
unwrapped. Its content was kept.` They appear on standard error, or in the JSON `warnings` list
and `error.message`. Every PPTX run also reports the `slide_layout` reminder, because layout
overflow is not measured automatically.

### Engines, approved pins, and traceability

Pandoc is always required, LibreOffice only for PDF or ODT, and Mermaid CLI with Chromium only when the
document contains a Mermaid diagram. Before converting, local mode runs `ENGINE --version` with
fixed arguments inside the engine isolation. A missing or unusable required engine fails with
`engine_missing`. A version that differs from the approved pin, or cannot be determined, produces a
warning on standard error (or in the JSON `warnings` list) and is recorded in the traceability
manifest. `--require-pinned` turns that warning into an `engine_version_unpinned` failure before
any document engine runs.

The approved pins are the qualified component versions the service records for every job
(`COMPONENT_VERSIONS`): Pandoc 3.10.2, LibreOffice 26.2.5.2, Mermaid CLI 12.2.0, and Chromium
151.0.7922.173. The final image ships exactly these engines, so `--require-pinned` accepts every
supported document there, including documents with Mermaid diagrams.

`doc.traceability.json` is canonical JSON without paths, timestamps, or document content. It
records the application and conversion-contract versions, the Pandoc reader, the source kind, size,
and SHA-256 digest, the template mode, kind (`docx` or `pptx`), and digest, each required
engine's approved and actual version and status, whether every engine matched its pin, the
requested outputs with sizes and digests, and, for PDF, the service's PDF traceability manifest
including page sizes and the font manifest digest. For PPTX, a `presentation` object records the
resolved dialect, the slide heading level, and whether explicit slide breaks were used.
For PDF/A-2b and tagged requests, the PDF manifest records the requested
`document_options.pdf_profile` and the export check outcome in `pdf_profile_applied`.

Reproducibility depends on the engines and fonts actually used. On a host, engine versions,
Fontconfig, and installed fonts can differ from the approved toolchain; local mode records engine
versions but cannot verify host fonts, and the font manifest digest identifies the configured
manifest only. Use the final image, preferably with `--require-pinned`, for results that match the
service.

### Timeouts and cancellation

The global `--timeout SECONDS` bounds the whole local conversion, including version checks; each
engine remains bounded by `MARKWEAVE_TEMPLATE_ENGINE_TIMEOUT_SECONDS`. An elapsed global timeout
fails with `conversion_timeout`. `SIGINT` (Ctrl-C) and `SIGTERM`, including `podman stop`, request
cooperative cancellation: the running engine's whole process group is terminated, its private
workspace is removed, and the command fails with `conversion_cancelled`. Expected failures exit with
status `1`; invalid or mixed options exit with status `2`.
