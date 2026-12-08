# Rootless Podman isolation broker service

The reverse-conversion isolation broker is a host-native process. Run it as a dedicated unprivileged
user through the reviewed [systemd user unit](../packaging/systemd/user/markweave-broker.service).
Do not run the broker in a container and do not give the application, worker, or attempt container
the Podman socket.

## Host prerequisites

The host must provide all of the following before the broker is enabled:

- cgroup v2 and a running systemd user manager for the broker account;
- rootless Podman using the systemd cgroup manager and local runtime authority;
- subordinate UID and GID ranges assigned to the broker account;
- lingering enabled for that account when the broker must start without an interactive login;
- the reverse-attempt image for the selected release already present under the configured
  repository and exact immutable digest from that release's manifest; and
- the `markweave-broker` executable installed exactly at `/usr/local/bin/markweave-broker`.

For a schema-2 release, use the `images.reverse_attempt.registry_manifest_digest` and package entry
from the verified `release-images.json`; the manifest binds it to the backend and frontend images by
release version, source SHA, and frontend lock digest. Do not select the attempt image independently
or substitute a local tag. A historical schema-1 manifest contains only backend and frontend and
does not identify a reverse-attempt image. It cannot be used as evidence for a matched reverse
release. Public deployment requires a published schema-2 manifest. An approved isolated candidate
qualification may use the exact local image digest and matched source-build receipts without claiming
public publication. Use only verified published release receipts for a public reverse-image digest;
do not infer one from a candidate. See the
[reverse qualification evidence](archive/evidence/t73-reverse-conversion-qualification.md) for candidate
history and validation boundaries.

An administrator can enable lingering with `loginctl enable-linger <broker-account>`. Verify the
effective rootless runtime as the broker account with `podman info`; do not configure a remote
Podman endpoint, mount a Podman socket, or supply registry credentials to the service.

## Owner-only files

The broker configuration is fixed at
`~/.config/markweave-broker/broker.json`. Create its parent, the inventory state directory, the
Unix socket parent when selected, the empty hooks directory, and the mTLS material directory with
mode `0700`. They must be canonical, owned by the broker EUID, and distinct where the configuration
contract requires distinct identities. The configuration, inventory key, private CA, certificate
chain, and private key must be pre-existing regular files owned by that same EUID, have one hard
link, and use exactly mode `0400` or `0600`. The inventory key is exactly 32 random bytes encoded as
64 lowercase hexadecimal characters followed by one newline.

Render either the [schema-v1 Unix template](../packaging/broker/broker-unix-v1.json.in) or the
[schema-v2 mTLS template](../packaging/broker/broker-mtls-v2.json.in). Every `@REQUIRED_*@` token is
mandatory deployment input, including all T71-owned channel and runtime ceilings. The rendered file
must remain ASCII canonical JSON with its existing key ordering and final newline. The repository
templates intentionally provide no production budget, capacity, timeout, endpoint, identity, or
image value.

For mTLS, use a dedicated private CA and the exact client and broker SPIFFE URI identities. Configure
one current client leaf-certificate SHA-256 pin, or the reviewed current and next pins during a
bounded rotation. Render `@REQUIRED_CLIENT_LEAF_CERTIFICATE_SHA256_JSON@` as a complete canonical
JSON array containing exactly one or two distinct `sha256:<64 lowercase hexadecimal characters>`
strings. Generate that array with a JSON serializer from already validated pin values; do not quote
the placeholder, concatenate JSON fragments, or interpolate untrusted text into the template. The
template contains no fallback pin.

A secret store projection that produces root-owned or group-readable files does not satisfy the
process contract. Copy each secret into a temporary file on the destination filesystem, set the
broker EUID ownership and mode `0400` or `0600`, verify it is regular and single-link, then
atomically rename it into the owner-only material directory. Do not use `fsGroup` or another
group-readable relaxation.

Configuration, labels, inventory, and service diagnostics contain only content-free identities and
policy evidence. Never place document bytes, document names, content-derived hashes, registry
credentials, storage credentials, or publication credentials in these files or the journal.

## Service lifecycle

Install the unit as the broker account under `~/.config/systemd/user/markweave-broker.service`, or
link the reviewed file from another owner-controlled location, then run:

```text
systemctl --user daemon-reload
systemctl --user enable --now markweave-broker.service
```

The process validates all configuration and TLS material, acquires the per-EUID authority lock,
opens its protected inventory, and completes orphan reconciliation before it listens. An active
systemd unit alone is not broker readiness; the authenticated worker must receive a positive `READY`
response before creating an attempt.

