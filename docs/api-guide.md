# HTTP API guide

The API is served under `/api/v1`. Interactive OpenAPI documentation is available at `/docs` and
the machine-readable schema at `/openapi.json`. Health and Prometheus endpoints are outside the API
prefix: `/health/live`, `/health/ready`, and `/metrics`.

## Authentication, CSRF, and errors

`POST /api/v1/login` creates a local session. Preserve the returned Secure session cookie and CSRF
token. Send that token in the documented CSRF header for every state-changing request, including
logout. `GET /api/v1/session` returns the current principal and `POST /api/v1/logout` ends the
session. Its user representation includes `password_change_required`.

When that flag is true, successful credential verification creates a restricted session. Only
session inspection, logout, and `POST /api/v1/password` are available until the user submits
matching `password` and `confirmation` values with the session CSRF header. Success clears the
requirement, revokes that session, and requires a new login with the new password. Browser clients
use the equivalent `/change-password` page.

Browser form login is also available at `POST /login`. The service is intended for same-origin
HTTPS use. Do not disable TLS, the Secure cookie, Origin validation, or CSRF validation to make an
integration work.

Errors use the stable envelope:

```json
{"error":{"code":"stable_code","message":"human-readable explanation"}}
```

Responses include a correlation identifier. Preserve it in client diagnostics. Never infer
authorization from an HTTP status alone; clients should use both the status and stable error code.

## Scoped API tokens

Send the one-time credential in the `Authorization: Bearer` header. Omit the session cookie and
CSRF header. An invalid Bearer credential or a request that combines Bearer with a session cookie
returns `401`. A valid token with insufficient scope returns `403`. The usual ownership and
visibility checks apply. `GET /api/v1/whoami` reports the authentication method, public token
ID, and effective role and scopes. Any valid token can use it.

The scanner regex is `mwk_[0-9a-f]{32}_[A-Za-z0-9_-]{43}`. The first component is a public lookup
ID. The second component encodes 32 random bytes with unpadded Base64url. The store holds only
its SHA-256 digest and checks it with a constant-time comparison. Protect token creation output,
and exclude Authorization headers and token creation response bodies from proxy and client logs.

| Scope | Authorized operations |
| --- | --- |
| `conversions` | Forward conversion jobs, options, and presentation plan/reference |
| `templates:read` | Template metadata, versions, content, and selection context |
| `templates:write` | Template writes and preferences, plus all template reads |
| `webhooks` | Webhook endpoint management, test pings, delivery history, and redelivery for your own endpoints |
| `admin` | Account listing, creation and activation, audit reads, and administrator privileges on other explicitly scoped operations |

Scopes intersect the owner's current role and account state. An administrator who issues a token
without `admin` uses standard-user permissions with that token. Reverse conversion, Composer,
token management, password and session operations, and the idle policy require cookie sessions.

With a session and the usual CSRF protection for mutations:

- `POST /api/v1/tokens` creates a token from `name`, `scopes`, and optional
  `expires_in_days`. The response contains the credential once and is marked `no-store`.
- `GET /api/v1/tokens` lists your tokens with `offset` and `limit`.
- `DELETE /api/v1/tokens/{token_id}` revokes a token by public ID. Administrators may revoke any
  token. `DELETE /api/v1/tokens` revokes all your tokens.
- `PUT /api/v1/admin/api-token-policy` with `{"enabled":false}` disables issuance and
  authentication across replicas. Listing and revocation remain available. Re-enabling accepts
  existing unexpired and unrevoked tokens again if the operator setting also allows tokens.

The default limit is 120 requests per minute per token, shared across replicas. `429` includes
`Retry-After` in seconds. Markweave updates `last_used_at` at most once every five minutes.
The durable audit captures lifecycle events, mutations, administrator reads, and refused uses
whose token secret matches a stored digest. Refusals with an unverified credential produce
structured logs without credential values. Repeated rate-limit refusals produce one durable
entry per token per minute window. Standard token reads produce structured log events with public
identifiers and request correlation.

## Conversions

`POST /api/v1/conversions` accepts multipart form data:

- `source`: a `.md`, `.markdown`, or `.mkd` file in UTF-8 or BOM-marked UTF-16, or a ZIP
  with an unambiguous Markdown entrypoint. See the [archive and image guide](archive-images.md).
- `output`: `docx`, `pdf`, `both`, `html`, or `odt` for documents (see
  [HTML and ODT outputs](html-odt-outputs.md)), or `pptx` or `pptx-bundle` for presentations;
- `template_id` and `template_version_id`: optional as a pair. Omit both to use Pandoc's native
  reference document, or provide both for the exact visible, active template resolved by the client.
- `toc` and `number_sections` are optional multipart booleans. Send `true` to enable the option or
  `false` to disable it even when the template enables it. Omit the field to inherit the default.
- `toc_depth` is an optional integer from 1 through 6, applied when a table of contents is enabled.
  Omit it to inherit the template depth, or 3 when the template has no depth setting.
- `pdf_profile` is an optional choice for the PDF output. Use `pdf-a-2b` for archival export,
  `tagged` for structural tags, or `standard` to override a template's profile. Omit the field to
  inherit. The profile does not affect the DOCX artifact.

