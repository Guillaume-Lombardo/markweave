# Configuration reference

The application has separate backend, frontend, and public-router processes. Frontend and
router origins, host allowlists, TLS key/certificate paths, request limits, and the positive bounded
upstream inactivity timeout (`ROUTER_UPSTREAM_TIMEOUT_MS`) belong to
their process configuration; they do not grant the frontend database, object-store, scanner, or
authentication credentials. Loopback quickstarts remain HTTP and require a matched immutable image
pair when testing an unpublished candidate.

The application reads case-insensitive `MARKWEAVE_*` environment variables and fails startup with a
content-free error when the assembled settings are invalid. "Required" below means there is
deliberately no application default; operators must choose an approved value. Defaults are
implementation defaults, not approval to use them unchanged in production.

## Configuration migration for 0.8.0

Starting in 0.8.0, the presence of a former `MD_CONVERTER_*` alias prevents startup, even if
the variable is empty or the equivalent `MARKWEAVE_*` variable is already defined. The error
lists canonical replacements without showing any values. The public Compose quickstart already
uses canonical names. For external configurations, follow the
[upgrade guide](upgrading.md#configuration-compatibility).

The default cookie names remain `md_converter_session` and `__Host-md_converter_csrf` throughout
0.x. A deployment below `MARKWEAVE_PUBLIC_BASE_PATH` uses `__Secure-md_converter_csrf` instead,
because `__Host-` cookies require `Path=/`. Do not rename them during this environment-prefix migration; a deliberate session/cookie
migration belongs to the 1.0 boundary. The image remains
`ghcr.io/guillaume-lombardo/md-converter` throughout 0.x. Renaming it requires a separate
dual-publication migration.

The container/runtime bind settings are:

| Environment variable | Runtime default | Applies to / handling |
| --- | --- | --- |
| `MARKWEAVE_HOST` | `0.0.0.0` in the image | API and embedded-worker HTTP bind address; restrict exposure in the platform |
| `MARKWEAVE_PORT` | `8080` in the image | API and embedded-worker HTTP listen port; valid Uvicorn integer port required |

They are validated application settings. Service publication and accepted hostnames remain
deployment concerns; binding a socket does not authorize public exposure.

## Identity and HTTP security

| Environment variable | Requirement or default | Applies to / handling |
| --- | --- | --- |
| `MARKWEAVE_INITIAL_ADMIN_USERNAME` | Required, nonblank | Both profiles; secret-adjacent bootstrap input |
| `MARKWEAVE_INITIAL_ADMIN_PASSWORD` | Required, nonblank | Both profiles; Secret, rotate after bootstrap |
| `MARKWEAVE_USER_PROVISIONING_FILE` | Optional path | Both profiles; strict UTF-8 startup CSV mounted as a secret |
| `MARKWEAVE_ARGON2_MEMORY_COST` | `19456`, minimum 8 | Both profiles |
| `MARKWEAVE_ARGON2_TIME_COST` | `2`, minimum 1 | Both profiles |
| `MARKWEAVE_ARGON2_PARALLELISM` | `1`, minimum 1 | Both profiles |
| `MARKWEAVE_SESSION_TOKEN_BYTES` | `32`, minimum 16 | Both profiles |
| `MARKWEAVE_SESSION_IDLE_SECONDS` | Deprecated 0.x compatibility input | Accepted with a startup warning; persisted administrator policy is authoritative |
| `MARKWEAVE_SESSION_ABSOLUTE_SECONDS` | `28800`, positive | Both profiles; operator hard ceiling for every role policy |
| `MARKWEAVE_SESSION_COOKIE_NAME` | `md_converter_session`, nonblank | Both profiles |
| `MARKWEAVE_API_TOKENS_ENABLED` | `true` | Operator ceiling for API token issuance and authentication. The persisted administrator policy can also disable both. |
| `MARKWEAVE_API_TOKEN_MAX_LIFETIME_DAYS` | `365`, 1–365 | Maximum at issuance for both profiles. The default lifetime and administrator scope are each limited to 90 days. |
| `MARKWEAVE_API_TOKEN_REQUESTS_PER_MINUTE` | `120`, positive | Shared per-token request limit for both profiles. |
| `MARKWEAVE_PUBLIC_ORIGIN` | Optional | Both profiles; exact HTTP(S) scheme, host, optional port only |
| `MARKWEAVE_PUBLIC_BASE_PATH` | Empty, which serves the root | Both profiles, the frontend, and the router; a path prefix such as `/markweave`. See [Serving under a path prefix](container-deployment.md#serving-under-a-path-prefix). |
| `MARKWEAVE_INSECURE_EVALUATION_MODE` | `false` | Both profiles; explicit loopback-only test exception |
| `MARKWEAVE_LOCAL_LOGIN` | `all` or `admins`; defaults to `all` | In `admins` mode, restrict local-only accounts to administrators, including use of existing sessions and API tokens. |
| `MARKWEAVE_OIDC_ISSUER` | Optional exact issuer URL | Enables SSO. Requires the client credentials and an explicit public origin. |
| `MARKWEAVE_OIDC_CLIENT_ID` | Required with OIDC | Confidential client ID registered with the identity provider. |
| `MARKWEAVE_OIDC_CLIENT_SECRET` | Required with OIDC | Write-only client secret used for `client_secret_basic`. |
| `MARKWEAVE_OIDC_SCOPES` | `["openid","profile","email"]` | JSON array of case-sensitive scopes. Must include `openid`. |
| `MARKWEAVE_OIDC_GROUP_CLAIM` | `groups` | Claim containing an array of group strings. |
| `MARKWEAVE_OIDC_ADMIN_GROUPS` | `[]` | JSON array of exact group values that grant the administrator role. |
| `MARKWEAVE_OIDC_ALLOWED_GROUPS` | `[]` | JSON array of exact group values admitted at sign-in. |
| `MARKWEAVE_OIDC_ALLOWED_EMAIL_DOMAINS` | `[]` | JSON array of case-insensitive domains admitted through verified email claims. |
| `MARKWEAVE_OIDC_ALLOW_OPEN_ADMISSION` | `false` | Explicitly allow any verified identity from a private issuer when both admission lists are empty. Known shared issuers require a restriction. |
| `MARKWEAVE_OIDC_TOKEN_INACTIVITY_DAYS` | `90`; `0` disables suspension | Time since the owner's last SSO sign-in before their API tokens are suspended. |

`MARKWEAVE_PUBLIC_ORIGIN` is authoritative for Origin checks behind a TLS-terminating proxy.
Paths, queries, fragments, and user information are rejected. Forwarded headers remain untrusted.
When it is unset, the direct ASGI request base URL is authoritative.
Setting `MARKWEAVE_INSECURE_EVALUATION_MODE=true` disables both this protection and upload
malware scanning. That exception exists only for the loopback-bound
`quickstart-simple.sh up --insecure` SSH-tunnel workflow. It must remain `false` in production and
in every network-accessible deployment.

`MARKWEAVE_USER_PROVISIONING_FILE` is applied after migration and initial-administrator
bootstrap but before requests are served. See [local authentication](authentication.md) for the
exact CSV contract, replacement behavior, concurrent-start serialization, and plaintext-secret
handling requirements.

Role-specific idle durations are application data, not deployment configuration. With no persisted
override they are 30 minutes for standard users and 15 minutes for administrators. Administrators
replace the pair through the versioned FastAPI policy endpoint within its documented bounds. The
absolute lifetime can be shorter than the stored default, but an administrator update is rejected
if either proposed duration exceeds it. Existing sessions remain capped by the absolute lifetime. Preserve the policy
row and its immutable audits in database backup, restore, and rollback procedures.

## Conversion and engine limits

| Environment variable | Requirement | Applies to / constraint |
| --- | --- | --- |
| `MARKWEAVE_CONVERSION_UPLOAD_MAX_BYTES` | Required positive integer | Standard forward upload limit |
| `MARKWEAVE_CONVERSION_UPLOAD_HARD_MAX_BYTES` | Optional, defaults to four times the standard upload limit | Absolute forward upload ceiling, at least the standard limit |
| `MARKWEAVE_CONVERSION_REQUEST_MAX_BYTES` | Required positive integer | Must exceed the standard upload limit. The difference is the multipart overhead added to the effective hard upload ceiling |
| `MARKWEAVE_CONVERSION_UPLOAD_MAX_IN_FLIGHT` | Positive integer, defaults to 4 | Shared forward-upload slots per API process, from authenticated multipart reading through response cleanup |
| `MARKWEAVE_PRESENTATION_PREVIEW_MAX_PROCESSES` | Integer from 1 to 64, defaults to 1 | Presentation previews parsed at once per API process. Each preview runs in its own short-lived process outside the API process. Further previews wait while they hold a forward-upload slot |
| `MARKWEAVE_PRESENTATION_PREVIEW_MAX_PER_USER` | Positive integer, defaults to 1 | Presentation previews one user may have in flight per API process. Further previews from that user receive HTTP 429 with `Retry-After` |
| `MARKWEAVE_PRESENTATION_PREVIEW_TIMEOUT_SECONDS` | Positive finite number, defaults to 120 | Deadline for the wait for a preview process and the preview itself. The process is killed and the API returns HTTP 503 with `Retry-After` |
| `MARKWEAVE_PRESENTATION_PREVIEW_MEMORY_LIMIT_BYTES` | Integer of at least 268435456, defaults to 1073741824 | Address-space cap for each preview process. A preview that reaches it receives HTTP 422. Keep it below the API container's free memory |
| `MARKWEAVE_CONVERSION_UPLOAD_BODY_TIMEOUT_SECONDS` | Positive finite number, defaults to 120 | Total time allowed to receive the authenticated forward-upload body once it has a slot |
| `MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS` | Integer from 1 to 65,536, defaults to 256 | Per-line visit cap and total work allowance per Markdown parse on the paths below |
| `MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS` | Positive finite number, defaults to 3 | Cumulative CPU time allowed for blockquote lookahead per operation on the paths below |
| `MARKWEAVE_CONVERSION_MAX_DECOMPRESSED_BYTES` | Required positive integer | Standard uncompressed archive total and absolute limit for each ZIP member |
| `MARKWEAVE_CONVERSION_HARD_MAX_DECOMPRESSED_BYTES` | Optional, defaults to four times the standard total | Absolute uncompressed archive total, at least the standard limit |
| `MARKWEAVE_CONVERSION_PANDOC_HEAP_MAX_BYTES` | Optional integer, at least 128 MiB | Pandoc heap cap (`+RTS -M`) for document writers. Workers default to half the memory budget, clamped between 256 MiB and 640 MiB (384 MiB at the default 768 MiB budget). A configured value is lowered to the budget minus 256 MiB. Local conversion defaults to 1 GiB |
| `MARKWEAVE_CONVERSION_CITATION_AST_MAX_BYTES` | Optional positive integer, defaults to 32 MiB | Pandoc JSON size for citation rendering. Values above 32 MiB are capped at 32 MiB. The general AST limit and, for workers, one forty-eighth of the memory budget also apply. The loaded Python AST can use about 16 times the JSON size |
| `MARKWEAVE_CONVERSION_LARGE_ARCHIVE_OVERRIDE` | Boolean, defaults to `true` | Set to `false` to use the standard limits as the hard ceilings |
| `MARKWEAVE_CONVERSION_MAX_FILES` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_MAX_IMAGES` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_MAX_DIAGRAMS` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_MAX_COMPRESSION_RATIO` | Required finite number, at least 1 | Both |
| `MARKWEAVE_CONVERSION_IMAGE_MAX_SOURCE_BYTES` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_IMAGE_MAX_WIDTH_PIXELS` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_IMAGE_MAX_HEIGHT_PIXELS` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_IMAGE_MAX_PIXELS` | Required positive integer | Forward output area. Also the strict area limit for SVG |
| `MARKWEAVE_CONVERSION_IMAGE_OVERSIZE_POLICY` | `resize` (default) or `reject` | Forward conversion only. The hard raster decoding ceiling applies in either mode |
| `MARKWEAVE_CONVERSION_HTML_POLICY` | `sanitize` (default) or `reject` | Apply the [HTML policy](pandoc-docx.md#html-in-markdown) to forward conversions |
| `MARKWEAVE_CONVERSION_IMAGE_DECODE_MAX_PIXELS` | Positive integer, defaults to 32,000,000 | Hard forward raster limit checked before decoding. Pillow's own ceiling also applies |
| `MARKWEAVE_CONVERSION_IMAGE_MAX_SVG_ELEMENTS` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_IMAGE_MAX_SVG_DEPTH` | Required integer from 1 to 64 | Both |
| `MARKWEAVE_CONVERSION_MERMAID_MAX_SOURCE_BYTES` | Required positive integer | Both; per diagram |
| `MARKWEAVE_CONVERSION_MERMAID_MAX_TOTAL_SOURCE_BYTES` | Required positive integer | Both; at least per-diagram source limit |
| `MARKWEAVE_CONVERSION_MERMAID_MAX_OUTPUT_BYTES` | Required positive integer | Both; per diagram |
| `MARKWEAVE_CONVERSION_MERMAID_MAX_TOTAL_OUTPUT_BYTES` | Required positive integer | Both; at least per-diagram output limit |
| `MARKWEAVE_CONVERSION_MERMAID_MAX_WIDTH_PIXELS` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_MERMAID_MAX_HEIGHT_PIXELS` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_MERMAID_EXECUTABLE` | Required nonblank path/name | Worker modes; locked local executable |
| `MARKWEAVE_CONVERSION_CHROMIUM_EXECUTABLE` | Required nonblank path/name | Worker modes; locked local executable |
| `MARKWEAVE_CONVERSION_PDF_CANCELLATION_POLL_SECONDS` | Required positive finite number | Worker modes |
| `MARKWEAVE_CONVERSION_PDF_MAX_BYTES` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_HTML_MAX_BYTES` | Optional positive integer, defaults to `MARKWEAVE_CONVERSION_PDF_MAX_BYTES` | Both; self-contained HTML output, including its embedded images. ODT output uses the DOCX limits derived from `MARKWEAVE_CONVERSION_MAX_DECOMPRESSED_BYTES` |
| `MARKWEAVE_CONVERSION_PDF_MAX_DECODED_STREAM_BYTES` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_PDF_MAX_PAGES` | Required positive integer | Both profiles and local CLI. Compose quickstarts and the bundled local example set 50 |
| `MARKWEAVE_CONVERSION_PDF_MAX_OBJECTS` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_PDF_MAX_OBJECT_DEPTH` | Required positive integer | Both |
| `MARKWEAVE_CONVERSION_FONT_MANIFEST_PATH` | Required path | Both; image's locked font manifest |
| `MARKWEAVE_CONVERSION_RETRY_AFTER_SECONDS` | Required positive integer | API responses in both profiles |

Each parse counts visits to its own physical lines and sets a weighted work allowance from
the length of its source. The parser charges each line once per blockquote scan, accounting
for both line length and a fixed cost per visit. A minimum work allowance lets small
documents finish quickly even when some lines are revisited often. A configured visit limit
below the default applies from the first scan. Raise
`MARKWEAVE_CONVERSION_BLOCKQUOTE_MAX_LINE_VISITS` above 256 to increase both
the per-line cap and the total work allowance proportionally. For example, 512 doubles both
relative to the defaults.

A cooperative deadline uses the CPU time of the parsing thread. It counts blockquote
lookahead and bookkeeping, pauses while ordinary rules tokenize the quoted body, and
counts nested blockquote scans. Each scan checks the remaining budget, and a scan that
consumes the range it examined returns its CPU time to the budget. The budget is shared
across the Markdown parses of one forward request (including presentation previews), worker
job, local conversion, `markweave validate` invocation, or CLI packaging operation for one
Markdown source before remote upload. When packaging discovers both images and a bibliography,
both scans use the same CPU budget. Set the CLI's limits in the environment where `markweave`
runs. Raise `MARKWEAVE_CONVERSION_BLOCKQUOTE_TIMEOUT_SECONDS` for more CPU time. The work allowance is
controlled separately by the visit setting. Documents that exhaust both budgets need both
settings raised.
Other callers use the defaults per parse. Exhausting either budget returns a
`markdown_blockquote_complexity` diagnostic. Split the surrounding quotation into
separate blocks or simplify its nesting. These limits also apply to confirmed large
archives. Set the same values in the API and workers when deploying the distributed profile.

Every Pandoc process runs with a GHC heap cap (`+RTS -M… -RTS --RTS`). Document writers (DOCX,
HTML, ODT, and PPTX) use the writer cap:

- By default, workers use half of `MARKWEAVE_WORKER_MEMORY_BUDGET_BYTES`, clamped between 256 MiB
  and 640 MiB: 384 MiB at the default 768 MiB budget.
- `MARKWEAVE_CONVERSION_PANDOC_HEAP_MAX_BYTES` sets the writer cap explicitly. It is lowered to
  the budget minus 256 MiB (at least 128 MiB), so the Python processes keep room inside a
  container whose memory limit equals the budget.
- Local conversion uses 1 GiB unless the variable is set.

The Markdown read and citation processing caps are fixed at 384 MiB in the service and 512 MiB
locally. They are only lowered to the writer cap, never raised by it. Bibliography and template
probes use 128 MiB. A process that reaches its cap stops at once, and the job fails with
`pandoc_failure` and the `memory_limit` detail instead of being retried. To convert larger
documents, raise the worker memory budget and the container memory limit together.

The GHC runtime keeps some memory outside the capped heap: a capped Pandoc process uses 8 to 11
percent more resident memory than its `-M` value. The 256 MiB reserve covers this overhead and the
API or worker Python processes.

With Pandoc 3.10.2, a dense 1 MB Markdown document (the default standard upload limit) needs
at most about 160 MiB to read. Uncapped, its writers use about 330 MiB (DOCX) to 470 MiB (ODT),
but under the 384 MiB default cap the runtime collects more often and the ODT writer peaks at
about 345 MiB, so it converts at the default caps. A dense 4 MiB document at the default hard
ceiling reads within 384 MiB, but its DOCX or ODT writer needs about 1.4 GiB; it now fails with
`memory_limit` instead of meeting the container memory limit.

Validation also limits how much note text Pandoc copies for repeated footnote references. The
source plus one extra copy of a note body for each additional reference to a defined footnote
must fit within the larger of the effective hard upload and hard decompressed limits. Every
reference counts, including one inside inline code or a code block, because the line-based
scanner cannot see every block boundary Pandoc applies. A document over this budget fails
validation with the `footnote_expansion` category. This budget stops reader-side expansion only:
writers need far more memory than the expanded text (about 7 MB of copied note text needs more
than 1 GiB to write as DOCX), so the heap cap is what bounds writer memory.

Footnote references inside footnote definitions are kept as text with a `footnote_nested`
warning, because Pandoc would otherwise expand them without bound. The scanner over-matches on
purpose: a reference to a defined footnote inside inline code or a code block within a
definition also gets a visible backslash. Pandoc parses YAML metadata strings as Markdown with
their own footnotes, so a metadata string whose footnote references another footnote fails
validation with the `footnote_metadata` category.

For quote-heavy documents that hit the work bound, try 1,024 visits and test up to 4,096 for
documents that need more work. Measure the presentation preview as well as document validation.
Preview can spend several times as much CPU because it parses the document in multiple stages.
If the worker or document engine reaches its own deadline, size `MARKWEAVE_JOB_MAX_DURATION_SECONDS`
and `MARKWEAVE_TEMPLATE_ENGINE_TIMEOUT_SECONDS` for the expected conversion time as well.

### Presentation preview processes

`POST /api/v1/presentation-plan` parses Markdown, which is CPU-bound Python. The API therefore
starts one short-lived process per preview and never parses the source on an API thread. The
process gets the source, the preview options, and the limits above, but no settings or
credentials, and exits after one preview, returning its memory. The API process only receives
the upload and waits for the result, so a large or concurrent preview no longer delays
unrelated API requests by holding the Python interpreter lock. Measured on a shared four-core
machine, an unrelated authenticated request stayed under 0.1 s while four 1 MB previews ran,
compared with up to 1.2 s when previews ran on API threads. Integration tests enforce a
2-second bound.

`MARKWEAVE_PRESENTATION_PREVIEW_MAX_PROCESSES` bounds how many previews run at once. The default of
one keeps preview CPU and memory to one process next to the API: a 4 MB Markdown preview peaks
at about 460 MB, and starting a process adds about 0.25 s to each preview. Raise the value only
when the container has spare CPU and memory for each additional preview. Waiting previews hold a
forward-upload slot, so `MARKWEAVE_CONVERSION_UPLOAD_MAX_IN_FLIGHT` bounds the queue. The upload
body deadline does not cover this wait.

`MARKWEAVE_PRESENTATION_PREVIEW_MAX_PER_USER` bounds the previews one user may have in flight,
from the malware scan of the upload to the end of the preview. A request over the cap is
refused at once with HTTP 429, `PRESENTATION_PREVIEW_USER_LIMIT_EXCEEDED`, and `Retry-After`, so
one user cannot fill the queue that every user shares. An earlier preview that the user abandoned
can hold the slot briefly while the API process stops it. The web client therefore retries a
preview refused with this code at most twice, so a retry can still succeed within those two
attempts. Before each retry it waits at least `Retry-After`, plus a random delay of up to the
same length so several tabs do not resend their uploads at the same moment. All the waits for one
preview share a budget of 5 seconds. When the next `Retry-After` does not fit in what is left of
the budget, the client stops retrying and shows the refusal; it never resumes early. The retry cap applies to each page controller: two open tabs each retry up to twice, and
each tab's upload still counts against the forward-upload slots until the API refuses it. A new
preview, a change of source or options, or leaving the page cancels a pending retry.

`MARKWEAVE_PRESENTATION_PREVIEW_TIMEOUT_SECONDS` is one deadline for the wait for a process and the
preview itself. The default of 120 seconds leaves wide margin for a 4 MB preview, which took
about 10 seconds on a shared four-core machine. A preview that reaches the deadline has its
process killed, and the API returns HTTP 503 with `PRESENTATION_PREVIEW_UNAVAILABLE` and
`Retry-After`. The same response reports a process that stops, crashes, cannot start, returns
output the API cannot read, or receives a `SIGKILL` that the API did not send. The API also kills
the process when the client disconnects or the request is cancelled. At shutdown, Uvicorn lets
in-flight requests finish, so this deadline also bounds how long a preview can delay shutdown.

The API reads at most `1 MiB + 8 × S` bytes of outline from a preview process. For a Markdown
upload, `S` is the upload size. For a ZIP archive, `S` is `max(ZIP size, Markdown entry cap)`,
where the Markdown entry cap is the archive's limit for its Markdown entry at the request's
confirmation level. A small, highly compressible archive can therefore return as large an outline
as a direct Markdown upload of the same confirmed size, and never more. The archive entry, ratio,
member, total, and decompressed-read limits still apply before planning. A larger outline fails
with HTTP 422, because the same source would fail again.

`MARKWEAVE_PRESENTATION_PREVIEW_MEMORY_LIMIT_BYTES` caps the address space (`RLIMIT_AS`) of each
preview process. The default of 1 GiB is more than twice the peak of a 4 MB preview. A preview
that reaches the cap fails with HTTP 422 and a content-free message that asks the user to split or
shrink the document, or an administrator to raise this setting. Each preview process also tries
to raise its out-of-memory score to the maximum, so that if the container still runs out of
memory, the kernel prefers to kill the preview rather than the API process. This is a preference,
not a guarantee: the preview continues if the runtime refuses the score change, and a runtime
that sets `memory.oom.group` stops the whole container, as described below.

The address-space cap and the container's memory limit count different things. `RLIMIT_AS` counts
the virtual address space that one preview process reserves, including memory it never touches.
The cgroup limit counts the memory that every process in the container actually uses, plus page
cache and kernel memory charged to the container. Neither limit is guaranteed to trigger first.
A preview can reach `RLIMIT_AS` through address space it reserves but never touches while the
container still has room, or the container can run short first because other processes use
memory at the same time. When the container reaches its limit, the kernel first tries to reclaim
memory, such as page cache. Only if that fails does it kill a process with `SIGKILL`, usually the
preview when its score was raised. The API cannot tell that kill from a kill sent by an operator, so it logs the `killed`
preview failure and answers with the retryable HTTP 503 and `Retry-After`. A preview stopped by a
temporary memory peak may succeed on retry.

To make the configured cap the more likely limit, keep it below the memory the container has left
for previews. Reserve memory for the API process, and in the standalone profile for the embedded
worker and the document engines, plus `MARKWEAVE_PRESENTATION_PREVIEW_MAX_PROCESSES` times the
cap. `compose.yaml` limits the standalone container to 1 GiB, which the default 1 GiB cap leaves
no room under: under load, the container limit can be reached before the cap. About 640 MiB
(`671088640`) for one preview process in a 1 GiB container is an example, not a measured
recommendation: validate it under your own peak load, with the worker, the engines, and any
concurrent previews running, before you rely on it, or raise the container limit instead. In the distributed profile, keep
the cap, times the process count, below each API replica's memory limit minus the API's own use.
If the runtime sets cgroup v2 `memory.oom.group`, as Kubernetes 1.28 and later do by default, an
out-of-memory kill stops the whole container, whatever the preview's score, so leave this margin
there as well.

These limits apply per API process. With several API replicas, multiply them by the number of
replicas when you size CPU and memory.

PDF export profiles are selected on the job or inherited from a Word template. Both profiles
use the existing LibreOffice executable, deadline, and PDF validation limits. The published image
uses the bundled fonts and LibreOffice. The separately pinned veraPDF image runs in CI to validate
the PDF/A-2b fixture.

## Reverse-conversion admission

| Environment variable | Requirement | Applies to / constraint |
| --- | --- | --- |
| `MARKWEAVE_REVERSION_UPLOAD_MAX_BYTES` | Optional positive integer; no default | Both profiles; authoritative maximum exposed by the authenticated capabilities endpoint |
| `MARKWEAVE_REVERSION_REQUEST_MAX_BYTES` | Optional positive integer; no default | Both profiles; bounds the complete multipart request before parsing |
| `MARKWEAVE_REVERSION_RETRY_AFTER_SECONDS` | Optional positive integer; no default | Both profiles; reverse submission and saturation responses |
| `MARKWEAVE_REVERSION_RESULT_RETENTION_SECONDS` | Optional positive integer; no default | Both profiles; reverse results only |
| `MARKWEAVE_REVERSION_ACTIVE_LIMIT_PER_USER` | Optional positive integer; no default | Both profiles; reverse jobs only |

When any required reverse-lifecycle value is absent, existing forward-conversion deployments
continue to start, but reverse submission and lifecycle operations fail safely with `503`.
Capabilities require only `MARKWEAVE_REVERSION_UPLOAD_MAX_BYTES`, because they describe admission
without enabling persistence. Operators must select measured, reviewed values before enabling the
reverse workflow; Markweave does not infer reverse values from forward-conversion limits. Reverse
and forward jobs share `MARKWEAVE_JOB_GLOBAL_QUEUE_CAPACITY` atomically, while their per-user and
retention settings remain independent.

The authenticated capabilities response is authoritative for the enabled upload maximum and the
fixed supported-format and PDF policies. The web client derives its extension hint, file chooser,
and preflight checks from that response; the server still scans and validates every upload. Missing
capabilities or an unsupported schema version leaves browser submission unavailable. Configure
the same admission contract in both storage profiles and verify the response against server-side
admission before enabling the workflow. Reverse conversion has no OCR or hosted Firecrawl fallback;
scanned or image-only PDF input fails with `needs_ocr`.

Reverse execution is a second optional all-or-none configuration group. Supplying any execution
field requires every common field and exactly one transport profile; no value is copied from the
forward worker and no production default is provided.

| Environment variables | Requirement |
| --- | --- |
| `MARKWEAVE_REVERSION_BROKER_TRANSPORT`, `MARKWEAVE_REVERSION_BROKER_PRINCIPAL_ID`, `MARKWEAVE_REVERSION_BROKER_POLICY_REVISION`, `MARKWEAVE_REVERSION_BROKER_IMAGE_DIGEST`, `MARKWEAVE_REVERSION_BROKER_OPERATION_TIMEOUT_SECONDS` | Required broker identity, immutable image/policy, and bounded operation timeout |
| `MARKWEAVE_REVERSION_CPU_QUOTA_MICROS`, `MARKWEAVE_REVERSION_CPU_PERIOD_MICROS`, `MARKWEAVE_REVERSION_MEMORY_BYTES`, `MARKWEAVE_REVERSION_PID_LIMIT`, `MARKWEAVE_REVERSION_WORKSPACE_BYTES`, `MARKWEAVE_REVERSION_WALL_TIME_MILLIS` | Required positive runtime/kernel ceilings |
| `MARKWEAVE_REVERSION_OUTPUT_MAX_BYTES`, `MARKWEAVE_REVERSION_MARKDOWN_MAX_BYTES`, `MARKWEAVE_REVERSION_PACKAGE_MAX_BYTES` | Required positive result/channel ceilings with Markdown and package bounded by output |
| `MARKWEAVE_REVERSION_IMAGE_MAX_SOURCE_BYTES`, `MARKWEAVE_REVERSION_IMAGE_MAX_WIDTH_PIXELS`, `MARKWEAVE_REVERSION_IMAGE_MAX_HEIGHT_PIXELS`, `MARKWEAVE_REVERSION_IMAGE_MAX_PIXELS`, `MARKWEAVE_REVERSION_IMAGE_MAX_SVG_ELEMENTS`, `MARKWEAVE_REVERSION_IMAGE_MAX_SVG_DEPTH` | Required reverse-only image ceilings |
| `MARKWEAVE_REVERSION_ASSET_MAX_COUNT`, `MARKWEAVE_REVERSION_ASSET_MAX_TOTAL_SOURCE_BYTES`, `MARKWEAVE_REVERSION_ASSET_MAX_TOTAL_OUTPUT_BYTES` | Required reverse-only aggregate asset ceilings |
| `MARKWEAVE_REVERSION_PPTX_MAX_ARCHIVE_ENTRIES`, `MARKWEAVE_REVERSION_PPTX_MAX_MEMBER_BYTES`, `MARKWEAVE_REVERSION_PPTX_MAX_UNCOMPRESSED_BYTES` | Optional positive structured-PPTX archive overrides; when omitted, the reader derives them from the configured reverse input, asset-source, and Markdown byte ceilings |
| `MARKWEAVE_REVERSION_PPTX_MAX_XML_ELEMENTS`, `MARKWEAVE_REVERSION_PPTX_MAX_XML_DEPTH`, `MARKWEAVE_REVERSION_PPTX_MAX_XML_ATTRIBUTES` | Optional positive structured-PPTX XML overrides; depth is capped at 64, while omitted values derive from the configured Markdown ceiling and the reviewed depth ceiling |
| `MARKWEAVE_REVERSION_RUNNING_LIMIT` | Required positive global reverse-running claim cap; it does not replace shared queue admission |
| `MARKWEAVE_REVERSION_WORKER_LEASE_SECONDS`, `MARKWEAVE_REVERSION_WORKER_HEARTBEAT_SECONDS`, `MARKWEAVE_REVERSION_WORKER_MAX_DURATION_SECONDS`, `MARKWEAVE_REVERSION_WORKER_INCOMPLETE_SUBMISSION_SECONDS`, `MARKWEAVE_REVERSION_WORKER_COLLECT_POLL_SECONDS` | Required positive attempt timings; heartbeat is shorter than lease and polling does not exceed heartbeat |
| `MARKWEAVE_REVERSION_WORKER_RECOVERY_LEASE_SECONDS`, `MARKWEAVE_REVERSION_WORKER_RECOVERY_BATCH_SIZE`, `MARKWEAVE_REVERSION_WORKER_RECONCILIATION_ACK_BATCH_SIZE` | Required positive recovery and reconciliation bounds |
| `MARKWEAVE_REVERSION_WORKER_MAX_LEASE_RECOVERIES` | Optional integer from 0 to 1,000, provisional default `3`; reverse lease recoveries allowed after the initial attempt |
| `MARKWEAVE_REVERSION_WORKER_CLEANUP_LEASE_SECONDS`, `MARKWEAVE_REVERSION_WORKER_CLEANUP_INTERVAL_SECONDS`, `MARKWEAVE_REVERSION_WORKER_CLEANUP_BATCH_SIZE`, `MARKWEAVE_REVERSION_WORKER_ERROR_BACKOFF_SECONDS` | Required positive maintenance and retry bounds |

The derived structured-PPTX limits are deterministic: archive entries use at least one entry and
otherwise `REVERSION_UPLOAD_MAX_BYTES / 46`; one member uses the upload ceiling; total
uncompressed bytes use the sum of the upload, total asset-source, and Markdown ceilings; XML
elements and attributes use the Markdown ceiling; and XML depth uses 64. Set an override when
measured workloads require a lower reviewed ceiling. Structured PPTX requests extend the existing
workspace protocol with extraction options and these six limits, so deploy the T83 API/worker,
broker, and attempt image as one synchronized set. Default `anydoc` requests retain the legacy
version-1 wire shape during that update.

For `unix`, also set the absolute `MARKWEAVE_REVERSION_BROKER_SOCKET_PATH`; all mTLS fields must be
absent. For `mtls`, set `MARKWEAVE_REVERSION_BROKER_ENDPOINT_HOST` to a canonical IPv4 address,
`MARKWEAVE_REVERSION_BROKER_ENDPOINT_PORT`, absolute
`MARKWEAVE_REVERSION_BROKER_CA_CERTIFICATE_PATH`,
`MARKWEAVE_REVERSION_BROKER_CERTIFICATE_CHAIN_PATH`, and
`MARKWEAVE_REVERSION_BROKER_PRIVATE_KEY_PATH`, distinct
`MARKWEAVE_REVERSION_BROKER_WORKER_URI_SAN` and
`MARKWEAVE_REVERSION_BROKER_SERVER_URI_SAN`,
`MARKWEAVE_REVERSION_BROKER_SERVER_PRINCIPAL_ID`, and one or two exact
`MARKWEAVE_REVERSION_BROKER_SERVER_LEAF_SHA256` pins; the Unix path must be
absent. Pydantic settings encode the pin tuple as a JSON array in the environment.

The broker is a host-native service with its own owner-only runtime configuration and mTLS material.
See [broker deployment](reverse-broker-deployment.md) for its principal, certificate, readiness,
and image requirements. Worker and broker policy, transport identity, and immutable attempt-image
digest must agree; do not copy forward-conversion limits or use an unpublished image digest. Use only
the exact release manifest for a published three-image set. See the
[reverse qualification evidence](archive/evidence/t73-reverse-conversion-qualification.md) for candidate
history and current validation boundaries.

## Optional Composer connections

Composer model access is disabled by default. Setting `MARKWEAVE_COMPOSER_ENABLED=true` requires
every policy input below. The backend alone reads the credential key and contacts approved model
destinations. Ordinary conversions and their readiness remain independent of this configuration.
An unavailable model endpoint does not remove access to an owner's retained Composer data.
Production operators still set the outer switch and exact destination/address ceiling. The
administrator's durable policy can turn Composer off but cannot expand that ceiling.

| Environment variable | Requirement when Composer is enabled | Handling |
| --- | --- | --- |
| `MARKWEAVE_COMPOSER_ENABLED` | `false` by default | Enables model connections only when the remaining policy is complete |
| `MARKWEAVE_COMPOSER_ADMIN_POLICY_DELEGATED` | `false` by default; supported only by the standalone evaluation profile with empty operator destination and network lists | Explicitly delegates exact destination and address approval to the authenticated administrator; approval starts disabled and empty in the database |
| `MARKWEAVE_COMPOSER_ALLOWED_DESTINATIONS` | Nonempty JSON array of exact `host:port` pairs | HTTPS destinations that operators explicitly approve |
| `MARKWEAVE_COMPOSER_ALLOWED_NETWORKS` | Nonempty JSON array of CIDR networks | Every resolved address must also belong to an approved network |
| `MARKWEAVE_COMPOSER_SECRET_KEY_PATH` | Absolute path | External operator-managed envelope key, absent from the image and database; regular, non-symlink file containing exactly 64 hexadecimal characters for 32 random bytes, with an optional final newline; owner-only `0600` is recommended, and group write/execute or any world permissions are rejected |
| `MARKWEAVE_COMPOSER_UPLOAD_MAX_BYTES` | Positive integer | New Composer source upload ceiling |
| `MARKWEAVE_COMPOSER_HTTP_REQUEST_MAX_BYTES` | Positive integer greater than the upload ceiling | Complete inbound Composer mutation request ceiling before parsing |
| `MARKWEAVE_COMPOSER_MAXIMUM_REQUEST_BYTES` | Positive integer | Complete outbound JSON request ceiling |
| `MARKWEAVE_COMPOSER_MAXIMUM_RESPONSE_BYTES` | Positive integer | Complete inbound JSON response ceiling |
| `MARKWEAVE_COMPOSER_MAXIMUM_MODELS` | Positive integer | Model catalog ceiling |
| `MARKWEAVE_COMPOSER_MAXIMUM_ALLOWED_USERS` | Required positive integer | Operator-selected per-connection instance grant ceiling, also bounding one connection response |
| `MARKWEAVE_COMPOSER_MAXIMUM_MODEL_NAME_LENGTH` | Positive integer | Model identifier ceiling |
| `MARKWEAVE_COMPOSER_MAXIMUM_CREDENTIAL_BYTES` | Positive integer | API key, client identity, and CA input ceiling |
| `MARKWEAVE_COMPOSER_MAXIMUM_OUTPUT_TOKENS` | Positive integer | Model output token ceiling |
| `MARKWEAVE_COMPOSER_MAXIMUM_CONCURRENT_CALLS` | Positive integer | Bounded model call slots |
| `MARKWEAVE_COMPOSER_RETRY_AFTER_SECONDS` | Required positive integer | `Retry-After` for temporary Composer `503` responses, including global model capacity exhaustion |
| `MARKWEAVE_COMPOSER_TIMEOUT_SECONDS` | Positive finite number | Model request timeout |
| `MARKWEAVE_COMPOSER_PENDING_PUBLICATION_STALE_SECONDS` | Positive finite number | Recovery threshold for hidden incomplete sources and revisions |
| `MARKWEAVE_COMPOSER_DRAFT_RETENTION_SECONDS` | Positive integer | Required when Composer is enabled; whole owner draft, source, and linked revision-history cleanup window |

The destination and network lists are separate controls: a DNS name alone never grants access to
an arbitrary resolved address. Composer calls go through the shared pinned transport described in
[Architecture](architecture.md#security-model), which resolves and pins the address on every call
and refuses redirects. Keep the key file in an operator secret mount and include the same
key identity in the backup and restore procedure; database and object backups alone cannot recover
encrypted credentials. Rotate or revoke a connection's credential through Composer's authorized
configuration flow. Never put model keys, private keys, document content, or private citations in
these environment variables or logs.
The Composer-capable standalone simple quickstart opt-in generates a private key once in its separate
`markweave-composer-key` named volume and mounts it read-only. It never replaces a missing key over
an existing key identity or encrypted credential. Preserve that volume with the SQLite/object
backup. The database stores only a nonsecret fingerprint to reject a wrong key before writes;
production and distributed profiles must provide the same original external key to each process.
If the key is unavailable or mismatched, model and credential operations return an unavailable
state while ordinary conversion and authorized retained-draft reads continue. Restore the original
key from the operator's secret manager and restart the API and workers. No browser route returns or
exports it.
Content-free Composer connection audit events use the configured audit-retention window and
bounded cleanup.

## Optional signed webhooks

Job-completion webhooks are disabled by default. Setting `MARKWEAVE_WEBHOOKS_ENABLED=true`
lets owners register endpoints that receive signed, content-free notifications when their
forward conversions succeed, fail, or are cancelled. The API process runs the dispatcher in both
profiles; conversion workers and document engines never reach the network. See the
[webhooks guide](webhooks.md) for the payload, signing, retries, and receiver verification.

| Environment variable | Default and requirement | Handling |
| --- | --- | --- |
| `MARKWEAVE_WEBHOOKS_ENABLED` | `false` | Enables endpoint management, event queueing, and delivery; while it is `false`, no events are recorded for existing endpoints. In the distributed profile, set the webhook variables on API and worker processes alike: workers record events, and only the API reads the key and CA and delivers. Requires `MARKWEAVE_WEBHOOK_SECRET_KEY_PATH`. |
| `MARKWEAVE_WEBHOOK_SECRET_KEY_PATH` | Absolute path, required when enabled | External operator-managed key that seals endpoint URLs and signing secrets, absent from the image and database; regular, non-symlink file containing exactly 64 hexadecimal characters for 32 random bytes, with an optional final newline; owner-only `0600` is recommended, and group write/execute or any world permissions are rejected. Use a key distinct from the Composer key. |
| `MARKWEAVE_WEBHOOK_ALLOWED_PORTS` | JSON array, `[443]` | Destination ports an endpoint URL may use. |
| `MARKWEAVE_WEBHOOK_ALLOWED_HOSTS` | JSON array, empty | Optional allowlist of exact lowercase host names or `*.suffix` patterns. An empty list allows any public host name. IP literals are refused when the list is set. |
| `MARKWEAVE_WEBHOOK_PRIVATE_NETWORKS` | JSON array, empty | Private CIDRs (`10/8`, `172.16/12`, `192.168/16`, `fc00::/7` or narrower) that endpoints may resolve to. Loopback, link-local, metadata, multicast, reserved, shared (`100.64/10`), and other special-purpose ranges can never be listed. |
| `MARKWEAVE_WEBHOOK_HTTP_NETWORKS` | JSON array, empty | Subset of the private networks where plain `http://` endpoints are allowed. Public destinations always require HTTPS. Add `80` or the receivers' ports to `MARKWEAVE_WEBHOOK_ALLOWED_PORTS`; without port `80`, the API logs `webhook_http_port_closed` at startup. When you open private or HTTP networks, also set `MARKWEAVE_WEBHOOK_ALLOWED_HOSTS` so that users can reach only the internal receivers you intend. |
| `MARKWEAVE_WEBHOOK_CA_BUNDLE_PATH` | Optional absolute path | PEM bundle of private CAs trusted in addition to the system store, for HTTPS endpoints on private networks. Limited to 1 MiB. |
| `MARKWEAVE_WEBHOOK_MAX_ENDPOINTS_PER_USER` | `10`, 1–100 | Endpoint limit per owner. |
| `MARKWEAVE_WEBHOOK_DELIVERY_CONCURRENCY` | `2`, 1–32 | Concurrent delivery attempts per API process. |
| `MARKWEAVE_WEBHOOK_POLL_SECONDS` | `1.0`, greater than 0 and at most 60 | Outbox polling interval when no delivery is due. |
| `MARKWEAVE_WEBHOOK_DELIVERY_RETENTION_SECONDS` | `604800` (7 days), at least 1 day | How long finished delivery records stay visible in the delivery history. |

Every attempt resolves the endpoint host again and pins the connection to an address that passes
the policy. A resolved address outside public space and the listed private networks, a redirect,
or an HTTP status other than 408, 429, or 5xx ends the delivery without retry. The endpoint URL,
including its query string, is stored encrypted and never logged; the API shows only its origin.
If the key file is unavailable at startup, the API logs `webhooks_unavailable`, management routes
return `403 WEBHOOKS_DISABLED`, and conversions continue. Deliveries already queued wait and are
discarded after three days. With a different key, endpoints show the destination `unavailable`,
secret rotation returns `503 WEBHOOK_ENDPOINT_UNAVAILABLE`, and deliveries are retried and then
fail as `endpoint_unavailable`; restore the original key and restart.
Include the key file in the backup and restore procedure with the database.

## Jobs, workers, metrics, and retention

| Environment variable | Requirement or default | Applies to / constraint |
| --- | --- | --- |
| `MARKWEAVE_JOB_RESULT_RETENTION_SECONDS` | Required positive integer | Both profiles |
| `MARKWEAVE_JOB_ACTIVE_LIMIT_PER_USER` | Required positive integer | Both profiles |
| `MARKWEAVE_JOB_GLOBAL_QUEUE_CAPACITY` | Required positive integer | Both profiles |
| `MARKWEAVE_JOB_MAX_DURATION_SECONDS` | Required positive finite number | Worker modes |
| `MARKWEAVE_WORKER_MEMORY_BUDGET_BYTES` | Required positive integer | Worker modes and container limit |
| `MARKWEAVE_WORKER_EPHEMERAL_STORAGE_BUDGET_BYTES` | Required positive integer | Worker modes and container limit |
| `MARKWEAVE_WORKER_LEASE_SECONDS` | Required positive finite number | Worker modes |
| `MARKWEAVE_WORKER_MAX_LEASE_RECOVERIES` | Integer from 0 to 1,000, provisional default `3` | Forward worker modes |
| `MARKWEAVE_WORKER_HEARTBEAT_SECONDS` | Required positive finite number | Worker modes; shorter than lease |
| `MARKWEAVE_WORKER_INCOMPLETE_SUBMISSION_SECONDS` | Required positive finite number | Worker modes |
| `MARKWEAVE_WORKER_IDLE_POLL_SECONDS` | Required positive finite number | Worker modes |
| `MARKWEAVE_WORKER_ERROR_BACKOFF_SECONDS` | Required positive finite number | Worker modes |
| `MARKWEAVE_WORKER_CLEANUP_INTERVAL_SECONDS` | Required positive finite number | Worker modes |
| `MARKWEAVE_WORKER_CLEANUP_BATCH_SIZE` | Required positive integer | Worker modes |
| `MARKWEAVE_WORKER_METRICS_BIND_HOST` | `127.0.0.1` | External worker; valid printable ASCII host |
| `MARKWEAVE_WORKER_METRICS_PORT` | `9464` | External worker; 1–65535 |
| `MARKWEAVE_WORKER_METRICS_MAX_CONNECTIONS` | `4` | External worker; 1–64 |
| `MARKWEAVE_WORKER_METRICS_OBSERVATION_LIMIT` | `2` | External worker; no greater than connections |
| `MARKWEAVE_WORKER_METRICS_ACCEPT_QUEUE_SIZE` | `8` | External worker; 1–128 |
| `MARKWEAVE_WORKER_METRICS_REQUEST_TIMEOUT_SECONDS` | `2.0` | External worker; positive finite number |

The API-only distributed process still validates the assembled shared settings at startup. Match
the memory and ephemeral-storage configuration exactly to the worker container limits.
Worker shutdowns and restarts that leave leases to expire count toward the forward recovery cap.
Synchronize the distributed workers' clocks so each worker can compare lease expiry against its
own clock.

## Templates, scanning, and readiness

| Environment variable | Requirement or default | Applies to / constraint |
| --- | --- | --- |
| `MARKWEAVE_TEMPLATE_MAX_ARCHIVE_BYTES` | Required positive integer | Both profiles |
| `MARKWEAVE_TEMPLATE_REQUEST_MAX_BYTES` | Required positive integer | Both; must exceed archive limit |
| `MARKWEAVE_TEMPLATE_METADATA_REQUEST_MAX_BYTES` | Required positive integer | Both |
| `MARKWEAVE_TEMPLATE_MAX_NAME_CHARACTERS` | Required positive integer | Both |
| `MARKWEAVE_TEMPLATE_MAX_DESCRIPTION_CHARACTERS` | Required positive integer | Both |
| `MARKWEAVE_TEMPLATE_MAX_ENTRIES` | Required positive integer | Both |
| `MARKWEAVE_TEMPLATE_MAX_MEMBER_BYTES` | Required positive integer | Both |
| `MARKWEAVE_TEMPLATE_MAX_TOTAL_BYTES` | Required positive integer | Both |
| `MARKWEAVE_TEMPLATE_MAX_COMPRESSION_RATIO` | Required number, at least 1 | Both |
| `MARKWEAVE_TEMPLATE_MAX_XML_ELEMENTS` | Required positive integer | Both |
| `MARKWEAVE_TEMPLATE_MAX_XML_DEPTH` | Required positive integer | Both |
| `MARKWEAVE_TEMPLATE_MAX_XML_ATTRIBUTES` | Required positive integer | Both |
| `MARKWEAVE_TEMPLATE_MAX_DECLARED_FONTS` | Required positive integer | Both |
| `MARKWEAVE_TEMPLATE_MAX_FONT_NAME_CHARACTERS` | Required positive integer | Both |
| `MARKWEAVE_TEMPLATE_PANDOC_EXECUTABLE` | Required nonblank path/name | Both; locked local executable |
| `MARKWEAVE_TEMPLATE_LIBREOFFICE_EXECUTABLE` | Required nonblank path/name | Both; locked local executable |
| `MARKWEAVE_TEMPLATE_ENGINE_TIMEOUT_SECONDS` | Required positive number | Both |
| `MARKWEAVE_TEMPLATE_ENGINE_TERMINATION_GRACE_SECONDS` | Required positive number | Both |
| `MARKWEAVE_TEMPLATE_PENDING_PUBLICATION_STALE_SECONDS` | Required positive finite number | Both |
| `MARKWEAVE_TEMPLATE_VERSION_RETENTION_SECONDS` | `31536000` | Both |
| `MARKWEAVE_TEMPLATE_MIN_RETAINED_VERSIONS` | `10`, minimum 10 | Both |
| `MARKWEAVE_AUDIT_RETENTION_SECONDS` | `31536000` | Both |
| `MARKWEAVE_READINESS_TIMEOUT_SECONDS` | Required positive finite number | API modes in both profiles |
| `MARKWEAVE_DATABASE_CONNECT_TIMEOUT_SECONDS` | `5`, integer of at least 2 | Distributed; bounds each PostgreSQL connection attempt |
| `MARKWEAVE_TEMPLATE_ENGINE_WORKSPACE_ROOT` | Optional path | Both; bounded workspace parent |
| `MARKWEAVE_MALWARE_SCANNING_MODE` | `clamav` | Both; `clamav` or `trusted-upstream` |
| `MARKWEAVE_CLAMAV_HOST` | `127.0.0.1` | Both; set service host explicitly in deployment |
| `MARKWEAVE_CLAMAV_PORT` | `3310` | Both; 1–65535 |
| `MARKWEAVE_CLAMAV_TIMEOUT_SECONDS` | `5.0` | Both; positive finite number |

In the default `clamav` mode, scanner unavailability fails closed. `trusted-upstream` performs no
local malware scan and must be selected only when a proxy scans every upload before forwarding it
and network policy prevents all direct or alternate application access. Startup emits a warning in
that mode because the operator, rather than Markweave, owns and asserts the scanning boundary.
The separate `MARKWEAVE_INSECURE_EVALUATION_MODE=true` exception also bypasses this scanner and
emits an insecure-mode warning; it is limited to the documented loopback SSH-tunnel quickstart.
Credentials or document content must never be placed in these settings.

## Storage profiles and secrets

| Environment variable | Requirement | Applies to / handling |
| --- | --- | --- |
| `MARKWEAVE_STORAGE_PROFILE` | Required: `standalone` or `distributed` | Selects one coherent profile |
| `MARKWEAVE_STANDALONE_DATA_DIRECTORY` | Required for standalone; forbidden for distributed | Persistent SQLite and object root |
| `MARKWEAVE_DISTRIBUTED_DATABASE_URL` | Required for distributed; forbidden for standalone | Secret PostgreSQL URL |
| `MARKWEAVE_S3_BUCKET` | Required for distributed; forbidden for standalone | Bucket name |
| `MARKWEAVE_S3_ENDPOINT_URL` | Optional distributed setting; forbidden for standalone | AWS S3-compatible endpoint |
| `MARKWEAVE_S3_REGION` | Optional distributed setting; forbidden for standalone | AWS region |
| `MARKWEAVE_S3_ACCESS_KEY_ID` | Optional only with secret key; forbidden for standalone | Secret static credential |
| `MARKWEAVE_S3_SECRET_ACCESS_KEY` | Optional only with access key; forbidden for standalone | Secret static credential |

Omitting both static S3 credentials allows an AWS-compatible workload credential provider. Inject
all secrets through the platform's secret mechanism; do not put them in images, ConfigMaps,
manifests, commands, logs, or documentation examples.

See [storage profiles](storage-profiles.md) for data layout and [resource policy](resource-policy.md)
for runtime interactions.

## Related guidance

Apply settings through the [container deployment guide](container-deployment.md), migrate legacy
names with the [upgrade guide](upgrading.md), and protect profile data with the
[recovery guide](recovery.md). Consult the [changelog](../CHANGELOG.md),
[security policy](../SECURITY.md), and [support policy](../SUPPORT.md) before operating a changed
release.
