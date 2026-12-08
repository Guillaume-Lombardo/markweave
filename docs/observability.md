# Observability, audit, and readiness

## Correlation and JSON logs

Every HTTP response carries a fresh server-generated UUID in `X-Correlation-ID`. Caller-supplied
header text never influences that value, even when it is a syntactically valid UUID or looks like a
safe opaque token. It is neither logged nor persisted and is never reflected. Job submission stores
only the generated identifier with the durable queue row, so an external or embedded worker restores
the same server correlation context after a restart or cross-process claim. Clients correlate a
request by reading the response header rather than choosing the identifier.
The OpenAPI response schema declares this header and its UUID format for every documented status.

Application events use one-line JSON. The fixed schema includes timestamp, level, event,
correlation identifier, and selected stable identifiers or low-cardinality state fields. The
logger does not accept document content, uploaded filenames, credentials, arbitrary request data,
exception text, storage keys, SQL parameters, or local paths. Request-completion logs include only
method, status, duration, and correlation. Job lifecycle logs may include job, owner, immutable
template-version, and worker identifiers so an authorized operator can follow durable execution.
Event names are fixed. UUID fields must be canonical UUID strings; worker identifiers are limited
to 64 ASCII letters, digits, underscores, or hyphens; methods, states, steps, operations, and error
codes use fixed vocabularies; and numeric fields are finite and bounded. Unsafe direct logging
values are omitted and an unsafe event is replaced, while the application logging API rejects an
invalid value before it reaches a handler.

## Metrics

`GET /metrics` returns Prometheus text format without user, job, template, filename, path, or
correlation labels. Queue gauges come from one aggregate metadata query and do not materialize job
rows. The endpoint exposes:

- `md_converter_queue_depth` and `md_converter_queue_oldest_age_seconds`;
- `md_converter_active_jobs`;
- `md_converter_reversion_queue_depth`,
  `md_converter_reversion_queue_oldest_age_seconds`, and
  `md_converter_reversion_active_jobs` for the distinct reverse queue;
- `md_converter_shared_capacity_used`, the queued-plus-running admission usage across both job
  families;
- `md_converter_reversion_proof_blocked_attempts`,
  `md_converter_reversion_proof_ack_backlog`, and
  `md_converter_reversion_reconciliation_pending` for content-free reverse safety backlogs;
- `md_converter_reversion_runtime_enabled`, `md_converter_reversion_broker_ready`,
  `md_converter_reversion_reconciliation_ready`, and `md_converter_reversion_degraded` for the
  process-local reverse execution state;
- `md_converter_reversion_broker_fault`, `md_converter_reversion_reconciliation_fault`, and
  `md_converter_reversion_runtime_fault` as mutually exclusive content-free fault scopes;
- `md_converter_reversion_job_failures_total` for terminal job failures, including
  `lease_recovery_exhausted` when a reverse job reaches its configured recovery limit, and
  `md_converter_reversion_runtime_faults_total` for retryable infrastructure/runtime faults;
- `md_converter_reversion_worker_retries_total`, `md_converter_reversion_recoveries_total`, and
  `md_converter_reversion_expirations_total`; recovery counts only jobs actually requeued, not
  intermediate proof acknowledgements or jobs that exhaust their recovery limit;
- `md_converter_reversion_operation_duration_seconds_count` and `_sum`, labelled only by the
  closed operations `reversion_reconciliation`, `reversion_recovery`, `reversion_claim`, and
  `reversion_cleanup`;
- `md_converter_reversion_reconciliation_successes_total`, which counts only reconciliation steps
  whose broker exchange completed without error; the reconciliation duration count also includes
  failed steps, so this counter is the success-only readiness signal;
- `md_converter_job_step_duration_seconds_count` and `_sum`, labelled only by the fixed step;
- `md_converter_job_failures_total`, labelled by stable safe error code, including
  `lease_recovery_exhausted` when a forward job reaches its configured recovery limit;
- `md_converter_job_saturation_total`, labelled `owner` or `global`;
- `md_converter_job_recoveries_total`, which excludes jobs that exhaust their recovery limit;
- `md_converter_job_expirations_total` and `md_converter_worker_retries_total`;
- request totals and duration sums labelled only by HTTP method and status.

Counters are process-local and reset on process restart. Durable job state remains authoritative;
queue depth, age, and active-job gauges are recomputed from the selected SQLite or PostgreSQL
profile for every scrape. Distributed deployments aggregate process-local counters in the metrics
backend and must not sum the database-derived gauges across API replicas.

The original queue gauge names retain their forward-conversion meaning for dashboard compatibility.
Reverse gauges use dedicated names rather than a user-controlled or content-derived label. A proof
is counted as blocked only after its durable attempt lease has expired with a create intent and no
termination proof. The acknowledgement backlog combines durable attempt and orphan proofs that have
not yet been acknowledged. Reconciliation pending counts only durable broker-principal rows that
are incomplete or retain a reconciliation lease token, including an expired token awaiting safe
takeover; zero principals therefore remains neutral for a forward-only
deployment and does not claim that a reverse broker is ready. These gauges contain no owner, job,
attempt, unit, filename, format, digest, path, or document label.