An `Idempotency-Key` header makes retries owner-scoped and payload-sensitive. Reusing a key with the
same canonical request returns the existing submission; reusing it with different input is a
conflict. A successful new submission returns `202 Accepted`, a `Location` header for the job, and
`Retry-After` guidance.
When the API process runs out of forward-upload slots, it returns HTTP 503 with
`CONVERSION_UPLOAD_CAPACITY_EXCEEDED` and `Retry-After` in seconds. The server has not read the
body or reserved a job. Retry after that interval with the same payload and idempotency key.
`POST /api/v1/presentation-plan` uses the same upload slots. It parses the source in a separate
preview process, not in the API process, and waits for one of
`MARKWEAVE_PRESENTATION_PREVIEW_MAX_PROCESSES` processes when all are busy. If a preview does not
finish within `MARKWEAVE_PRESENTATION_PREVIEW_TIMEOUT_SECONDS`, or its process stops before it
returns a plan, the request returns HTTP 503 with `PRESENTATION_PREVIEW_UNAVAILABLE` and
`Retry-After`. Retry the same preview. Two outcomes return HTTP 422 `CONVERSION_VALIDATION`
without `Retry-After`, because sending the same source again repeats the refusal: a preview that
needs more memory than `MARKWEAVE_PRESENTATION_PREVIEW_MEMORY_LIMIT_BYTES`, and a plan larger than
the outline bound described in the [configuration reference](configuration.md). Split or shrink
the document instead of retrying. Each user may have
`MARKWEAVE_PRESENTATION_PREVIEW_MAX_PER_USER` previews in flight; another preview from that user
returns HTTP 429 with `PRESENTATION_PREVIEW_USER_LIMIT_EXCEEDED` and `Retry-After`. Disconnecting
stops the preview process.
An incomplete upload that exceeds the body deadline returns HTTP 408 with
`CONVERSION_UPLOAD_TIMED_OUT`. The server discards the partial upload and closes HTTP/1.1
connections after sending this response.
The response `template_mode` is `pandoc-default` or `versioned`; template identifiers are `null` in
default mode.

Use `GET /api/v1/conversions` for the current user's paginated list. The optional
`output_family=document|presentation` filter groups DOCX/PDF/both/HTML/ODT results separately from
PPTX/PPTX-bundle results. The optional `expired=true|false` filter selects expired jobs or excludes
them. Filters apply before `offset` and `limit`, and `total` counts only matching jobs. Omitting both
filters preserves the complete owner-scoped history. Use `GET /api/v1/conversions/{job_id}` for one
job. `DELETE` on the job requests cancellation.
A failed job reports a stable `error_code` and a user-safe `error_message`. When a stable
sub-code refines the failure, the response also includes `error_detail`. Raw HTML is reported as
a `validation` failure with `raw_html`. A `pandoc_failure` with `invalid_pandoc_ast` means Pandoc
produced an invalid document structure; it is an engine fault, not a problem in the Markdown. A
`pandoc_failure` with `memory_limit` means the document engine reached its heap cap. The job fails
at once and is not retried; resubmitting the same document fails the same way, so split it or
reduce repeated content.
Choose client behavior from `error_code` and `error_detail`. Under `template_integrity`, validation failures have a
`template_` detail such as `template_required_styles` or `template_font_contract`. A message may
name a missing product-required style or layout. Template-supplied names are kept private.
Completed output is available from `/result`; `/result/manifest` returns its traceability manifest.
Word and PDF jobs expose the effective `document_options` in the job response and traceability
manifest. PDF/A-2b and tagged PDF use a version 4 manifest with a `pdf_profile_applied` boolean.
If the worker cannot apply the profile and can produce a safe PDF, it returns the PDF with a job
warning (`pdf_profile_unavailable`) and records `false`, including when the request uses
`strict=true`. Strict mode applies to input warnings. Automation that requires the selected
profile should check that `pdf_profile_applied` is `true` before using the PDF.
A `true` value indicates the worker observed the requested PDF
features and font embedding. CI uses veraPDF to validate PDF/A-2b fixtures. Tagged export carries
no PDF/UA conformance claim. Retrying the same idempotent request returns its original values,
even after a template settings change. Earlier jobs and standard exports use the earlier manifest
contracts.
The result download filename preserves the uploaded source stem and uses `.docx`, `.pdf`, or `.zip`
for the requested output. Jobs without persisted source metadata use `conversion-<job-id>` as the
filename stem. Result downloads use the `application/octet-stream` media type. Poll no faster than
`Retry-After`, handle terminal failed/cancelled states, and download before retention expires.

## Reverse conversion

Reverse conversion is an authenticated, asynchronous workflow. `GET
/api/v1/reversions/capabilities` returns the versioned admission contract: `schema_version`, ordered
`format_families`, content-detection and mismatch policies, `maximum_upload_bytes`, result package
modes, PDF limitations, and execution flags. The response is `private, no-store` and requires an
authenticated session. Clients must use its format families and configured size instead of
maintaining another format matrix. A client that does not recognize the schema, or cannot load the
response, must leave submission unavailable. The server remains authoritative for upload size,
malware scanning, and content detection.

Submit one multipart `source` file to `POST /api/v1/reversions`; an optional `Idempotency-Key`
supports safe replay of the same request. A newly accepted submission returns `202 Accepted`, a
`Location` for the job, and `Retry-After`. `GET /api/v1/reversions` lists the current user's jobs
with `offset` and `limit` pagination. Read a job with `GET /api/v1/reversions/{job_id}`, request
cancellation with `DELETE` on that path, and download its result from `GET
/api/v1/reversions/{job_id}/result`. The result is Markdown or a ZIP according to `result_mode`;
responses are `private, no-store`. Poll according to `Retry-After` and download before `expires_at`.

