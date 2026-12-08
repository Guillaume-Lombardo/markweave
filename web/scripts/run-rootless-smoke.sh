#!/usr/bin/env bash
set -euo pipefail

image="${1:-localhost/markweave-web:t60-smoke}"
mode="${2:-build}"
if [[ "$mode" != build && "$mode" != --existing ]]; then
  echo "Usage: web/scripts/run-rootless-smoke.sh [IMAGE [--existing]]" >&2
  exit 2
fi
name="markweave-web-t60-smoke-$$"
router_name="$name-router"
network_name="$name-network"
cleanup() {
  podman rm --force "$router_name" "$name" >/dev/null 2>&1 || true
  podman network rm "$network_name" >/dev/null 2>&1 || true
}
trap cleanup EXIT

if [[ "$mode" == build ]]; then
  bash scripts/container/build-frontend.sh "$image"
else
  podman image exists "$image"
fi

# Test the image permissions without a read-only mount masking writable paths.
podman run --rm --network none --user 1001:0 --cap-drop all \
  --security-opt no-new-privileges "$image" sh -ec '
  test -s .next/BUILD_ID
  test ! -e .next/cache
  test "$(readlink .next/server/preview-props.json)" = /tmp/markweave-next-preview-props.json
  test ! -e .next/server/preview-props.json
  test -s .next/prerender-manifest.json
  test -s .next/server/server-reference-manifest.json
  test -s .next/server/server-reference-manifest.js
  if grep -q previewMode .next/prerender-manifest.json ||
    grep -q encryptionKey .next/server/server-reference-manifest.json ||
    grep -q encryptionKey .next/server/server-reference-manifest.js; then
    echo "Unexpected key in a Next.js build manifest" >&2
    exit 1
  fi
  invalid="$(find /opt/markweave-web /opt/pyproject.toml \
    \( ! -uid 0 -o ! -gid 0 \
       -o -type d ! -perm -0050 \
       -o -type f ! -perm -0040 \
       -o -type f -perm /0111 ! -perm -0010 \
       -o ! -type l -perm /0222 \) -print -quit)"
  if [ -n "$invalid" ]; then
    echo "Unexpected application ownership or permissions: $invalid" >&2
    exit 1
  fi
  optimizer="$(find /opt/markweave-web \
    \( -name sharp -o -name "@img" -o -name "@img+*" -o -name "sharp-*.node" -o -name "libvips*.so*" \) \
    -print -quit)"
  if [ -n "$optimizer" ]; then
    echo "Unexpected image optimizer package: $optimizer" >&2
    exit 1
  fi
'

# Exercise the exact image's runtime keys and the pinned Next.js crypto loader.
# Only a fingerprint of ephemeral test keys is returned to the calling shell.
runtime_key_fingerprint() {
  podman run --rm --interactive --network none --user 10073:0 --read-only \
    --cap-drop all --security-opt no-new-privileges \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m "$image" node --input-type=module - <<'JS'
import assert from "node:assert/strict";
import { createHash, randomBytes } from "node:crypto";
import { readFile, stat } from "node:fs/promises";
import { initializeNextKeys } from "./src/runtime/next-keys.mjs";
import encryption from "next/dist/server/app-render/encryption-utils.js";
import manifests from "next/dist/server/app-render/manifests-singleton.js";

await initializeNextKeys(process.cwd());
manifests.setManifestsSingleton({
  page: "/",
  serverActionsManifest: JSON.parse(await readFile(".next/server/server-reference-manifest.json")),
});
const key = await encryption.getActionEncryptionKey();
const iv = randomBytes(16);
const message = Buffer.from("frontend smoke action");
const encrypted = await encryption.encrypt(key, iv, message);
assert.ok(Buffer.from(await encryption.decrypt(key, iv, encrypted)).equals(message));
const preview = ".next/server/preview-props.json";
assert.equal((await stat(preview)).mode & 0o777, 0o600);
const fingerprint = (bytes) => createHash("sha256").update(bytes).digest("hex");
process.stdout.write([
  fingerprint(Buffer.from(await crypto.subtle.exportKey("raw", key))),
  fingerprint(await readFile(preview)),
].join(":"));
JS
}
first_keys="$(runtime_key_fingerprint)"
second_keys="$(runtime_key_fingerprint)"
test -n "$first_keys"
test -n "$second_keys"
test "${first_keys%%:*}" != "${second_keys%%:*}"
test "${first_keys#*:}" != "${second_keys#*:}"