The worker configuration repeats the broker's principal, immutable image digest, policy revision,
runtime ceilings, and channel ceilings. They are independently validated and become durable policy
evidence; mismatches fail closed during reconciliation, proof validation, or publication. A
co-located standalone worker selects `unix`. A separated external worker selects `mtls` and pins
the broker certificate, URI identity, and principal separately from its own client certificate and
principal. Never copy forward-conversion budgets into this group. See
[configuration](configuration.md) for the complete variable set.

Reconciliation ownership is exclusive to one reverse-worker runtime per principal. Do not give two
independent workers the same broker principal: they will contend for its durable reconciliation
lease. The broker also holds a per-EUID runtime-authority lock, so separate configuration files do
not permit a second broker process under that account. The T73 distributed qualification topology
uses one reverse-enabled worker and a second forward-only worker. It tests concurrent submissions,
forward progress, and recovery under that topology; it does not qualify multi-host reverse-worker
scaling.

The unit restarts unexpected runtime failures and uses `KillMode=control-group`. Configuration exit
status `2` is excluded from restart, so an invalid owner-only configuration cannot create a restart
loop. `TimeoutStopSec=infinity` prevents an ambient systemd manager default from replacing the
broker's explicit hard-shutdown watchdog. The unit adds no service-level runtime deadline or
workload budget: the hard broker shutdown deadline and every attempt ceiling remain required
deployment configuration. A normal stop drains admission and preserves the broker's
terminate-and-prove cleanup contract:

```text
systemctl --user stop markweave-broker.service
```

After a broker crash, systemd starts the same process and the broker sweeps any live inventoried
attempt before reopening its listener. If reconciliation or termination proof cannot be completed,
the broker remains unavailable and fails closed. Never delete the inventory or managed Podman
objects to force readiness.

An invalid completion marker, invalid output, or unexpected exit of a verified attempt fails
that conversion. The worker records the reason after it obtains and persists the termination
proof. The broker stays ready while other attempts continue. Inventory and runtime faults that
prevent trusted collection still clear readiness and require reconciliation.

After a Podman upgrade, a change to the TAR format used by `podman cp` can raise the
`protocol_error` rate while the broker stays ready. Alert on a sustained increase in
`md_converter_reversion_job_failures_total{code="protocol_error"}`.

Podman reports a killed attempt as exited before its conmon monitor and that monitor's cleanup
command leave the attempt's systemd slice. The emptiness proof therefore re-reads the slice's
cgroup-v2 `populated` flag within a short bound instead of failing on the first read. A slice that
stays populated past the bound still fails closed: the termination request returns
`termination_unproven`, the broker clears readiness, and the next reconciliation retries the proof.

The wait runs inside one transport dispatch, and a dispatch that outlives
`transport.operation_timeout_seconds` stops the broker. Two optional keys in the `podman` object
tune the wait:

- `cgroup_emptiness_timeout_seconds` must be positive, finite, and at most a quarter of
  `transport.operation_timeout_seconds`. When absent, it defaults to five seconds or a quarter of
  that operation timeout, whichever is smaller.
- `cgroup_emptiness_poll_interval_seconds` must be positive, finite, and no greater than the
  timeout. When absent, it defaults to 50 ms, capped by the timeout.

The templates omit both keys, so existing configurations keep the derived defaults. Insert them in
canonical key order if you set them.

Each dispatch also keeps a tenth of `transport.operation_timeout_seconds` in reserve for its
response. Every Podman and `systemctl` command, and the emptiness wait, is clamped to the time
remaining in that budget. A command stops executing early enough to leave a tenth of its remaining
time, at most one second, to reap its killed process group, and reaping never outlives the budget.
If reaping cannot be confirmed in time, the step fails closed and no termination evidence is
recorded. A slow kill, inspection, removal or wait is refused through the ordinary
error, for example `termination_unproven`, and the broker keeps serving instead of tripping its
fatal dispatch deadline. The next reconciliation completes the durable termination sequence.

## Troubleshooting

If the worker cannot obtain `READY`, first check the user unit and its content-free journal as the
broker account:

```text
systemctl --user status markweave-broker.service
journalctl --user -u markweave-broker.service
```

Confirm the broker configuration and mTLS files satisfy the owner and mode requirements above,
rootless Podman is using the expected local account and cgroup manager, and the exact manifest-pinned
image is available locally. For mTLS failures, compare the worker and broker principals, URI SANs,
CA chain, endpoint, and configured certificate pin. Correct the mismatched configuration or
certificate through the approved rotation procedure; do not disable peer verification or loosen
the pin check.

A broker that restarted after a crash may remain unavailable while it terminates and proves removal
of inventoried attempts. Wait for reconciliation and inspect the broker's content-free service
diagnostics. If proof cannot be completed, keep reverse admission closed and escalate using the
broker identity and correlation information available to the operator. Do not remove inventory
records, delete runtime objects manually, or restart workers around a failed sweep. The service
journal and diagnostics must not be used to collect document names or content.