These job routes are owner-only, including for administrators. Unknown and other users' job IDs
return the same not-found behavior; administrator audit or operational access does not grant access
to a user's source, status, cancellation, or result. Errors use the standard stable JSON envelope
and correlation identifier described above. Submission can fail for invalid or unsupported input,
scanner rejection, a conflicting idempotency key, configured capacity, incomplete reverse
configuration, or unavailable service; consult the stable error code and correlation identifier.

The local engine does not provide OCR or a hosted Firecrawl fallback. PDF support extracts text
without preserving images or layout; scanned or image-only input, or a page with no extractable text,
fails with `needs_ocr`. The advertised capabilities response is the source for supported formats
and current limits.

## Composer foundations

`GET /api/v1/composer/capabilities` reports `unconfigured`, `disabled`, `unauthorized`,
`ready`, or `outage` for the signed-in user. Conversion readiness and downloads are independent
of this status. Connection setup is available at `/composer/connections` and in the installed
`markweave composer` CLI. The browser and CLI show only authorized connection metadata;
submitted credentials are write-only. The same capability response advertises the authoritative
`maximum_upload_bytes`, `maximum_credential_bytes`, `maximum_model_request_bytes`,
and `maximum_output_tokens` for bounded client preflight,
or `null` while Composer is disabled.

`GET/POST /api/v1/composer/connections` list and create visible connections. `GET/PATCH/DELETE
/api/v1/composer/connections/{id}` inspect, change, or revoke one. Mutations on an existing
connection require its current `ETag` in `If-Match`. Instance connections require administrator
rights; personal connections require an explicit per-user grant. Administrators manage those
grants through `GET /api/v1/composer/personal-permissions` and conditional `PUT
/api/v1/composer/personal-permissions/{user_id}`. Instance identity may be shared or individual.
Permissions are checked again when calling the provider.
An explicitly operator-configured per-connection grant limit bounds instance ACL payloads.

`PUT /api/v1/composer/connections/{id}/credentials` accepts an API key and/or client
certificate/private key, plus an optional internal CA. Submitted fields rotate those fields;
omitted secret fields remain sealed. `{ "revoke": true }` clears credentials. The response
contains only presence flags. `GET /api/v1/composer/connections/{id}/models` discovers permitted
models and `POST /api/v1/composer/connections/{id}/test` uses the same server-side destination,
TLS, credential, and request bounds as production calls. Operators configure destination and
address allowlists; document text cannot supply an endpoint.

`POST /api/v1/composer/drafts` accepts multipart `source` (`.md`, `.zip`, `.docx`, `.pptx`, or `.pdf`),
optional `title`, and optional `content`. The backend scans the exact uploaded bytes before
validation or persistence. ZIP packages use the conversion archive's bounded validation,
unambiguous Markdown entrypoint, and image checks; the original scanned package remains the
source of record. `POST /api/v1/composer/drafts/from-conversion/{job_id}` copies an
authorized conversion result through the scanner and retains its exact job/result/digest origin;
the original job remains unchanged. `POST /api/v1/composer/drafts/from-reversion/{job_id}`
does the same for an owner-authorized successful 2md result, accepting plain Markdown or its
canonical Markdown-and-assets ZIP package. Both handoffs scan the exact result bytes before
Composer persistence, preserve the immutable origin IDs and digest, and leave the original job
untouched. `GET /api/v1/composer/drafts` and `GET/PUT
/api/v1/composer/drafts/{id}` access owner drafts. Saving requires `If-Match`. Message and
proposal subroutes retain owner conversation and proposal decisions; a decision may accept, edit,
or reject but cannot silently overwrite a newer draft version. A proposal also becomes stale when
the draft changes between its creation and human decision. Message creation requires both
`If-Match` and an `Idempotency-Key` for safe retries. Draft/history reads remain
available during provider outage or connection disablement.

`POST /api/v1/composer/drafts/{id}/model-steps` starts one durable, bounded provider call for
explicitly approved text. The caller first inspects the authorized connection's endpoint and
selected model, then supplies the same `approved_endpoint` and `approved_model` with the exact
`content`, `connection_id`, and `max_output_tokens`. The request requires the current draft
`If-Match` and an `Idempotency-Key`; retries with changed content or preconditions fail. The
response contains a step ID and content-free state. `GET .../model-steps/{step_id}` reads its
owner-scoped state from the shared database, including `intent`, a pending `proposal_id`, or
an assistant `question_id` after completion.
`DELETE .../model-steps/{step_id}` durably cancels an in-flight step from any replica. If the
replica is running the call, it waits up to 500 ms for that call to release its egress slot before
returning success. On timeout it returns `503 COMPOSER_SERVICE_UNAVAILABLE`. The cancellation is
already durable and the caller can retry the same DELETE after a short delay to confirm release.
A connection attempt to an unresponsive provider cannot be interrupted, so the 503 can repeat
until the provider connection timeout. When another replica runs the call, the DELETE returns
success before that replica frees its slot, which takes about 150 ms; a new step started
immediately on that replica can still return `COMPOSER_CAPACITY_EXHAUSTED`. A cancelled,
stale, unauthorized, or invalid result cannot create a proposal; a successful result creates only
a pending proposal for human review. A pending proposal holds no execution slot while awaiting a
decision. Running steps abandoned by a process restart expire safely without publishing output.
When the configured global call capacity is full, model discovery, connection testing, and
model-step admission return `503 COMPOSER_CAPACITY_EXHAUSTED` with the operator-configured
`Retry-After` interval. Local saturation does not mark a healthy provider as unavailable.
If another authorized test occupies the transport after a model step has already been admitted,
the durable step ends as `failed` with safe `capacity_exhausted` and no proposal; retry with a new
idempotency key when capacity returns. Operational metrics expose active local steps, bounded
durations, failures, saturation, retries, and startup recovery without content labels.
For missing information, pass `intent: "question"` to the same bounded model-step route. A
successful completion must be one plain question of at most 500 characters; invalid prose or
edit-shaped output fails the step with safe `provider_invalid`. The completed step creates a
durable pending question and releases its execution slot. `GET
/api/v1/composer/drafts/{id}/questions` and `GET .../questions/{question_id}` read owner-scoped
questions during provider outage, including stable question text, model-step ID, state, and the
linked answer message ID and content after answering. `source_author_ids` identifies any author
entries selected for the originating question. `POST .../questions/{question_id}/answer`
accepts `{ "content": "..." }` with the current draft `If-Match` and an `Idempotency-Key`; it
atomically appends one user message and changes the question from `pending` to `answered`,
returning the new draft ETag. A stale answer or second different answer fails. The user may
explicitly start a fresh bounded model step with `answered_question_id` at the exact answered
draft version. This link is persisted on the new step; an already running or completed resume
cannot be duplicated, and any later human draft edit prevents stale model output publication.
If the originating question used author entries, the resumed step must include the same exact
author IDs and versions in a freshly reviewed preview; revoked or changed entries block resume.

