# Quickstart operations

Run all commands below from the repository root. For the short first-run path, see the
[README](../README.md). These profiles are for local evaluation, not production.

## Try it locally

You need OpenSSL, `flock` from util-linux, about 6 GiB of available memory, and either Docker Engine
with Compose or rootless Podman with a working `podman compose` provider. The published Markweave
image is Linux/AMD64; native ARM is not supported. Clone the repository so Compose can use the
reviewed Chromium seccomp profile, then choose one of these local-evaluation paths.

| Path | Runtime | Command | `/work` isolation |
| --- | --- | --- | --- |
| Simple | Docker Compose | `scripts/quickstart-simple.sh up` | Named volume; no physical cap |
| Simple | Rootless Podman Compose | `MARKWEAVE_SIMPLE_RUNTIME=podman scripts/quickstart-simple.sh up` | Named volume; no physical cap |
| Trusted upstream | Rootless Podman Compose | `MARKWEAVE_SIMPLE_RUNTIME=podman scripts/quickstart-simple.sh up --trust-upstream-antivirus` | Named volume; no physical cap |
| Insecure SSH-tunnel test | Docker or rootless Podman Compose | `scripts/quickstart-simple.sh up --insecure` | Named volume; no physical cap |
| Secure | Rootful Docker Compose only | `scripts/quickstart.sh up` | Exact 256 MiB ext4 filesystem |

The simple path needs no `sudo` and is the easiest way to try Markweave:

```bash
git clone https://github.com/Guillaume-Lombardo/markweave.git
cd markweave
scripts/quickstart-simple.sh up
```

