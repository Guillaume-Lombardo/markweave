# Container deployment

The final UBI 9/Python 3.14 image is built with `scripts/container/build.sh`. The build pins the
base manifest, every downloaded engine archive, the Google signing key and Chrome RPM signature,
the Mermaid npm graph, the `uv` binary, and the Python lock. The build records the complete
resolved RPM inventory in `/opt/md-converter/rpm-inventory.txt` with epoch, version, release,
architecture, and license. UBI repositories resolve live RPM versions. The image build compares
the sorted package name, architecture, and license rows with
`container/rpm-package-licenses.txt`, including duplicate rows. Version changes can pass this
comparison. Added or missing packages, architecture changes, and license changes require review
and an explicit baseline update. Supply-chain CI scans the resolved image for fixable Critical
vulnerabilities.
Use `SOURCE_DATE_EPOCH` only when intentionally producing a new reviewed image identity; the
default is fixed for reproducibility. Every build helper first acquires its digest-pinned base
images through `scripts/container/pull-base-images.sh`, which retries transient registry transport
failures with bounded backoff and verifies each digest, and then builds with `--pull=never`; the
frontend image uses `scripts/container/build-frontend.sh` for the same contract.

The build helper keeps the official LibreOffice RPM archive in
`${XDG_CACHE_HOME:-$HOME/.cache}/markweave/toolchain` by default. It verifies the reviewed SHA-256
on every use and downloads from the publisher only when the exact regular cache file is absent.
Set `MARKWEAVE_TOOLCHAIN_CACHE_DIRECTORY` to select another private cache directory. The archive is
passed to Podman as a read-only named build context, so it is not copied into an image layer. CI
uses the same contract for separate checksum-keyed RPM and DEB caches; untrusted runs restore only,
and only a trusted push to `main` may populate them.

The entrypoint performs the hardened runtime preflight and then executes the installed `markweave`
program without translating or restricting its arguments. The default command is `markweave serve`:
it serves HTTP with the embedded worker for the one-replica standalone profile and without an
embedded worker for the distributed profile. Distributed worker containers use `markweave worker`.
Command overrides can invoke `doctor`, `migrate`, `backup`, `restore`, or any supported HTTP client
command through the same entrypoint. Container-only `api`, `embedded-worker`, and `external-worker`
commands are not part of this image contract.

Every mode refuses UID 0, non-empty effective or bounding capabilities, absent
`no-new-privileges`, a writable root, or missing dedicated `/tmp`, `/work`, and `/dev/shm` mounts.
Run as an arbitrary platform-assigned UID in group 0. Never grant a capability, privileged mode,
host networking, an unconfined seccomp profile, or Chrome's `--no-sandbox` flag. `/tmp` and
`/dev/shm` are bounded memory volumes. `/work` is a bounded disk-backed ephemeral volume in the
deployment examples. `/data` is mounted only for standalone persistence.

## Profiles and resource policy

`deploy/standalone.yaml.example` runs one `serve` replica with a ReadWriteOnce `/data`
claim. `deploy/distributed.yaml.example` separates `serve` API and `worker` deployments and expects
PostgreSQL plus an AWS S3-compatible store. RustFS is the test implementation in
`deploy/rustfs-ci.yaml`; there is no RustFS-specific application API.

The repository's public Compose quickstart pins the matched backend and Next.js frontend
images by their verified registry digests. The backend starts its standalone role with
`markweave serve`; the same-origin router exposes the browser and API routes. The deployment
examples use `markweave serve` for API roles and `markweave worker` for distributed workers.

Protected release run `38223418529` published the schema-2 `0.7.5` set from source
`d54a9c5f9440205bc415e7a49c4583f502392c29`. Its public registry manifest digests are:

- backend: `sha256:237597e5aee89a744f29027e3ad0e10845296f435da8902d1ee5af2b7f591677`;
- frontend: `sha256:f628055556c61b04cfbd3202e32464ad38719d7b057ea87ed9b249e44c6d01ce`;
- reverse attempt: `sha256:104d35de4f75459ed5bab4583a5fc472d521247cc23a339ed9b8995296ec97bc`.