`GET/POST /api/v1/composer/authors` lists visible private author entries and creates one for the
signed-in owner. Each structured field has a value, provenance, and optional source reference;
an unresolved field cannot masquerade as an approved value. `GET/PATCH .../authors/{id}` reads or
changes an entry; the owner alone may update it. `PUT/DELETE .../authors/{id}/grants/{user_id}`
grants or revokes access for an identified active user. Updates and grants require `If-Match`,
and the content-free audit records the operation. An administrator has no implicit cross-owner
access. `POST /api/v1/composer/drafts/{id}/model-steps/preview` accepts the draft `If-Match`,
approved connection/model, exact base content, and selected author IDs. It returns the exact
transmitted content, author IDs and versions, and a preview digest. Starting a model step with
these references and digest requires them to remain unchanged. Authorization is rechecked at
admission, immediately before outbound transmission, on resume, and before proposal or question
publication. A revoked or changed entry fails closed; its content is not written to logs or
audit records.

`GET/POST /api/v1/composer/fill-templates` lists authorized private typed DOCX templates and
creates one from multipart `name`, JSON `schema`, and DOCX `file`. This is a distinct namespace
from Pandoc style references. The upload is bounded and malware-scanned before schema/OOXML
parsing or storage. `GET .../fill-templates/{id}` reads its identity; `POST
.../fill-templates/{id}/versions` creates an immutable replacement with `If-Match`; `GET
.../versions` lists exact versions; `GET .../versions/{version_id}` reads the schema/digests;
`GET .../versions/{version_id}/content` downloads its DOCX. Owner-only `PUT/DELETE
.../fill-templates/{id}/grants/{user_id}` share or revoke access to a named user. Template
access does not imply author-directory access. Unsupported content controls, unsafe packages,
invalid schemas, and unsatisfied constraints fail before publication.

`POST /api/v1/composer/drafts/{id}/fill-plans` binds the current source revision, exact typed
template version, selected author versions, and proposed values under the draft `If-Match` and
an `Idempotency-Key`. The plan is durable and carries field provenance and explicit missing or
ambiguous questions. `GET .../fill-plans` and `GET .../fill-plans/{plan_id}` recover it across
refreshes. `PATCH .../{plan_id}` sends reviewed values and provenance with its `If-Match` and
an idempotency key; `POST .../{plan_id}/approve` requires every question resolved. Approval
changes no document. `POST .../{plan_id}/publish` rechecks every grant and exact source/template
reference, fills only the qualified Word content controls, and atomically creates a new immutable
revision with matching DOCX preview/download artifacts. `POST
.../revisions/{revision_id}/regenerations` uses the retained approved values, schema and template
version with no provider request; it rejects a changed output digest. Both publications require
the current `If-Match` and an idempotency key.

`POST /api/v1/composer/drafts/{id}/revisions/from-source` captures the exact scanned source as
download and preview artifacts. For ZIP packages, the download is the original ZIP and the
preview is its validated Markdown entrypoint. This source capture does not render later draft edits; its frozen
values describe the original source bytes. It requires `If-Match` and an `Idempotency-Key`.
For a 2md ZIP result, source capture extracts the bounded `document.md` entry from the
previously validated immutable package while retaining its complete ZIP as the download.
`POST /api/v1/composer/drafts/{id}/proposals/{proposal_id}/publish` takes a human-accepted or
human-edited Markdown proposal and publishes its exact decided text as a new immutable revision.
It requires the current draft `If-Match` and an `Idempotency-Key`. Rejected, pending, stale, empty,
oversized, and native Office publication attempts fail without changing the current revision.
For Markdown-and-assets ZIP drafts, the approved Markdown becomes matching preview/download
artifacts while the original scanned ZIP remains an immutable `source` artifact.
For proposals from a model step, publication checks the completed step and freezes its model
identity in the revision. Publication also advances saved draft text atomically, so the next
human edit starts from the accepted content.
This operation treats the approved proposal as complete Markdown content; it does not execute
model-supplied tools or modify native Office files.
`POST /api/v1/composer/drafts/{id}/revisions/from-draft` publishes the exact current saved
Markdown text with `If-Match` and `Idempotency-Key`, without a provider call. It supports plain
Markdown and validated Markdown-and-assets ZIP drafts. ZIP publication retains the original
scanned package as a separate immutable `source` artifact alongside matching Markdown
`download` and `preview` artifacts. This operation never substitutes the original source
content for a later human edit. Human publication records the prior approved revision ID and
earlier model receipt as lineage in `render_options`; its own `model_identity` remains null so
the human edit is not attributed to the model. That lineage follows later generated revisions.

