# Signed job webhooks

Webhooks notify an HTTPS endpoint you control when one of your forward conversion jobs reaches a
terminal state. They are optional, disabled by default, and owned per user: you manage only your
own endpoints, and an endpoint receives only events for jobs you own. Reverse conversion and
Composer never emit webhooks.

The operator enables the feature with `MARKWEAVE_WEBHOOKS_ENABLED=true` and an external key file.
The [configuration reference](configuration.md#optional-signed-webhooks) lists every setting.
While the feature is disabled, `GET /api/v1/webhooks` returns `{"enabled":false,"endpoints":[]}`
and every other webhook route returns `403 WEBHOOKS_DISABLED`.

## Events and payload

| Event type | Sent when |
| --- | --- |
| `conversion.succeeded` | A forward conversion job succeeds. |
| `conversion.failed` | A forward conversion job fails. |
| `conversion.cancelled` | A forward conversion job is cancelled. |
| `webhook.test` | You request a test ping for the endpoint. |

The body is compact JSON with exactly these fields and never contains document content, file
names, template names, user details, or download links:

```json
{"type":"conversion.failed","job_id":"0b9d4c1e-6b3f-4f1c-9a54-3e2f0d7e8a11","kind":"conversion","state":"failed","error_code":"pandoc_failure","occurred_at":"2026-12-06T12:30:15Z"}
```

`error_code` is set only for `conversion.failed`. A test ping has `job_id`, `state`, and
`error_code` set to `null` and `kind` set to `test`. Fetch the job with the API, using a token
with the `conversions` scope, when you need more than its state.

Each event is recorded in a transactional outbox in the same database transaction that commits
the terminal job state, so a committed state is never lost and a rolled-back one is never sent.
Delivery is at least once: the same event can arrive more than once. Deduplicate on the
`webhook-id` header, which is stable for one job and event type, including manual redeliveries.

## Signature

Markweave follows [Standard Webhooks](https://www.standardwebhooks.com/). Each request carries:

| Header | Content |
| --- | --- |
| `webhook-id` | Message identifier, `msg_` followed by 32 hexadecimal characters. |
| `webhook-timestamp` | Unix time of this attempt, in seconds. |
| `webhook-signature` | One or two space-separated `v1,<base64>` signatures. |

The signature is the Base64-encoded HMAC-SHA256 of `{webhook-id}.{webhook-timestamp}.{body}`,
keyed by the Base64-decoded part of the `whsec_` secret. Always verify against the raw request
bytes, before parsing JSON, with a constant-time comparison, and reject timestamps more than five
minutes away from your clock. Any official Standard Webhooks library works. A minimal
standard-library Python receiver check:

```python
import base64
import hashlib
import hmac
import time


def verify(secret: str, headers: dict[str, str], body: bytes) -> None:
    """Raise ValueError unless the request was signed with ``secret``."""

    message_id = headers["webhook-id"]
    timestamp = headers["webhook-timestamp"]
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > 300:
        raise ValueError("stale or invalid timestamp")
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{message_id}.{timestamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest())
    for candidate in headers["webhook-signature"].split(" "):
        version, _, signature = candidate.partition(",")
        if version == "v1" and hmac.compare_digest(signature.encode(), expected):
            return
    raise ValueError("no matching signature")
```

## Managing endpoints

Endpoint routes accept a session with CSRF protection or a Bearer API token with the `webhooks`
scope. The [API guide](api-guide.md#webhooks) lists the routes.

- **Create** with `POST /api/v1/webhooks` and `{"url":"https://hooks.example.com/markweave"}`.
  The response contains the signing secret once and is marked `no-store`. Store it in your
  receiver's secret store. Markweave stores the URL and the secret encrypted with the operator
  key and shows only the endpoint origin afterwards. A query string is kept and sent, but never
  displayed or logged; prefer the signature to a token in the URL.
- **Rotate** with `POST /api/v1/webhooks/{endpoint_id}/rotate-secret`. The response contains the
  new secret once. For the next 24 hours every request is signed with both the new and the
  previous secret, so you can deploy the new secret without dropping messages. Another rotation
  is refused with `409 WEBHOOK_ROTATION_IN_PROGRESS` until that window closes.
- **Emergency rotation**: if a secret leaks, revoke it in the receiver at once, then delete the
  endpoint and create a new one. Deletion stops new attempts with the old secrets, but an attempt
  already in progress may still arrive signed with them.
- **Disable or enable** with `PATCH /api/v1/webhooks/{endpoint_id}` and `{"enabled":false}`.
  Events for a disabled endpoint are not queued, and queued deliveries are discarded.
- **Delete** with `DELETE /api/v1/webhooks/{endpoint_id}`. Its delivery history is deleted too.
- **Test** with `POST /api/v1/webhooks/{endpoint_id}/test`, which queues a `webhook.test` ping.
  Test pings and redeliveries are refused with `409 WEBHOOK_BACKLOG` while the endpoint already
  has 10 unfinished deliveries.
- **Inspect** recent attempts with `GET /api/v1/webhooks/{endpoint_id}/deliveries`. Records show
  the event type, job ID, state, attempt count, last HTTP status, and a stable error code.
- **Redeliver** a finished delivery with
  `POST /api/v1/webhooks/{endpoint_id}/deliveries/{delivery_id}/redeliver`. It queues a new
  delivery with the same `webhook-id` and body, signed with the current secrets.

The operator sets the endpoint limit per user (10 by default).

## Delivery and retries

The API process delivers webhooks; conversion workers and document engines never open network
connections. Keep UTC wall clocks synchronized on every host that runs a Markweave API replica
or forward worker. The dispatcher compares persisted delivery deadlines with its host clock,
and forward workers create outbox entries when jobs finish. Clock skew can cause a different
replica to reclaim an active delivery early or delay one that is due. Verify time synchronization
before enabling webhooks and monitor it across those hosts.

Each attempt:

1. resolves the endpoint host again and refuses the attempt when any answer is loopback,
   link-local, cloud metadata, multicast, reserved, documentation, translation, or another
   special-purpose address, or a private address outside the operator's allowed networks;
2. connects to the checked address only, verifies TLS for the endpoint host name, and sends one
   `POST` with `Content-Type: application/json` and `User-Agent: Markweave-Webhooks/1`;
3. stops after 10 seconds and reads at most 1 KiB of the response, which is discarded.

| Result | Outcome |
| --- | --- |
| Any `2xx` status | Delivered. |
| `408`, `429`, any `5xx`, timeout, connection or TLS failure | Retried. |
| Any redirect | Failed without retry (`redirect`). Redirects are never followed. |
| Any other status | Failed without retry (`http_status`). |
| Refused destination or URL no longer allowed | Failed without retry (`destination_not_allowed`). |

Retries wait 10 seconds, 1 minute, 5 minutes, 30 minutes, 2 hours, 6 hours, and 15 hours, for at
most eight attempts in about 24 hours. A delivery still pending three days after it was queued is
discarded as `expired`. When every attempt to an endpoint has failed for three days, Markweave
disables it with reason `failures` and writes an audit entry; re-enable it after fixing the
receiver. Any successful delivery resets that failure window, and so does a quiet day: a failure
24 hours or more after the previous one starts a new window.

An endpoint has at most one attempt in flight, and owners take turns for the delivery slots, so
one owner's slow or numerous endpoints cannot hold every slot while other owners wait. Equal turns
go to the owner served least recently. A new endpoint counts as served when it is created, so
deleting and recreating an endpoint never moves its owner ahead. Deliveries that are discarded
or expired take no delivery slot.

Deliveries are leased, so several API replicas or a restart never send the same attempt twice in
parallel. An attempt that can no longer finish within its lease returns to the queue unsent. A
delivery interrupted or still queued at shutdown also returns to the queue, and neither case
consumes an attempt. A failed cleanup run never stops deliveries.
Finished delivery records are kept for seven days by default.

## Private receivers

By default, endpoints must use HTTPS on port 443 and resolve only to public addresses. The
operator can allow specific private CIDRs, additional ports, a private CA bundle, a host name
allowlist, and plain HTTP within a subset of the private CIDRs. Loopback, link-local, cloud
metadata, multicast, reserved, unspecified, shared, benchmarking, and documentation addresses can
never be allowed, including their IPv4-mapped and other IPv6 transition forms. Every attempt
resolves the host again and checks each answer, so a DNS answer that changes between attempts
cannot reach a refused address.

## Audit and logs

Endpoint creation, deletion, enabling, disabling, automatic disabling, secret rotation, test
pings, and redeliveries are recorded in the durable audit with the endpoint ID only. Delivery
logs use the `webhook_delivery_succeeded`, `webhook_delivery_retry_scheduled`,
`webhook_delivery_failed`, and `webhook_endpoint_auto_disabled` events with the endpoint ID and an
error code. Endpoint URLs, host names, secrets, payloads, and response bodies never appear in
logs, audit details, or error responses.