podman network create "$network_name" >/dev/null
podman run --detach --name "$name" --network "$network_name" \
  --network-alias frontend --user 10073:0 --read-only --cap-drop all \
  --security-opt no-new-privileges \
  --pids-limit 64 --memory 256m --cpus 0.5 --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m \
  --publish 127.0.0.1::3001 "$image" >/dev/null

probe_port="$(podman port "$name" 3001/tcp | awk -F: 'NR == 1 {print $NF}')"
router_port="$((38000 + ($$ % 20000)))"
podman run --detach --name "$router_name" --network "$network_name" \
  --user 10173:0 --read-only --cap-drop all \
  --security-opt no-new-privileges --pids-limit 64 --memory 128m --cpus 0.5 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m \
  --publish "127.0.0.1:${router_port}:8080" \
  --env BACKEND_ORIGIN=http://frontend:3000 \
  --env FRONTEND_ORIGIN=http://frontend:3000 \
  --env PUBLIC_HOSTS="127.0.0.1:${router_port}" \
  --env ROUTER_REQUEST_MAX_BYTES=1100000 \
  --env ROUTER_UPSTREAM_TIMEOUT_MS=30000 \
  "$image" node router.mjs >/dev/null
for _ in $(seq 1 50); do
  if curl --fail --silent --output /dev/null \
    "http://127.0.0.1:${router_port}/convert"; then break; fi
  if [[ "$(podman inspect "$router_name" --format '{{.State.Running}}')" != true ]]; then
    podman logs "$router_name" >&2
    exit 1
  fi
  sleep 0.1
done
for _ in $(seq 1 60); do
  if curl --fail --silent --output /dev/null "http://127.0.0.1:${probe_port}/_frontend/health/ready"; then break; fi
  sleep 1
done
curl --fail --silent --output /dev/null "http://127.0.0.1:${probe_port}/_frontend/health/live"
curl --fail --silent --output /dev/null "http://127.0.0.1:${probe_port}/_frontend/health/ready"
for _ in $(seq 1 30); do
  if curl --fail --silent --output /dev/null "http://127.0.0.1:${router_port}/convert"; then break; fi
  sleep 0.1
done
curl --fail --silent --output /dev/null "http://127.0.0.1:${router_port}/convert"
curl --fail --silent --output /dev/null "http://127.0.0.1:${router_port}/login"
curl --fail --silent --output /dev/null "http://127.0.0.1:${router_port}/change-password"
image_headers="$(curl --silent --show-error --output /dev/null --dump-header - \
  --header 'Accept: image/webp' \
  "http://127.0.0.1:${router_port}/_next/image?url=%2Fmarkweave-logo.png&w=64&q=75")"
grep --quiet '^HTTP/[0-9.]* 404' <<<"$image_headers"
grep --quiet --ignore-case '^x-content-type-options: nosniff' <<<"$image_headers"
grep --quiet --ignore-case '^referrer-policy: same-origin' <<<"$image_headers"
test -z "$(curl --silent --head "http://127.0.0.1:${router_port}/convert" | \
  grep --ignore-case '^x-powered-by:' || true)"
for path in \
  '/_frontend/health' \
  '/_frontend/health/live' \
  '/_FRONTEND/HEALTH/live' \
  '/%5ffrontend/health/live' \
  '//_frontend//health//ready' \
  '/x/../_frontend/health/ready'; do
  test "$(curl --silent --path-as-is --output - --write-out '%{http_code}' \
    "http://127.0.0.1:${router_port}${path}")" = "404"
done
test "$(podman inspect --format '{{.Config.User}}' "$name")" = "10073:0"
test "$(podman inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$name")" = "true"
test "$(podman inspect --format '{{.Config.User}}' "$router_name")" = "10173:0"
test "$(podman inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$router_name")" = "true"
podman exec "$name" test -r /opt/markweave-web/next.config.ts
podman exec "$router_name" test -r /opt/markweave-web/router.mjs