`GET /api/v1/composer/drafts/{id}/revisions/{revision_id}/docx-text-targets?limit=200&offset=0`
lists the editable body text of a revision whose download is a DOCX file. Each target has a
stable identity such as `word/document.xml#t12`, its zero-based body paragraph number, whether it
is inside a table, and its exact text. The response also names the revision, the download digest,
and the edit engine version. Text owned by another Word mechanism is never offered: tracked
insertions and deletions, content controls, field results, alternate content, and nodes that
contain control characters. `POST .../revisions/{revision_id}/docx-edits` accepts
`{ "operations": [{ "op": "replace_text", "target": "word/document.xml#t12",
"expected_text": "...", "text": "..." }] }` with the current draft `If-Match` and an
`Idempotency-Key`. Only the current revision can be edited. FastAPI admits a private copy under
the operator's Word archive limits, rejects active content, signatures, and every external
relationship except never-fetched hyperlinks, and replaces only the named text nodes when each
still holds its expected text. Every other package member and every other byte of
`word/document.xml` stays identical and is re-verified before the new immutable revision is
published with matching DOCX preview and download artifacts. The revision records the frozen
operations in `approved_values`, `provenance` `human:docx_edit`, operation
`docx_edit:{revision_id}`, and the prior revision as lineage. A stale target, unknown or
ineligible target, duplicate target, invalid text, or exceeded limit fails with a
`COMPOSER_DOCX_EDIT_*` code that lists only the affected target identities, and no revision is
published. No model call occurs. Restore copies an earlier revision forward as usual.

`GET .../revisions/{revision_id}/pptx-text-targets?limit=200&offset=0` and `POST
.../revisions/{revision_id}/pptx-edits` apply the same contract to a revision whose download is a
PPTX file. Slides are listed in presentation order and each slide's speaker notes follow it; a
target such as `ppt/slides/slide3.xml#t2` or `ppt/notesSlides/notesSlide3.xml#t0` reports its
1-based `slide`, whether it is in `notes`, its paragraph within that part, and whether it is in a
table. Field text such as slide numbers, alternate content, and runs that contain markup are never
offered. The request body is identical to the DOCX one; publication records `provenance`
`human:pptx_edit` and operation `pptx_edit:{revision_id}`, only the edited slide and notes parts
change, and failures use `COMPOSER_PPTX_EDIT_*` codes. A revision of the other format, or a
Markdown or PDF revision, is refused with `422`.

A model may propose Office text edits only through the allowlisted `replace_text` tool. `POST
.../revisions/{revision_id}/office-edit-steps/preview` takes the draft `If-Match` and
`{ "connection_id", "approved_endpoint", "approved_model", "instruction", "targets": [...],
"max_output_tokens" }` for the current DOCX or PPTX revision. It returns the format, base revision
and digest, the exact `transmitted_content`, the text of each selected target, and a
`preview_digest`; nothing is sent. Only the selected targets' text is disclosed, at most 100 of
them, each named once and currently editable. `POST .../office-edit-steps` repeats the request with
`preview_digest`, `If-Match`, and an `Idempotency-Key`, and returns `202` with an ordinary model
step whose `intent` reads `proposal`. A changed document, connection, or disclosure fails with
`412` before transmission. The reply must be exactly `{ "operations": [{ "op": "replace_text",
"target", "text" }] }`, optionally in one fenced JSON block, naming disclosed targets at most once
with valid text. Any other operation, target, key, shape, or prose fails the step with
`provider_invalid` and creates no proposal, so document text cannot widen the tool's reach.

A successful step creates a pending proposal whose `proposed_value` is a canonical JSON record:
`kind` `office_edit`, `format`, `engine_version`, base revision ID and digest, `allowed_targets`,
and operations whose `expected_text` is the transmitted text. The usual decision route accepts or
rejects it; an `edited` decision may change or drop replacement texts but not the revision,
targets, or expected texts, and is stored canonically. `POST
/api/v1/composer/drafts/{id}/proposals/{proposal_id}/office-edits` with the current `If-Match` and
an `Idempotency-Key` publishes an accepted or edited Office proposal only while its base revision
is still current and unchanged. It applies the reviewed operations with the same executor, records
the step's model identity, `provenance` `human:{decision}:model-step:{step_id}`, and operation
`office_edit_proposal:{proposal_id}`, and fails without publication when any text changed. The
Markdown proposal publication route refuses Office proposals, and a plain Markdown step's text can
never be published as an Office edit.

Structural edits use the same current-revision, `If-Match`, `Idempotency-Key`, and publication
rules. `GET .../revisions/{revision_id}/docx-structure` lists the current DOCX revision's body
paragraphs (`word/document.xml#p<n>`) with their explicit style or `null`, its paragraph styles,
and its body images with SHA-256 and size. Paragraphs in tracked changes, content controls,
alternate content, or text boxes, and paragraphs with a tracked formatting change, are not
listed. `GET .../pptx-structure` lists slides in presentation order with their stable `slide_id`
and first text, plus slide images. `POST .../docx-structure-edits` and `POST
.../pptx-structure-edits` take up to 100 `operations`:

- `{ "op": "set_paragraph_style", "target", "expected_style", "style" }` (DOCX only) applies an
  existing paragraph style while the paragraph still has `expected_style`, writing only its
  `w:pStyle` declaration.
