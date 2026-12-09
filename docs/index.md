# Documentation

Markweave converts Markdown to DOCX, PDF, and editable PowerPoint, and converts supported
documents back to Markdown through its experimental reverse workflow. Use the browser, HTTP API,
or installed CLI.

## Conversion capabilities

| Input | Output | Availability and limits | Guide |
| --- | --- | --- | --- |
| Markdown, or ZIP with Markdown and local assets | DOCX, PDF, or ZIP containing both | Available in the ordinary quickstart (**2docx**). Optional Word template; PDF is rendered from DOCX. No remote resources or raw HTML. | [Document conversion](user-guide.md#convert-a-document) |
| Markdown, or ZIP with Markdown and local assets | Self-contained HTML, or ODT | Available through the API, CLI (remote and local), and MCP since 0.10.0, and in the browser **2docx** workspace since 0.11.0. HTML embeds images and diagrams and loads no remote resource. ODT preserves Word template styles where supported. | [HTML and ODT outputs](html-odt-outputs.md) |
| Markdown or the supported Marp subset, optionally with ZIP assets | Editable PPTX, or ZIP with PPTX and original source | Available in the ordinary quickstart (**2pptx**). Optional PowerPoint template. No arbitrary CSS/themes; check slides for overflow. Original-source recovery does not include later PowerPoint edits. | [PowerPoint and Marp](powerpoint.md) |
| Word, PowerPoint, Excel, OpenDocument, RTF, EPUB, CSV, or text PDF | Markdown, or ZIP with Markdown, assets and manifest | Experimental **2md**; requires the external broker. Accepted extensions and upload limits come from the service. No OCR or hosted fallback; PDF is text-only, without images or layout. | [Document to Markdown](user-guide.md#revert-a-document-to-markdown) |
| Edited PPTX | Slide-oriented Markdown or Marp, with optional notes and images | Experimental **2md** with the external broker. Opt-in extraction; no original-source recovery or full visual round trip. | [Edited PowerPoint extraction](user-guide.md#extract-an-edited-powerpoint-presentation) |

The ordinary quickstarts do not configure reverse execution. To enable **2md**, an operator must
configure the [external isolation broker](reverse-broker-deployment.md) and a matched immutable
reverse-attempt image. Installing the Python package alone does not provide that deployment.
All conversions use bounded uploads, asynchronous jobs, and expiring results; deployment-specific
limits are documented in the [configuration reference](configuration.md).

## Scope freeze

The core product is Markdown to DOCX, PDF, and editable PowerPoint. On 2026-11-20 the owner froze
the two optional workspaces (specification section 3.7, decisions D15 and D16). Both keep their
delivered features and tests; they receive only bug fixes, security fixes, dependency updates,
regression fixes, and removals. Any new capability needs a new ticket with an explicit owner
decision.

- **Composer** stays optional; its model-assisted operations need a configured, enabled, and
  authorized LLM connection, and authorized users keep access to retained drafts,
  revisions, and exports without one.
  Delivered: guided drafts, reviewed proposals, revisions, private previews, author knowledge,
  typed templates, DOCX and PPTX text edits, model-proposed text edits, the permissioned cited
  reference library, and paragraph-style, slide-order, and image-replacement structure edits.
  Cancelled: the remaining T92 edit families (DOCX tables and sections; PPTX tables, styles, and
  objects; model tools for structural edits) and the T93 real-provider Composer qualification.
  Reopening either needs a new owner decision.
- **2md** stays experimental and requires the external isolation broker. Paused: OCR for scanned
  or image-only inputs, Firecrawl's hosted Parse fallback, formats beyond the approved matrix,
  PDF images and layout, and original-source recovery and a full visual round trip for edited
  PPTX. Cancelled: the T74 Kubernetes isolation backend, archived by T107 under the tag
  `archive/t74-kubernetes-backend`.

## Guides by role

Start with the guide for your role:

- [Quickstart operations](quickstart.md): local profiles, runtime selection, origins and recovery.
- [User guide](user-guide.md): sign in, choose templates, submit conversions, cancel work, and
  download results.
- [Composer workspace](composer.md): guided messages, reviewed proposals, exact revisions, and
  private document previews when an authorized model connection is available.
- [API guide](api-guide.md): authentication, CSRF protection, conversion and template endpoints,
  idempotency, errors, and result retrieval.
- [Signed job webhooks](webhooks.md): owner endpoints, content-free events, signature
  verification, retries, and private receivers.
- [Command-line interface](cli.md): stable output, profiles, remote command families, and local
  operational commands.
- [MCP server](mcp.md): connect a local stdio client to scoped conversion and template tools.
- [Python distribution](python-distribution.md): base installation, optional dependency groups,
  public imports, and package verification.
- [Template administration](templates.md): immutable versions, visibility, preferences, fallback,
  archive, restore, and deletion.
- [Account and template UI](administration-ui.md): administrator workflows in the browser.
- [Operations](operations.md): readiness, metrics, logs, queue handling, retention, and safe drain.
- [Configuration reference](configuration.md): exact environment settings, defaults, and
  cross-field constraints.
- [Storage profiles](storage-profiles.md): standalone SQLite/filesystem and distributed
  PostgreSQL/S3-compatible storage.
- [Backup and recovery](recovery.md): consistent backup sets, restore exercises, RPO, and RTO.
- [Container deployment](container-deployment.md): runtime modes, Kubernetes fragments, rootless
  hardening, TLS, secrets, network policy, and immutable images.
- [Architecture](architecture.md): component boundaries, data flow, security, and profile topology.
- [Local development](local-development.md): toolchain, tests, CI, and dependency changes.
- [Agent workflow](agent-workflow.md): repository-specific process for automated contributors.
- [Release process](releasing.md): versioning, publication, provenance, and post-release checks.
- [Upgrade and rollback](upgrading.md): supported transitions, backups, schema handling, and
  configuration migration.
- [Changelog](../CHANGELOG.md): released user-visible, operational, security, and compatibility
  changes.
- [Security policy](../SECURITY.md): private reporting, supported releases, and disclosure.
- [Support policy](../SUPPORT.md): help channels, safe diagnostic information, and support scope.
- [Reverse-conversion broker](reverse-broker-deployment.md): experimental document-to-Markdown
  isolation, worker transport, and operational boundaries.

Format-specific and security details are documented in [conversion jobs](jobs.md),
[authentication](authentication.md), [resource policy](resource-policy.md),
[observability](observability.md), [archives and images](archive-images.md),
[Pandoc DOCX](pandoc-docx.md), [Mermaid](mermaid.md), [PDF conversion](pdf-conversion.md),
[HTML and ODT outputs](html-odt-outputs.md), and
[Word templates and fonts](word-templates-fonts.md).

Release-readiness work uses the executable
[cross-surface qualification matrix](archive/evidence/t50-cross-surface-qualification.md), which records
the exact commands, prerequisites, artifacts, and residual limitations without selecting a release
version.

See the [documentation archive](archive/index.md) for completed qualifications and migration records.

The [product specification](product-specification.md) is normative for product, architecture,
security, deployment, and acceptance decisions. The guides explain the implemented system; they do
not replace that specification or approve values that section 14 leaves unresolved.
For current delivery work, see the
[Linear project](https://linear.app/g1lom/project/markdown-to-docx-and-pdf-converter-3724edb949f9)
and the repository ticket mirrors in `tickets/`.
The non-normative [delivery history](delivery-history.md) records completed delivery order, dated
owner decisions, release narratives, and the complete historical ticket table.