Each external-worker process must run the lifecycle returned by
`AppComponents.build_external_worker_runtime`, not the bare loop. It binds a process-local HTTP
listener at `MARKWEAVE_WORKER_METRICS_BIND_HOST` and
`MARKWEAVE_WORKER_METRICS_PORT`, serves only `GET /metrics`, and starts and stops with the worker
loop. `MARKWEAVE_WORKER_METRICS_MAX_CONNECTIONS` fixes request concurrency,
`MARKWEAVE_WORKER_METRICS_OBSERVATION_LIMIT` separately caps simultaneous queue queries,
`MARKWEAVE_WORKER_METRICS_ACCEPT_QUEUE_SIZE` bounds the kernel accept queue, and
`MARKWEAVE_WORKER_METRICS_REQUEST_TIMEOUT_SECONDS` applies both one absolute
request-line/header deadline and the queue-observation database budget. PostgreSQL applies a
statement timeout and bounded pool checkout; SQLite applies an interruptible progress deadline.
Listener shutdown first rejects new observations, then interrupts active driver calls before
joining its fixed worker pool, so a blocked scrape cannot leak a request thread or hold shutdown
open indefinitely. The listener releases a request's admission slot before sending the prepared
response, so a client can reconnect as soon as it finishes reading. The same fixed pool performs
the writes, and the admission limit also bounds requests queued behind those writes. Saturated
connections receive a content-free `503`. During shutdown, queued connections close without
starting a new request. Bind and scrape failures are content-free and never expose provider
details. API and worker counters are intentionally separate process series; this surface does not
claim in-process or cross-replica aggregation. The `external-worker` entrypoint uses this lifecycle.

The application factory owns the main, readiness, and observation database engines it constructs.
Assembly registers each engine for reverse-order cleanup immediately and transfers ownership only
after every component is ready, so migration, validation, reclamation, or later construction
failures cannot leak a partially assembled engine set.
On shutdown it first cancels active observations, then disposes all three engines exactly once;
components supplied by an embedding caller remain caller-owned. PostgreSQL installs its session
statement timeout outside a transaction and restores the driver's prior autocommit mode, so pool
rollback cannot remove the bound and URL-level libpq options such as `search_path` remain intact.

## Audit and version traceability

`GET /api/v1/audit?offset=0&limit=50` is restricted to administrators and returns one bounded,
deterministically ordered newest-first view across immutable template and authentication audit
records. Each record includes actor, owner, operation, stable target identifier and type, target
version, optional immutable template-version identifier, administrator-intervention flag, and UTC
timestamp. Account creation, deactivation, reactivation, and password reset are committed in the
same database transaction as their content-free audit record; failed and unauthorized mutations
create no record. Bootstrap administrator creation is recorded once without being classified as
an administrator intervention. Audit data contains no usernames, template names, descriptions,
filenames, hashes, passwords, document bytes, or credentials. Both audit tables share the existing
365-day retention and one combined oldest-first cleanup query. A single global transaction lock
serializes cooperating PostgreSQL cleaners; the combined query applies one limit across both tables
and deletes only those selected rows, rather than locking or materializing one limit per table.
Direct updates and deletes are rejected. The cleanup transaction creates an uncommitted guard row,
deletes its globally selected candidates, removes the guard, and commits immutable content-free
cleanup evidence atomically. SQLite uses the same guard contract under its serialized write
transaction.

Conversion status exposes `template_mode`; versioned jobs also expose their immutable
`template_version_id`, while Pandoc-default jobs expose null template identifiers. Status includes
the sorted converter, Pandoc, Mermaid CLI, Chromium, and LibreOffice versions and the durable
correlation identifier used by the worker. These values identify the execution inputs without
exposing stored content or storage locations.

## Readiness

`GET /health/ready` never runs a conversion, reads an upload, or invokes a document engine. The
standalone profile performs one `SELECT 1` and one local object-root access check. The distributed
profile performs one `SELECT 1` and one S3-compatible `HeadBucket`. Readiness owns separate database
and S3 clients: migrations and normal SQL/object operations retain their normal pool, timeout, and
retry behavior, and each normal PostgreSQL connection attempt is bounded by
`MARKWEAVE_DATABASE_CONNECT_TIMEOUT_SECONDS`. Only the readiness database client disables pool pre-ping and applies a bounded
connect/statement budget; only the readiness S3 client disables retries and applies bounded
connect/read budgets. These probe-only clients use the required positive finite
`MARKWEAVE_READINESS_TIMEOUT_SECONDS`; S3 readiness disables retries so one probe remains one
bounded provider operation. Any component failure returns the stable content-free `NOT_READY`
response. Liveness remains independent at `GET /health/live`.

Reverse execution is optional and does not change this global readiness contract:
`/health/ready` remains ready while the forward database and object-store path is healthy. An
enabled reverse worker starts degraded until authenticated broker reconciliation reaches a fixed
point. Broker, reconciliation, and runtime faults are exposed separately by the process-local
metrics above and by closed-vocabulary JSON state-change, failure, retry, recovery, expiration, and
duration events. This keeps healthy forward capacity available during a reverse outage while making
the degradation explicit. Distributed API-only processes report reverse runtime disabled; the
external worker's independently scraped metrics surface is authoritative for its broker state.

## Operational verification

Final-image tests run standalone and distributed deployments and verify API metrics, isolated
readiness success and failure, account audit mutations and authorization failures, and a separately
scrapeable external-worker listener that stops with its worker. Recovery exercises must additionally
verify readiness and preserve audit ordering and retention across backup and restore.
The final-image metrics smoke requires every reverse/shared gauge name. T71's assembled
SQLite/PostgreSQL integration contract exercises nonzero queue and safety transitions; T73 owns the
complete final-image reverse fault-state and recovery matrix once the public reverse-attempt image
is available.