- `{ "op": "move_slide", "slide_id", "expected_position", "position" }` (PPTX only) moves one
  slide's entry in the presentation's slide list; each slide moves at most once per request.
- `{ "op": "replace_image", "target", "expected_sha256", "filename", "content_base64" }`
  replaces a PNG or JPEG image part whose bytes still match `expected_sha256`. The decoded upload
  is bounded by the Composer upload limit and malware-scanned before it is parsed, must be a PNG
  or JPEG within the configured image bounds, and is re-encoded without metadata into the
  target's own format.

The revision records operation `docx_structure_edit:{revision_id}` or
`pptx_structure_edit:{revision_id}`, provenance `human:{operation}`, and the frozen operations
with each replacement image's SHA-256 instead of its bytes. Only the edited parts change; every
other part, text node, and target is verified unchanged. Failures return
`COMPOSER_{DOCX|PPTX}_EDIT_*` codes such as `UNSUPPORTED_TARGET`, `TARGET_CHANGED`,
`UNKNOWN_STYLE`, `INVALID_POSITION`, `INVALID_IMAGE`, or `UNSUPPORTED_OPERATION` with the
affected targets, and an infected image returns `UPLOAD_MALWARE_DETECTED`; nothing is published.
Structural edits are not offered to models.

The cited reference library stores private source documents that a user may search and quote.
`POST /api/v1/composer/library` accepts multipart `file` (`.md`, `.txt`, `.docx`, or `.pptx`) and an
optional `title` (at most 200 characters; the file stem by default). The upload is bounded by the
Composer upload limit and malware-scanned before any parsing; Office packages pass the same
admission rules as Office editing. Its readable text is split into immutable numbered chunks of
whole paragraphs. A rejected, infected, empty, or unreadable source stores nothing. `GET
/api/v1/composer/library?limit=50&offset=0&query=` lists documents the caller owns or was granted,
and `GET .../library/{document_id}` returns one with its `ETag`. Only the owner sees
`shared_with`. `POST .../library/{document_id}/versions` with `If-Match` publishes the next
immutable version; earlier versions stay available to cite, list through `GET .../versions`, and
download exactly through `GET .../versions/{version_id}/content`. `PUT` and `DELETE
.../library/{document_id}/grants/{user_id}` share with or revoke one named active user, and `DELETE
.../library/{document_id}` removes the document; all three require the current `If-Match`, are
owner-only, and are audited without content. Another user's document, an inactive account, or an
unknown identity returns `404 COMPOSER_LIBRARY_NOT_FOUND`; a stale `If-Match` or concurrent change
returns `412 COMPOSER_LIBRARY_CHANGED`. Deletion records a cleanup obligation for every version's
stored source in the same transaction, and each maintenance pass (at startup and on the retention
cadence) sweeps those obligations, then lists the library's object scope and removes any source
that no version references, such as a late write from an upload interrupted by the deletion. The
distributed profile therefore needs permission to list the bucket. Each pass lists the whole
library scope, so its cost grows with the number of stored library versions.

`POST /api/v1/composer/library/search` takes `{ "query": "...", "limit": 10 }` with one to eight
terms of at least two characters. It ranks chunks of current versions that contain every term and
returns each hit's document, exact version, chunk number, score, and a bounded snippet.
`POST /api/v1/composer/library/excerpts` takes up to 20 distinct `{ "version_id", "chunk" }`
references and returns each exact chunk with its version number and SHA-256. Authorization is
checked before any text is read: a search returns only authorized chunks, and an excerpt of an
unauthorized, revoked, or deleted document returns `404` with no text. A search hit or a stored
citation never grants access by itself. Responses are `private, no-store`.

A model step may cite library excerpts. The model-step preview also accepts `library_refs`, up to 20
distinct `{ "version_id", "chunk" }` references the caller may read. Its `transmitted_content`
appends those exact chunks, after any author records, as JSON reference data with a
`library:{version_id}#{chunk}` citation, title, version, and SHA-256, and `library_excerpts`
lists them. Starting the step requires the same `library_refs` with the preview digest in
`author_preview_digest`; the step response returns its `library_refs`. Access to every cited
chunk is rechecked at admission, immediately before transmission, before the result is
recorded, and when the proposal is published. If the document was revoked or deleted at any of
those points, the step fails or the publication returns `412` without transmitting or publishing.

`POST /api/v1/composer/drafts/{id}/revisions/{approved_revision_id}/generations` accepts
`{ "output": "docx"|"pdf"|"pptx", "template_id": null,
"template_version_id": null, "presentation_dialect": null, "slide_level": null }`
with `If-Match` and `Idempotency-Key`. The source must be the current approved Markdown
revision. Template ID and version must be supplied together; the existing conversion service
checks that the version is usable for the chosen output. Presentation options apply to PPTX.
The route freezes exact approved Markdown, source assets, selected template version, options,
and component versions before queueing the existing durable conversion job. It returns `202`
with generation ID, job ID, status, frozen option metadata, and `publishable`; retrying the same
key recovers the same generation. If submission was interrupted before its job was attached,
retry uses the persisted options and rejects a changed runtime component version before sending
a new job. Publication checks the job's frozen version and option receipt. For ZIP sources, it
builds and scans a bounded package from
the approved Markdown and validated original images, excluding a reverse-conversion manifest.
No model call occurs during generation.
The conversion worker also checks the queued job's component manifest against its own qualified
runtime before any document engine runs. An ordinary conversion or Composer generation queued
before an incompatible upgrade fails with `runtime_version_mismatch`; no result is published,
and the caller can submit a fresh request with a new idempotency key. Existing successful results
remain available. This fence needs no database migration.