To verify provenance for the published images, follow the
[release guide](releasing.md#verify-container-provenance).

The helper automatically prefers a working Docker Compose installation and otherwise selects
rootless Podman Compose. Set `MARKWEAVE_SIMPLE_RUNTIME=docker` or
`MARKWEAVE_SIMPLE_RUNTIME=podman` to select one deterministically. It initializes the named
workspace for application UID 1001 in a short-lived, network-isolated container; the application
itself still starts as UID 1001 without capabilities. The rootless Podman-compatible application
image and the simple Podman Compose workflow do not make the secure loop-device helper compatible
with Podman. For Podman, the helper starts a private API service configured with the reviewed
Chromium seccomp profile because Docker Compose cannot pass that local profile directly to Podman's
Docker-compatible API. Podman's automatic Docker-API health metadata is not used; the helper polls
ClamAV directly before starting Markweave, then polls Markweave's local readiness endpoint with a
bounded timeout.

The helper keeps Composer model setup disabled by default. A matched Composer-capable
backend/frontend pair can explicitly opt into
`MARKWEAVE_SIMPLE_COMPOSER_SETUP=true`; the helper then includes
`compose.simple-composer.yaml`. A candidate preview script can supply the pair and opt-in together,
so the administrator does not need to edit model-policy environment settings.

With that opt-in, the helper initializes one 32-byte Composer envelope key in the protected
`<project>_markweave-composer-key` named volume. It mounts that key read-only in the application and
reuses it across starts and upgrades. Before first creation over an existing data volume, it
inspects the SQLite schema read-only and refuses to create a replacement when encrypted Composer
credentials or a prior key identity exist. Preserve this separate volume alongside application
data in a backup; a database/object backup cannot recover the key. A missing or wrong key leaves
Composer model access unavailable until the original key is restored; ordinary conversions and
authorized retained drafts continue to work. Neither the helper nor the browser prints the key.

After sign-in, open **Administration → LLM settings**. The evaluation profile starts with model
egress disabled. Preview the exact HTTPS destination and resolved addresses, approve them, then
add the connection, enter its write-only credential or mTLS certificate and key, discover or select
a model, test, enable and explicitly grant each user who may use it. The administrator must also
grant themselves access to use the connection. **Administration → Templates** opens the existing
style-reference template catalog. Document conversion works without any model connection.
The Composer overlay gives the backend a separate outbound network for approved model calls in the
ordinary Docker/Podman topology; trusted-upstream Podman uses its existing slirp4netns transport.
Pandoc, LibreOffice, Mermaid and template subprocesses enter private user and network namespaces.
Do not add an engine-accessible Unix proxy or descriptor-broker socket mount, which could hand an
outbound socket to a subprocess. The current engine qualification is Linux/AMD64.

For a temporary test on a remote server reached only through an SSH tunnel, use the explicit
insecure mode on that server:

```bash
MARKWEAVE_SIMPLE_RUNTIME=podman MARKWEAVE_SIMPLE_PORT=11279 \
  scripts/quickstart-simple.sh up --insecure
```

Then create the tunnel from the browser machine with
`ssh -L 11279:127.0.0.1:11279 user@server` and open <http://localhost:11279>. This mode neither
starts ClamAV nor validates login origins, so `localhost`, `127.0.0.1`, a tunneled hostname, and
browser requests serialized as `Origin: null` can reach authentication. It still publishes only
on server loopback (`127.0.0.1`) and verifies the disabled-origin behavior before reporting
readiness. **Never bind or proxy this mode to a network, and never use it in production.** Stop it
with `scripts/quickstart-simple.sh down` as soon as the test is complete.

Set `MARKWEAVE_SIMPLE_PORT` to publish the simple quickstart on another loopback port. The helper
also configures that exact public origin so browser login keeps its strict same-origin check:

```bash
MARKWEAVE_SIMPLE_RUNTIME=podman MARKWEAVE_SIMPLE_PORT=11279 \
  scripts/quickstart-simple.sh up --trust-upstream-antivirus
```

Open <http://localhost:11279>; using a different hostname or IP address is intentionally rejected
by the login origin check in the normal and trusted-upstream modes. Before reporting readiness,
the simple helper verifies both the public
origin received by the container and a browser-equivalent login request carrying that origin. If
the selected Compose provider drops or rewrites the value, startup fails instead of leaving a
running stack whose login form always returns `LOGIN_ORIGIN_INVALID`.

When a same-host reverse proxy exposes Markweave through HTTPS, set `MARKWEAVE_PUBLIC_ORIGIN` to
the exact browser-visible origin (scheme, host, and optional port, without a path):

```bash
MARKWEAVE_SIMPLE_RUNTIME=podman MARKWEAVE_SIMPLE_PORT=11279 \
MARKWEAVE_PUBLIC_ORIGIN=https://converter.example \
  scripts/quickstart-simple.sh up --trust-upstream-antivirus
```

The proxy can forward to `http://127.0.0.1:11279`; Markweave validates login against the configured
public origin instead of trusting forwarded-host headers. In trusted-upstream antivirus mode, the
proxy must also scan every upload and remain the only route to Markweave.

If an upstream proxy already scans every upload, the Podman quickstart can omit ClamAV entirely:

```bash
MARKWEAVE_SIMPLE_RUNTIME=podman \
  scripts/quickstart-simple.sh up --trust-upstream-antivirus
```

This option neither pulls nor starts the ClamAV image. It is safe only when the proxy scans every
conversion and template upload before forwarding and host firewall or network policy prevents any
direct or alternate route to Markweave. The helper and application print a warning because this is
an operator-asserted external security boundary. Never use the option merely to work around an
unavailable scanner. Under rootless Podman, this explicit mode requires `slirp4netns` and uses it
directly instead of creating CNI bridge networks. This permits the loopback-only published port on
hosts whose CNI `portmap` plugin cannot use nftables; the default ClamAV topology still requires
Podman's normal container-network support. The router listens on the shared namespace interface so
`slirp4netns` can deliver the forwarded connection, while Podman still publishes that port only on
host `127.0.0.1`.

This uses an ordinary engine-managed named volume for disposable `/work` data. The application
still runs as a non-root user with a read-only root filesystem, no Linux capabilities,
loopback-only HTTP, pinned images, and the same memory, CPU, process, upload, and conversion limits.
However, the named volume has **no physical capacity cap**: a failed or hostile document engine
could consume host disk until the container engine or host stops it. Use the secure path below when
physical disk-exhaustion isolation matters.

The secure path creates an exact 256 MiB ext4 loop filesystem for `/work`. It additionally requires
an AMD64 Linux host, the standard local rootful Docker Engine at `unix:///var/run/docker.sock`,
`mkfs.ext4`, and `losetup`; it requests `sudo` to manage the loop device. Docker Desktop and
rootless Docker are unsupported, as are `DOCKER_HOST` and remote or non-default Docker contexts,
non-Linux hosts, and native ARM:

```bash
scripts/quickstart.sh up
```

Both scripts create the administrator password once in a private state directory and reuse it on
later starts. They also decode `examples/quickstart-template.docx.base64` beside that password.
Show the simple-path password without putting it in shell history:

```bash
scripts/quickstart-simple.sh password
```

For the secure path, use the same commands with `quickstart.sh` instead of
`quickstart-simple.sh`: `scripts/quickstart.sh password` shows its password and
`scripts/quickstart.sh down` stops it.

Open <http://localhost:8080>, sign in as `admin`, and use the password above. In the default mode,
the first start can take several minutes while ClamAV downloads and loads its signatures. The simple `up` command
returns only after the selected runtime passes its readiness checks;
`scripts/quickstart-simple.sh ps` shows the containers, and `scripts/quickstart-simple.sh logs`
follows the signature-download progress. The secure helper reports that Markweave is starting;
use `scripts/quickstart.sh ps` or `scripts/quickstart.sh logs` until both services are healthy.

To make a first conversion:

1. Open **2docx**, upload `examples/quickstart-source.md`, keep **Pandoc default** selected, and
   choose DOCX, PDF, or both.
2. Optional: open **templates**, create a template, and select the generated template at the path
   printed by the setup script when you want custom Word styles. In **Expected fonts**, enter
   `Aptos, Aptos Display, Calibri, Cambria, Cambria Math, Consolas, Courier New, Times New Roman`.
   Return to **2docx** and select it.
3. Start the conversion. When the job says it is ready, download the result.

A tiny source file is enough to try the workflow; `examples/quickstart-source.md` contains:

```markdown
# My first document

Hello from **Markweave**.
```

Stop the evaluation with:

```bash
scripts/quickstart-simple.sh down
```

The simple shutdown validates the ordinary work volume's exact project labels, local driver, and
empty mount options before removing only that disposable volume. `markweave-data`,
`clamav-signatures` when it exists, the administrator password, and the decoded template remain, so
accounts, templates, jobs, results, signatures, and credentials survive normal shutdown. Do not add the
`--volumes` option unless you intentionally want the container engine to remove durable local data.

The evaluation profile allows up to 50 pages per PDF and keeps completed results downloadable
for 10 minutes. Choose limits for your own workload when configuring a production deployment.

Both paths support repeated `up`, stopped-stack restart, `ps`, `logs`, and `down`. A stopped restart
discards only the disposable work volume and preserves durable data. If Compose fails while
starting—for example, because port 8080 is occupied—the selected script removes partial containers
and its exact scratch resources while retaining the password, template, application data, and
ClamAV signatures. The simple helper rejects concurrent commands that could race over the same
private state or Podman service; wait for the active command to finish before running another.

The secure services do not automatically restart with Docker because loop-device numbers are not
stable across a reboot. After an abnormal stop or reboot, run `scripts/quickstart.sh up`; it removes
stale scratch metadata, resolves the private backing file independently of old device numbers,
reformats disposable work, and restarts safely. Cleanup resolves the current device from the
private backing file, never from a stale device number. It refuses a loop device reused for an unrelated file.

## What this Compose profile is—and is not

The secure base `compose.yaml` is a bounded standalone evaluation profile. The simple
`compose.simple.yaml` overlay deliberately replaces only its bounded `/work` mount with an
unbounded named volume. In both paths, one rootless Markweave process runs the API and embedded
worker, `/data` is persistent, the root filesystem is read-only, and the browser port binds only
to `127.0.0.1`. In the default mode, ClamAV has persistent signatures and no host port; its scanner
network is internal, and only ClamAV joins the network used to refresh signatures. The
trusted-upstream overlay removes the application dependency and assigns the ClamAV service to the
inactive `local-antivirus` Compose profile.

The helpers compose every supported mode from the base file and a few ordered overrides. Use the
helpers rather than combining these files by hand.

| File | Applied by | Purpose |
| --- | --- | --- |
| `compose.yaml` | Both helpers, always first | Markweave, local ClamAV, and the Next.js frontend and router; only the router publishes a loopback port |
| `compose.simple.yaml` | Simple helper | Replaces the bounded ext4 `/work` volume with an unbounded named volume |
| `compose.simple-composer.yaml` | Simple helper with `MARKWEAVE_SIMPLE_COMPOSER_SETUP=true` | Composer settings, key volume, and egress network |
| `compose.podman.yaml` | Simple helper with rootless Podman | Podman-compatible health, seccomp, tmpfs, network, and staged browser startup settings |
| `compose.trusted-upstream.yaml` | Simple helper with `--trust-upstream-antivirus` or `--insecure` | Trusted-upstream scanning mode; ClamAV stays inactive |
| `compose.podman-trusted-upstream.yaml` | Simple helper with rootless Podman and either flag above | CNI-free `slirp4netns` namespace shared by the browser tier, with one loopback listener |

`compose.test.yaml` is unrelated to the quickstarts. It provisions disposable PostgreSQL and S3
services for local tests, as described in [local development](local-development.md).

Both helpers generate a frontend key on first use and keep it in a private file under their state
directory, scoped to the Compose project. The key survives restarts and `down`. To rotate a
generated key or recover from an invalid key file, run the matching helper's `down` command,
remove `frontend-<project>.env` from that helper's state directory, and run `up` again. The helper
generates a new key. The state directories are `markweave-quickstart-simple` and
`markweave-quickstart` under `${XDG_STATE_HOME:-$HOME/.local/state}`.

To use a managed key, supply `MARKWEAVE_FRONTEND_KEY` as 32 random bytes encoded in standard
Base64 with no trailing newline. The helper passes it only to the frontend. To rotate a managed
key, update it in your secret manager and restart the quickstart with the new value. Rotation
invalidates existing Server Action forms and Draft Mode cookies. See the
[frontend deployment guide](container-deployment.md#approved-nextjs-cutover-topology).

The Compose profile is not a production deployment. Its upload, queue, memory, retention, and
timeout values are local evaluation limits reused from the tested final-image workflow. Do not
publish port 8080 or place this HTTP setup on an untrusted network. A production deployment needs
reviewed limits, TLS, secrets management, backups, network policy, monitoring, and the standalone
or distributed topology appropriate to its workload. Start with the
[container deployment guide](container-deployment.md), [resource policy](resource-policy.md),
[storage profiles](storage-profiles.md), and [authentication guide](authentication.md).

Both images are pinned by digest. The ClamAV image uses the supported `1.4_base` line with its
database stored in `clamav-signatures`; review release notes and validation evidence before
changing either digest. ClamAV recommends roughly 4 GiB of RAM for reliable operation and explains
the `_base` image and persistent database pattern in its
[official Docker documentation](https://docs.clamav.net/manual/Installing/Docker.html).