No `0.7.4` image exists; see the
[0.7.4 incident record](archive/evidence/release-migration-history.md#incomplete-074-container-release).
The previous `0.7.3` receipts are retained in the
[release history](archive/evidence/release-migration-history.md#release-incidents-and-receipts-through-073).

The ordinary quickstarts remain reverse-disabled. Configure the reverse-attempt digest only in the
documented native-broker deployment; do not add the broker or its runtime socket to Compose.

The examples are workload fragments, not complete production stacks. They deliberately contain
`${...}` placeholders. Render them only after supplying every
approved value. `WORKER_MEMORY_BUDGET_BYTES` and `WORKER_EPHEMERAL_STORAGE_BUDGET_BYTES` appear both
in the application configuration and the worker resource limits so the approved values are enforced
without unit conversion. Do not introduce example values as production defaults. The Localhost
Chrome seccomp profile is `toolchain/document-engines/chrome-seccomp.json`; install that exact reviewed file
on each worker node before applying a manifest. OpenShift validation remains deferred, so these
manifests do not claim OpenShift compatibility.

Local ClamAV is the default upload-scanning boundary. Its external `clamd` service is selected
through `MARKWEAVE_CLAMAV_HOST`, port, and timeout, and its unavailability remains fail-closed.
Set `MARKWEAVE_MALWARE_SCANNING_MODE=trusted-upstream` only when an upstream proxy scans every
conversion and template upload before forwarding and default-deny network policy makes direct or
alternate application access impossible. This mode makes no ClamAV connection and logs a startup
warning; it is not a general-purpose antivirus-disable switch.

The operator must supply Services, ingress or routes, default-deny NetworkPolicies with explicit
allowances, ConfigMaps, Secrets, and either ClamAV or the complete trusted-upstream boundary. A
distributed deployment also needs PostgreSQL and an S3-compatible store. Permit inbound API and
metrics-scraper traffic and only the required DNS, selected scanner boundary, PostgreSQL, and S3
egress. Input validation still forbids document-controlled remote access; do not grant general
Internet egress to API or worker pods. The application keeps no durable quarantine.

Credentials and the initial administrator password belong in a Secret, never a ConfigMap, manifest,
command line, or image. Inject them by the platform's secret mechanism and apply least-privilege
database and bucket credentials. Rotate the bootstrap administrator password after first sign-in.
The image also requires explicit conversion limits for archive compression, image dimensions and
SVG structure, Mermaid source/output dimensions, PDF structure, and cancellation polling. Configure
the locked `mmdc`, Chromium, Pandoc, LibreOffice, and font-manifest paths; none of these limits is an
implicit production recommendation.

The complete environment inventory and cross-field constraints are in
[configuration.md](configuration.md).

## TLS and public origin

Terminate TLS before authenticated browser traffic reaches the application. The runtime starts
Uvicorn with proxy-header trust disabled, so `Forwarded` and `X-Forwarded-*` headers do not define
the security origin. For an HTTPS-terminating proxy, set `MARKWEAVE_PUBLIC_ORIGIN` to the exact
browser-visible origin, for example `https://converter.example.invalid`; an explicit non-default
port is permitted, but paths, queries, fragments, and user information are rejected. Origin checks
then compare against that configured value. When the setting is absent, they use the direct ASGI
request scheme, host, and port, which is suitable for direct or end-to-end TLS where those values
already match the browser origin.

Do not weaken Origin, CSRF, or Secure-cookie controls and do not enable broad proxy-header trust as
a substitute. Restrict accepted hostnames at the ingress, forward only to the service, and keep the
API unreachable over unintended plaintext paths.

When OIDC single sign-on is enabled, rate-limit the unauthenticated sign-in start,
`GET /api/v1/auth/oidc/login`, per client at the ingress. Markweave bounds pending SSO flows
globally and replaces the oldest ones at the bound; it cannot apply a per-client bound because it
does not trust proxy headers. See
[OpenID Connect single sign-on](authentication.md#openid-connect-single-sign-on).

The repository's `quickstart-simple.sh up --insecure` mode is an explicit exception for temporary
loopback-bound SSH-tunnel evaluation. It disables both local malware scanning and login-origin
validation and is therefore prohibited behind an ingress, reverse proxy, or any production or
network-accessible endpoint.

## Serving under a path prefix

Set `MARKWEAVE_PUBLIC_BASE_PATH` to publish Markweave below a path such as
`https://apps.example.invalid/markweave` instead of at the root of its own host. Leave it empty,
the default, for a root deployment. The same published frontend image serves both forms, so a
prefix needs no rebuild.

Give the API, the frontend, and the router the same value. The value must start with `/`, must
not end with `/`, and may contain only `/`-separated segments of letters, digits, `-`, and `_`,
up to 128 characters. A query, a fragment, `..`, an empty segment, or a first segment that the
application serves itself, such as `/api` or `/login`, is rejected at startup by all three
processes. `MARKWEAVE_PUBLIC_ORIGIN` stays the scheme, host, and port only.

Under a prefix:

- every page, asset, API call, redirect, `Location` header, OpenAPI document, and health path is
  served and emitted below the prefix; OpenAPI lists the prefix as its server URL;
- the session, CSRF, and SSO flow cookies carry `Path=<prefix>`, so the browser does not send
  them in requests to other applications on the same host. The CSRF and SSO flow cookies become
  `__Secure-md_converter_csrf` and `__Secure-markweave_oidc`, because `__Host-` cookies
  require `Path=/`. A `__Host-` `MARKWEAVE_SESSION_COOKIE_NAME` is rejected with a prefix.
  When the browser also holds a same-name cookie with `Path=/`, for example from an earlier root
  deployment, Markweave uses the one scoped to the prefix, which the browser sends first;
- the OIDC redirect URI becomes `<public origin><prefix>/api/v1/auth/oidc/callback`. Register
  that exact URI with the identity provider.

Changing the prefix of a running deployment changes the cookie names and paths. Users sign in
again, and the identity provider needs the new redirect URI.

A path prefix is not a security boundary. The browser's same-origin policy ignores paths, so a
script from any application on the same origin can call Markweave's API with the user's session,
open a Markweave page, and read its cookies, including the CSRF cookie. `Path` only keeps the
cookies out of the other applications' server requests. Share a host only with applications that
you trust as much as Markweave, and use a dedicated host otherwise.

Only `__Host-` cookies are safe from a sibling subdomain, and they require `Path=/`. A sibling
subdomain served over HTTPS can set any other cookie with a parent `Domain` and a path under the
prefix, and the browser sends that cookie first. Under a prefix, it can therefore plant the SSO
flow cookie or the session cookie, signing a victim in as the attacker's account (login CSRF) or
locking the victim out until the planted cookie expires. The `__Secure-` prefix does not prevent
this: it only stops cookies from being set over plain HTTP. A planted CSRF cookie is harmless,
because the server compares the header with a digest bound to the session. Do not run untrusted
sibling subdomains under the same parent domain, and set
`MARKWEAVE_SESSION_COOKIE_NAME=__Secure-md_converter_session` so that the session cookie is never
sent or set over plain HTTP. Only a dedicated host closes the sibling-subdomain gap under a
prefix. A root deployment keeps the `__Host-` CSRF and SSO flow cookies and can also set
`MARKWEAVE_SESSION_COOKIE_NAME=__Host-md_converter_session`.

The reverse proxy may either forward the prefix or strip it. The router accepts both forms of
every request and forwards the prefixed path to the frontend and to FastAPI. Route only the
prefix and its descendants to Markweave, and keep the router's `PUBLIC_HOSTS` equal to the
browser-visible host.

The frontend container writes a prefixed copy of its page build, about 6 MB, to its
memory-backed `/tmp` at startup. The default `/tmp` budgets cover it.

### Compose

```bash
MARKWEAVE_PUBLIC_ORIGIN=https://apps.example.invalid \
MARKWEAVE_PUBLIC_BASE_PATH=/markweave \
MARKWEAVE_ROUTER_PUBLIC_HOST=apps.example.invalid \
docker compose up -d
```

`compose.yaml` passes `MARKWEAVE_PUBLIC_BASE_PATH` to the API, the frontend, and the router.

### Kubernetes

Replace the `${MARKWEAVE_PUBLIC_BASE_PATH}` placeholder in the profile manifest and in
`deploy/frontend.yaml.example` with the prefix, or with an empty string for the root. Route
the prefix to the router Service at the ingress:

```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: md-converter
spec:
  rules:
    - host: apps.example.invalid
      http:
        paths:
          - path: /markweave
            pathType: Prefix
            backend:
              service:
                name: md-converter-router
                port: {number: 8443}
```

`pathType: Prefix` matches `/markweave` and `/markweave/...` but not `/markweave2`. The router
serves TLS on port 8443; configure the ingress controller's backend protocol accordingly.

### Caddy

Forward the prefix:

```caddyfile
apps.example.invalid {
	@markweave path /markweave /markweave/*
	handle @markweave {
		reverse_proxy https://md-converter-router:8443
	}
}
```

Or strip it with `handle_path`, which removes the matched prefix:

```caddyfile
apps.example.invalid {
	handle_path /markweave* {
		reverse_proxy https://md-converter-router:8443
	}
}
```

Use `handle_path /markweave*` only when no other application on the host uses a path that
starts with `/markweave`; otherwise prefer the first form. The final-image E2E runs both modes
behind Caddy.

These examples reach the Kubernetes router over TLS; configure the proxy to trust its
certificate. The Compose router listens on plain HTTP on loopback.

### nginx

Forward the prefix; a `proxy_pass` URL without a path keeps the request URI unchanged:

```nginx
location ~ ^/markweave(/|$) {
    proxy_pass https://md-converter-router:8443;
    proxy_set_header Host $host;
    client_max_body_size 5m;
}
```

Or strip it before proxying:

```nginx
location ~ ^/markweave(/|$) {
    rewrite ^/markweave/?(.*)$ /$1 break;
    proxy_pass https://md-converter-router:8443;
    proxy_set_header Host $host;
    client_max_body_size 5m;
}
```

Keep `client_max_body_size` at or above the router's `ROUTER_REQUEST_MAX_BYTES`. The nginx
examples are not exercised by the automated tests.

### Proxy access logs

Markweave removes the query of the OIDC callback from its own access log, but the reverse proxy
logs the full request, including the single-use authorization `code` and the `state`. Omit that
query from the proxy log. In Caddy, add a `log` directive with a filter to the site:

```caddyfile
log {
	format filter {
		request>uri query {
			delete code
			delete state
		}
	}
}
```

In nginx, log `$uri`, which has no query, instead of `$request` or `$request_uri`:

```nginx
log_format markweave '$remote_addr [$time_local] "$request_method $uri" $status';
access_log /var/log/nginx/markweave.log markweave;
```

## Immutable rollout

Deploy an approved registry digest such as `registry.example/image@sha256:...`, never a mutable tag.
Record the digest with the rendered configuration and backup/recovery evidence. Install the exact
reviewed Localhost Chrome seccomp profile on every eligible worker node before scheduling a worker;
the API-only distributed deployment uses RuntimeDefault. Resolve every resource placeholder and
make `/work` a bounded disk-backed ephemeral volume while `/tmp` and `/dev/shm` are bounded memory
volumes.

Use the drain procedure in [operations.md](operations.md) before disruptive standalone changes and
before a distributed change requiring storage quiescence. Roll back by digest and compatible
configuration; never rebuild an old tag and call it the same release. Back up and restore according
to [recovery.md](recovery.md).

## Verification and supply chain

Run:

```bash
bash scripts/container/build.sh localhost/md-converter:t20
bash scripts/container/smoke.sh localhost/md-converter:t20
bash scripts/container/api-smoke.sh localhost/md-converter:t20
bash scripts/container/distributed-api-smoke.sh localhost/md-converter:t20
bash scripts/container/supply-chain.sh localhost/md-converter:t20 artifacts/container
```

The smoke harness uses real rootless Podman, an arbitrary UID supported by the host subordinate-ID
map, the reviewed Chrome seccomp profile, read-only root, no capabilities, `no-new-privileges`, and
bounded cgroups and writable areas. It executes Pandoc, sandboxed Mermaid/Chrome, and LibreOffice.
The standalone smoke starts the embedded worker on the image's SQLite 3.34 runtime and performs
real authenticated template publication plus DOCX, PDF, and combined asynchronous conversions. It
polls jobs, inspects OpenXML/PDF/combined bytes and canonical traceability sidecars, and verifies
source mismatch and forbidden-suffix failures. The distributed smoke repeats that workflow through
PostgreSQL, RustFS, a worker-free API, and an external worker; it also verifies the worker metrics
listener and a clean SIGTERM exit. A protocol-faithful clean-only INSTREAM sidecar permits positive
uploads; dedicated tests retain clean, malware, unavailable, and malformed ClamAV coverage. The
final-image E2E suite adds three-user, two-profile recovery and concurrency coverage.

The supply-chain command downloads SHA-locked Syft and Grype releases, writes CycloneDX and SPDX
JSON SBOMs, retains the complete fixed and unfixed Grype report, and separately fails on Critical
findings with an available fix. Unfixed Critical findings remain explicit and require mitigation or
rollback evidence before release; they are never silently filtered. CI retains both SBOMs, the
report, and bounded image metadata/digests for 30 days as verification evidence. Scanner databases
remain time-varying evidence: each invocation fetches the current Grype database into a private
temporary directory with bounded retries, scans only against that database with automatic updates
disabled, and never reuses it in a later invocation. Release publication, provenance, and registry attachment are covered
by [releasing.md](releasing.md).

## Production conversion runtime

The processor loads the frozen owner-scoped source and, for versioned mode, the exact verified
template version. Pandoc-default mode resolves no template. It verifies the persisted filename,
kind, size, and digest without inferring source type from content, then delegates validation,
Mermaid rendering, DOCX creation, and PDF creation to the existing bounded adapters. PDF
traceability is published as a canonical sidecar; `both` output is also a
deterministic ZIP containing `document.docx`, `document.pdf`, and `traceability.json`. Embedded
worker failure makes standalone readiness fail. External workers expose process-local metrics and
stop on SIGINT or SIGTERM. A worker observes the signal between operations. When PostgreSQL is
unreachable, a pending connection attempt ends within `MARKWEAVE_DATABASE_CONNECT_TIMEOUT_SECONDS`
(default 5 s), then the metrics listener stops within twice
`MARKWEAVE_WORKER_METRICS_REQUEST_TIMEOUT_SECONDS` plus one second. With the defaults an idle or
retrying worker exits within about 10 s. A running conversion is interrupted through the same
cancellation checks as a lost lease, so also allow for
`MARKWEAVE_TEMPLATE_ENGINE_TERMINATION_GRACE_SECONDS` when you set the termination grace period.

The UBI runtime provides SQLite 3.34.1. SQLite mutations acquire `BEGIN IMMEDIATE`, execute their
conditional update, and select the result in the same transaction; PostgreSQL keeps
`UPDATE ... RETURNING` and `SKIP LOCKED`. Tests install a SQLite 3.34 grammar guard so any emitted
`UPDATE ... RETURNING` fails even on newer developer SQLite libraries.

Build-only Corepack/pnpm tooling and their store, plus unused curl, OpenSSL, and Apache HTTPD
command-line executables, are
absent from the runtime filesystem. Required shared libraries and the complete RPM inventory remain
recorded. This reduces unused attack surface without altering the vulnerability threshold.

## Approved Next.js cutover topology

The public default pins the verified image pair in `compose.yaml`. The deployment uses a separate
frontend image and the literal one-origin routing, resource, probe, supply-chain, and rollback
contract defined in
[the reviewed Next.js migration architecture](archive/nextjs-migration-architecture.md).

The frontend uses a UBI 9 Node.js 24 builder and UBI 9 Node.js 24 minimal runtime pinned by
the reviewed Linux/AMD64 digests. The process is stateless, arbitrary-UID, read-only-root, and
capability-free, with only bounded memory-backed `/tmp`; it mounts neither `/data` nor `/work` and
receives no backend service credentials. The standalone profile adds one frontend replica, while
the distributed profile may scale frontend replicas independently. Both keep browser pages and
FastAPI behind one TLS origin.

Set `MARKWEAVE_FRONTEND_KEY` to a deployment-specific secret containing 32 random bytes encoded
in standard Base64. The Kubernetes deployment requires the `key` entry in the
`md-converter-frontend` Secret. Select the deployment namespace and create the Secret before
applying the frontend manifests. When upgrading an existing deployment, create the Secret
before applying the updated manifests.

```bash
kubectl create secret generic md-converter-frontend --from-literal=key="$(openssl rand -base64 32)"
```

The literal form puts the value in `kubectl`'s process arguments. On a shared administration
host, generate the key in a private temporary file and pass its path instead.

```bash
(
  umask 077
  key_file="$(mktemp)" || exit
  trap 'rm -f -- "$key_file"' EXIT
  key_value="$(openssl rand -base64 32)" || exit
  printf '%s' "$key_value" >"$key_file" || exit
  kubectl create secret generic md-converter-frontend --from-file="key=$key_file"
)
```

If you provision the Secret with `--from-file`, ensure the file has no trailing newline.
Kubernetes preserves it in the value, and the frontend rejects the key on startup, causing
the pods to crash-loop. See [Managing Secrets using kubectl](https://kubernetes.io/docs/tasks/configmap-secret/managing-secret-using-kubectl/).

All frontend replicas share the deployment key. Generate a separate key for each deployment.
The frontend derives the Next.js Server Actions key and separate Draft Mode values at startup.
The preview manifest is private to the frontend process UID and lives on its memory-backed
`/tmp`. A single frontend container launched directly without a configured key generates its
own keys on every start.

To rotate the key, replace the Secret's `key` value and restart all frontend replicas. During
the restart, replicas with different keys cannot accept each other's Server Action forms or
Draft Mode cookies. Once rotation completes, previously rendered forms and cookies are invalid.
Users can reload the page for a fresh form.

The public `/health/live` and `/health/ready` paths continue to reach FastAPI. Platform probes reach
the frontend's non-public `/_frontend/health/live` and `/_frontend/health/ready` paths on the
Service-only probe port 3001; the public router reaches page port 3000 only. The public router must
normalize the request target and order a content-free `404` denial for `/_frontend/health`, every
descendant, and decoded or case-varied equivalents before its frontend catch-all. Network policy
permits frontend ingress only from the public router and platform probe source. Never expose the
probe port publicly or treat frontend readiness as backend/storage readiness. T64 verifies internal
live/ready success and failure plus public denial of exact, descendant, encoded, and case-varied
paths. Deployment manifests must apply the exact initial frontend budgets from the migration
architecture and keep backend, worker, scanner, storage, and document budgets independent.

The public router strips the complete `Cookie` header before forwarding any method on any
frontend-owned route to port 3000, including named pages, `/_next/**` assets, and unknown catch-all
paths. It strips every `Set-Cookie` field from every frontend response regardless of method, status,
or content type. It preserves both directions unchanged when routing exact `/api/v1`, `/api/v1/**`,
and public operational routes directly to FastAPI. T60's routing fixture and T64's
production-router final-image tests must cover named pages, assets, unknown paths, non-GET requests,
multiple response fields, exact API-base and descendant preservation, and a representative
operational route.

The frontend uses the T60-owned `web/server.mjs` supported custom-server entry point, not Next.js
standalone output. Node rejects headers beyond 16 KiB; the server admits at most 128 simultaneous
requests, emits a zero-length `431` for header overflow and zero-length `503` responses for
saturation and drain races, and bounds SIGTERM draining to 30 seconds. The runtime therefore
contains the `.next` production build and exact
pruned production dependency graph. T60 proves the server contract in isolation and T64 repeats it
against the final rootless image.

The TLS router owns the response-wide minimum headers
`Strict-Transport-Security: max-age=31536000` and
`Permissions-Policy: camera=(), geolocation=(), microphone=(), payment=(), usb=()`. Do not add HSTS
`includeSubDomains` or `preload` without a separate domain-ownership decision. T64 verifies exact,
non-duplicated values across frontend, FastAPI, error, and download responses.
It also applies the positive `ROUTER_UPSTREAM_TIMEOUT_MS` inactivity bound to backend and frontend
relays and destroys upstream work when the downstream connection closes. The loopback Compose
candidate uses 30 seconds; production manifests require the operator to supply the reviewed value.

At release, deploy only a matched backend/frontend version pair pinned by both verified registry
manifest digests. A partial pair, mutable tag, mixed version, or frontend whose CSP/routing probes
fail is not deployable. Preserve the complete previous image set and routing manifest for rollback,
together with the profile-consistent backup. The [legacy cutover procedure](archive/evidence/release-migration-history.md#nextjs-cutover-and-legacy-rollback)
is retained as historical evidence.

## Related guidance

Use the [configuration reference](configuration.md) for exact settings, the
[recovery guide](recovery.md) before changing persistent data, and the
[upgrade guide](upgrading.md) for version transitions and rollback. The
[release process](releasing.md) defines image receipts and publication; the
[changelog](../CHANGELOG.md), [security policy](../SECURITY.md), and
[support policy](../SUPPORT.md) describe released changes and supported operations.