`GET /api/v1/composer/drafts/{id}/generations?limit=20&offset=0` returns newest-first
`{ "generations": [...], "limit": 20, "offset": 0 }` for refresh or lost-response recovery.
`GET .../generations/{generation_id}` reads current job status. `DELETE` cancels the linked
job. Generation responses include the conversion job's stable `error_code`, user-safe
`error_message`, and optional `error_detail` sub-code for failed jobs. These fields are nullable
and visible only to the generation owner. A succeeded generation reports `publishable` only while its approved source revision and
draft version remain current. `POST .../generations/{generation_id}/publish` requires fresh
`If-Match` and `Idempotency-Key`, verifies the successful owner-bound job and exact result, and
copies its result bytes into a new native revision. Matching `download` and `preview` artifacts
share those bytes; PDF revisions retain the traceability JSON artifact and ZIP sources retain
their original `source` artifact. The revision preserves approved Markdown values and model
identity and records source revision, job, input/result digests, template, and options. Failed,
cancelled, expired, or stale generations leave the prior revision intact.
`GET /api/v1/composer/drafts/{id}/revisions` lists immutable published revisions; `GET
.../revisions/{revision_id}` reads one, and `GET
.../revisions/{revision_id}/artifacts/{source|download|preview|traceability}` returns bytes
from that exact revision when that artifact kind exists.
`GET .../revisions/{revision_id}/diff?from_revision_id={prior_id}` reports complete bounded
line changes for two owned Markdown downloads or frozen approved Markdown associated with a
generated native revision. Its `scope` distinguishes artifact text from approved source text;
`metadata_changes` separately names output, template, presentation option, or component version
changes. Two DOCX downloads, or two PPTX downloads, are compared as `artifact` text with one line
per paragraph in reading order; PPTX lines name their slide and whether they are notes. Office
structure, formatting, and media are not diffed, and a package that fails edit admission reports
`office_text_unavailable`. Safety bounds return an explicit `unavailable` reason, and line numbers
are one-based with no partial changes.
`POST .../revisions/{revision_id}/restore` with `If-Match` and `Idempotency-Key` makes a new
copy-forward revision with matching artifacts and no provider call.

All Composer responses with private data are non-cacheable. Unknown or other users' drafts and
revisions return the same not-found behavior. Provider failures use sanitized errors and leave
retained drafts, revisions, and existing exports available. Connection, personal-permission,
draft, message, proposal, revision, and generation lists accept `limit` (1–100, default 50) and `offset`
(nonnegative) and return both in the response for bounded pagination.
Message, proposal, question, and revision lists also accept `order=asc|desc` (default `asc`).
Use `order=desc&limit=100&offset=0` to retrieve the newest bounded page, then increase
`offset` for older pages. Equal timestamps use ID as a stable tie-break; revisions use
their unique number then ID. Invalid orders return 422. Draft and revision lists return
compact metadata; fetch one ID to read complete draft text or frozen revision values.

## Templates

Word template uploads accept the optional multipart settings `toc`, `toc_depth`,
`number_sections`, and `pdf_profile`. Send an object with those fields as `document_options`
in the template metadata `PATCH` request to replace the defaults. Omit the object to preserve existing
defaults, or send an empty object to restore the built-in defaults. The usual `If-Match`
requirement applies. Template responses include the configured defaults when present.

`GET /api/v1/templates` supports visibility-aware pagination and filters for name, description,
owner, and status. `POST /api/v1/templates` creates an identity and initial immutable DOCX version
from multipart `name`, `description`, repeated `expected_fonts`, and `content` fields.

Identity and version operations include:

- `GET` and `PATCH /api/v1/templates/{template_id}`;
- `GET` and `PUT /api/v1/templates/{template_id}/content`;
- `GET /api/v1/templates/{template_id}/versions` and version content retrieval;
- restore and archive actions;
- deletion of a permitted template;
- per-user preference and administrator system-fallback updates.

Conditional mutations use `If-Match`. Send the current validator returned by the preceding read;
on a conflict, fetch current state and reconcile. Content replacement and restore publish a new
version atomically. See [versioned template API](templates.md) for authorization, audit, archive,
retention, and exact endpoint behavior.

`GET /api/v1/conversion-options` is an authenticated, non-cacheable read of the configured
`conversion_upload_max_bytes`, the effective `conversion_upload_hard_max_bytes`, and the
resolved immutable template selection. It returns the
selected template and exact `template_version_id`, or a strict null pair, plus one stable
`selection_source`: `pandoc_default`, `preferred`, or `system_fallback`. `GET
/api/v1/template-context` similarly returns the current user's `preferred_template_id`, the
`system_fallback_template_id`, and configured `template_max_archive_bytes`. Neither response
contains storage paths, credentials, or deployment secrets.

Submit `allow_large_archive=true` as a multipart field after explicit confirmation.
HTTP 413 with `ARCHIVE_SIZE_CONFIRMATION_REQUIRED` indicates that confirmation can help.
`CONVERSION_SIZE_LIMIT_EXCEEDED` indicates an absolute ceiling. Both include `dimension`
(`upload` or `decompressed`), `actual_bytes`, `soft_limit_bytes`, and `hard_limit_bytes`.
The job response can include `warnings` with original and final image dimensions.
A footnote reference inside a footnote definition, such as `[^1]: See [^1].`, is kept as literal
text with a `footnote_nested` warning that gives its source line and column; `strict=true` refuses
it as a validation error. The same warning covers a definition label that validation keeps as text
because the engine may read its line as a reference. A document whose repeated references to long
footnotes would make the engine copy more note text than the largest admitted source fails
validation with the `footnote_expansion` category. Reference each long footnote once. A YAML
metadata string whose footnote references another footnote fails validation with the
`footnote_metadata` category; move the footnote into the document body. Front matter that uses YAML
anchors or aliases fails validation with the `yaml_front_matter` category; repeat the value instead.
So does front matter that does not close with `---` or `...` at the start of a line. Every leading
byte-order mark is removed before validation. None of these messages contains document text.

## Webhooks

Signed job webhooks are optional and disabled by default; see the [webhooks guide](webhooks.md)
for events, payload, signature verification, and retries. Routes accept a session with CSRF
protection for mutations or a Bearer token with the `webhooks` scope. Every route acts only on
the caller's own endpoints; another user's endpoint returns `404 WEBHOOK_NOT_FOUND`, including for
administrators. Responses are marked `private, no-store`.

| Route | Result |
| --- | --- |
| `GET /api/v1/webhooks` | `{"enabled", "endpoints"}`; `enabled` is `false` and the list empty while the feature is off |
| `POST /api/v1/webhooks` | `201` with the endpoint and its signing `secret`, shown once |
| `GET /api/v1/webhooks/{endpoint_id}` | Endpoint metadata |
| `PATCH /api/v1/webhooks/{endpoint_id}` | Set `{"enabled": true \| false}` |
| `DELETE /api/v1/webhooks/{endpoint_id}` | `204`; deletes the endpoint and its delivery history |
| `POST /api/v1/webhooks/{endpoint_id}/rotate-secret` | The endpoint and its new `secret`, shown once; the previous secret also signs for 24 hours |
| `POST /api/v1/webhooks/{endpoint_id}/test` | `202` with the queued `webhook.test` delivery |
| `GET /api/v1/webhooks/{endpoint_id}/deliveries` | Recent deliveries, newest first, with `offset` and `limit` (at most 100) |
| `POST /api/v1/webhooks/{endpoint_id}/deliveries/{delivery_id}/redeliver` | `202` with a new delivery reusing the message ID and body |

Endpoint metadata contains `destination`, the URL origin only, plus `enabled`,
`disabled_reason` (`owner` or `failures`), `failing_since`, `secret_generation`, and
`previous_secret_expires_at`. The full URL and the secret are never returned after creation or
rotation. Stable errors:

| Status and code | Meaning |
| --- | --- |
| `403 WEBHOOKS_DISABLED` | The operator has not enabled webhooks, or the key is unavailable |
| `404 WEBHOOK_NOT_FOUND`, `404 WEBHOOK_DELIVERY_NOT_FOUND` | Unknown or not owned |
| `409 WEBHOOK_LIMIT` | The per-user endpoint limit is reached |
| `409 WEBHOOK_DISABLED` | A test ping was requested for a disabled endpoint |
| `409 WEBHOOK_DELIVERY_IN_PROGRESS` | Redelivery of a delivery that has not finished |
| `409 WEBHOOK_BACKLOG` | A test ping or redelivery was requested while the endpoint already has 10 unfinished deliveries |
| `409 WEBHOOK_ROTATION_IN_PROGRESS` | A rotation was requested while the previous secret still signs |
| `422 WEBHOOK_URL_NOT_ALLOWED` | The URL scheme, host, port, or literal address is not allowed |
| `503 WEBHOOK_ENDPOINT_UNAVAILABLE` | The stored secret cannot be decrypted with the current key |

## Administration and audit

Administrators can list and create users, change active state, reset a password, and set or cancel
the next-login renewal requirement under `/api/v1/admin/users`. Creation and reset payloads accept
`password_change_required`; `PATCH /api/v1/admin/users/{id}/password-change-required` accepts
`required`. Security mutations invalidate affected sessions through the account's authentication
version. `GET /api/v1/audit` exposes paginated audit records to authorized
administrators; records contain identifiers and action metadata, not document bodies or passwords.

`GET /api/v1/admin/session-policy` returns `user_idle_minutes`, `admin_idle_minutes`, the exact
positive `absolute_lifetime_seconds` operator ceiling, current `revision`, and an `ETag`. Its
authoritative `user_idle_minutes_bounds` and `admin_idle_minutes_bounds` objects each provide
`minimum_minutes`, `default_minutes`, and `maximum_minutes`; `idle_minutes_granularity` is `1`.
Clients, including the frontend, consume those values rather than duplicating policy bounds.
`PUT` on the same path requires the session CSRF header plus that
validator in `If-Match` and atomically replaces both values. Standard-user values must be whole
minutes from 5 through 300 inclusive; administrator values must be whole minutes from 5 through 60
inclusive. Missing preconditions return `428`; malformed or stale validators return `412`, leave
both values unchanged, and append no audit. A successful update returns the next revision and ETag
and records actor, old/new pairs, revision, and operation without credentials. If either duration
exceeds the operator-configured absolute session lifetime, the update returns `422` and does not
change policy or audit state.
The supported CLI mirrors these operations with `markweave session-policy get` and
`markweave session-policy update --user-idle-minutes N --admin-idle-minutes N`. The update
command reads the current ETag immediately before sending the CSRF-protected replacement.

The generated OpenAPI document is the exact source for request schemas, response status codes,
field names, and header names. Pin or regenerate a client against the deployed release rather than
assuming an undocumented compatibility contract.

The repository commits the normalized v1 artifact and validates compatible evolution in CI. See
[OpenAPI contract maintenance](openapi-contract.md) for regeneration, review, and intentional
major-version change procedures.
