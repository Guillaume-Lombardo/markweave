#!/usr/bin/env bash
set -euo pipefail

readonly image="${1:-localhost/md-converter:t20}"
readonly container_name=md-converter-t20-api-smoke
readonly custom_bind_container_name=md-converter-t20-custom-bind-api-smoke
readonly clamav_name=md-converter-t20-api-smoke-clamav
readonly network_name=md-converter-t20-api-smoke
readonly runtime_uid="${T20_RUNTIME_UID:-50000}"
readonly repository="${MARKWEAVE_REPOSITORY_ROOT:-$PWD}"
readonly expect_reversion_capabilities="${MARKWEAVE_EXPECT_REVERSION_CAPABILITIES:-true}"
seccomp_profile="$repository/toolchain/document-engines/chrome-seccomp.json"
readonly seccomp_profile
created=false
custom_bind_created=false
clamav_created=false
network_created=false
template_directory="$(mktemp -d)"

cleanup() {
  if [[ "$created" == true ]]; then
    podman rm --force "$container_name" >/dev/null 2>&1 || true
  fi
  if [[ "$custom_bind_created" == true ]]; then
    podman rm --force "$custom_bind_container_name" >/dev/null 2>&1 || true
  fi
  if [[ "$clamav_created" == true ]]; then
    podman rm --force "$clamav_name" >/dev/null 2>&1 || true
  fi
  if [[ "$network_created" == true ]]; then
    podman network rm "$network_name" >/dev/null 2>&1 || true
  fi
  rm -rf -- "$template_directory"
}
trap cleanup EXIT

for name in "$container_name" "$custom_bind_container_name" "$clamav_name"; do
  if podman container exists "$name"; then
    echo "Refusing to replace pre-existing container $name." >&2
    exit 1
  fi
done
if podman network exists "$network_name"; then
  echo "Refusing to replace pre-existing network $network_name." >&2
  exit 1
fi
podman network create "$network_name" >/dev/null
network_created=true
podman run --detach --name "$clamav_name" --network "$network_name" \
  --network-alias clamav --read-only --cap-drop=all \
  --security-opt=no-new-privileges --pids-limit=64 --memory=128m \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=8m \
  --volume "$repository/scripts/container/fake-clamav.py:/fake-clamav.py:ro,Z" \
  --entrypoint /opt/md-converter/venv/bin/python \
  "$image" /fake-clamav.py >/dev/null
clamav_created=true
bash "$repository/scripts/container/wait-for-fake-clamav.sh" \
  "$clamav_name" standalone

settings=(
  --env MARKWEAVE_INITIAL_ADMIN_USERNAME=admin
  --env MARKWEAVE_INITIAL_ADMIN_PASSWORD=t20-test-password
  --env MARKWEAVE_STORAGE_PROFILE=standalone
  --env MARKWEAVE_STANDALONE_DATA_DIRECTORY=/data
  --env MARKWEAVE_CONVERSION_UPLOAD_MAX_BYTES=1000000
  --env MARKWEAVE_CONVERSION_REQUEST_MAX_BYTES=1100000
  --env MARKWEAVE_CONVERSION_MAX_DECOMPRESSED_BYTES=2000000
  --env MARKWEAVE_CONVERSION_MAX_FILES=100
  --env MARKWEAVE_CONVERSION_MAX_IMAGES=50
  --env MARKWEAVE_CONVERSION_MAX_DIAGRAMS=20
  --env MARKWEAVE_CONVERSION_MAX_COMPRESSION_RATIO=200
  --env MARKWEAVE_CONVERSION_IMAGE_MAX_SOURCE_BYTES=1000000
  --env MARKWEAVE_CONVERSION_IMAGE_MAX_WIDTH_PIXELS=2000
  --env MARKWEAVE_CONVERSION_IMAGE_MAX_HEIGHT_PIXELS=2000
  --env MARKWEAVE_CONVERSION_IMAGE_MAX_PIXELS=4000000
  --env MARKWEAVE_CONVERSION_IMAGE_MAX_SVG_ELEMENTS=10000
  --env MARKWEAVE_CONVERSION_IMAGE_MAX_SVG_DEPTH=64
  --env MARKWEAVE_CONVERSION_MERMAID_MAX_SOURCE_BYTES=100000
  --env MARKWEAVE_CONVERSION_MERMAID_MAX_TOTAL_SOURCE_BYTES=2000000
  --env MARKWEAVE_CONVERSION_MERMAID_MAX_OUTPUT_BYTES=1000000
  --env MARKWEAVE_CONVERSION_MERMAID_MAX_TOTAL_OUTPUT_BYTES=20000000
  --env MARKWEAVE_CONVERSION_MERMAID_MAX_WIDTH_PIXELS=2000
  --env MARKWEAVE_CONVERSION_MERMAID_MAX_HEIGHT_PIXELS=2000
  --env MARKWEAVE_CONVERSION_MERMAID_EXECUTABLE=mmdc
  --env MARKWEAVE_CONVERSION_CHROMIUM_EXECUTABLE=/usr/bin/google-chrome-stable
  --env MARKWEAVE_CONVERSION_PDF_CANCELLATION_POLL_SECONDS=0.1
  --env MARKWEAVE_CONVERSION_PDF_MAX_BYTES=20000000
  --env MARKWEAVE_CONVERSION_PDF_MAX_DECODED_STREAM_BYTES=20000000
  --env MARKWEAVE_CONVERSION_PDF_MAX_PAGES=100
  --env MARKWEAVE_CONVERSION_PDF_MAX_OBJECTS=100000
  --env MARKWEAVE_CONVERSION_PDF_MAX_OBJECT_DEPTH=100
  --env MARKWEAVE_CONVERSION_FONT_MANIFEST_PATH=/opt/md-converter/font-manifest.json
  --env MARKWEAVE_CONVERSION_RETRY_AFTER_SECONDS=1
  --env MARKWEAVE_READINESS_TIMEOUT_SECONDS=2
  --env MARKWEAVE_JOB_RESULT_RETENTION_SECONDS=3600
  --env MARKWEAVE_JOB_ACTIVE_LIMIT_PER_USER=2
  --env MARKWEAVE_JOB_GLOBAL_QUEUE_CAPACITY=10
  --env MARKWEAVE_JOB_MAX_DURATION_SECONDS=60
  --env MARKWEAVE_WORKER_MEMORY_BUDGET_BYTES=805306368
  --env MARKWEAVE_WORKER_EPHEMERAL_STORAGE_BUDGET_BYTES=268435456
  --env MARKWEAVE_WORKER_LEASE_SECONDS=30
  --env MARKWEAVE_WORKER_HEARTBEAT_SECONDS=5
  --env MARKWEAVE_WORKER_INCOMPLETE_SUBMISSION_SECONDS=60
  --env MARKWEAVE_WORKER_IDLE_POLL_SECONDS=0.25
  --env MARKWEAVE_WORKER_ERROR_BACKOFF_SECONDS=1
  --env MARKWEAVE_WORKER_CLEANUP_INTERVAL_SECONDS=60
  --env MARKWEAVE_WORKER_CLEANUP_BATCH_SIZE=100
  --env MARKWEAVE_TEMPLATE_MAX_ARCHIVE_BYTES=1000000
  --env MARKWEAVE_TEMPLATE_REQUEST_MAX_BYTES=1100000
  --env MARKWEAVE_TEMPLATE_METADATA_REQUEST_MAX_BYTES=4096
  --env MARKWEAVE_TEMPLATE_MAX_NAME_CHARACTERS=100
  --env MARKWEAVE_TEMPLATE_MAX_DESCRIPTION_CHARACTERS=1000
  --env MARKWEAVE_TEMPLATE_MAX_ENTRIES=2000
  --env MARKWEAVE_TEMPLATE_MAX_MEMBER_BYTES=1000000
  --env MARKWEAVE_TEMPLATE_MAX_TOTAL_BYTES=2000000
  --env MARKWEAVE_TEMPLATE_MAX_COMPRESSION_RATIO=200
  --env MARKWEAVE_TEMPLATE_MAX_XML_ELEMENTS=250000
  --env MARKWEAVE_TEMPLATE_MAX_XML_DEPTH=100
  --env MARKWEAVE_TEMPLATE_MAX_XML_ATTRIBUTES=500000
  --env MARKWEAVE_TEMPLATE_MAX_DECLARED_FONTS=64
  --env MARKWEAVE_TEMPLATE_MAX_FONT_NAME_CHARACTERS=128
  --env MARKWEAVE_TEMPLATE_PANDOC_EXECUTABLE=pandoc
  --env MARKWEAVE_TEMPLATE_LIBREOFFICE_EXECUTABLE=soffice
  --env MARKWEAVE_TEMPLATE_ENGINE_TIMEOUT_SECONDS=10
  --env MARKWEAVE_TEMPLATE_ENGINE_TERMINATION_GRACE_SECONDS=1
  --env MARKWEAVE_TEMPLATE_PENDING_PUBLICATION_STALE_SECONDS=60
  --env MARKWEAVE_CLAMAV_HOST=clamav
)

podman run --detach \
  --name "$custom_bind_container_name" \
  --network "$network_name" \
  --user "$runtime_uid:0" \
  --read-only \
  --cap-drop=all \
  --security-opt=no-new-privileges \
  --security-opt="seccomp=$seccomp_profile" \
  --memory=768m \
  --cpus=2 \
  --pids-limit=256 \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777 \
  --tmpfs /work:rw,nosuid,nodev,size=256m,mode=0770 \
  --tmpfs /data:rw,nosuid,nodev,noexec,size=64m,mode=0770 \
  --shm-size=128m \
  "${settings[@]}" \
  --env MARKWEAVE_HOST=127.0.0.1 \
  --env MARKWEAVE_PORT=18080 \
  --env MARKWEAVE_COMPOSER_ENABLED=true \
  --env MARKWEAVE_COMPOSER_ADMIN_POLICY_DELEGATED=true \
  --env 'MARKWEAVE_COMPOSER_ALLOWED_DESTINATIONS=[]' \
  --env 'MARKWEAVE_COMPOSER_ALLOWED_NETWORKS=[]' \
  --env MARKWEAVE_COMPOSER_SECRET_KEY_PATH=/work/composer-key \
  --env MARKWEAVE_COMPOSER_UPLOAD_MAX_BYTES=1000000 \
  --env MARKWEAVE_COMPOSER_HTTP_REQUEST_MAX_BYTES=1100000 \
  --env MARKWEAVE_COMPOSER_MAXIMUM_REQUEST_BYTES=131072 \
  --env MARKWEAVE_COMPOSER_MAXIMUM_RESPONSE_BYTES=262144 \
  --env MARKWEAVE_COMPOSER_MAXIMUM_MODELS=32 \
  --env MARKWEAVE_COMPOSER_MAXIMUM_ALLOWED_USERS=32 \
  --env MARKWEAVE_COMPOSER_MAXIMUM_MODEL_NAME_LENGTH=128 \
  --env MARKWEAVE_COMPOSER_MAXIMUM_CREDENTIAL_BYTES=16384 \
  --env MARKWEAVE_COMPOSER_MAXIMUM_OUTPUT_TOKENS=256 \
  --env MARKWEAVE_COMPOSER_MAXIMUM_CONCURRENT_CALLS=1 \
  --env MARKWEAVE_COMPOSER_RETRY_AFTER_SECONDS=2 \
  --env MARKWEAVE_COMPOSER_TIMEOUT_SECONDS=3 \
  --env MARKWEAVE_COMPOSER_PENDING_PUBLICATION_STALE_SECONDS=60 \
  --env MARKWEAVE_COMPOSER_DRAFT_RETENTION_SECONDS=86400 \
  --env MARKWEAVE_WEBHOOKS_ENABLED=true \
  --env MARKWEAVE_WEBHOOK_SECRET_KEY_PATH=/work/webhook-key \
  --entrypoint '["/bin/bash", "-ec", "mkfifo -m 0600 /work/composer-key /work/webhook-key; exec md-converter-entrypoint \"$@\"", "fifo-key-smoke"]' \
  "$image" serve >/dev/null
custom_bind_created=true

for _ in $(seq 1 240); do
  if podman exec "$custom_bind_container_name" /opt/md-converter/venv/bin/python -c \
      'import urllib.request; assert b"\"status\":\"ok\"" in urllib.request.urlopen("http://127.0.0.1:18080/health/live", timeout=1).read()' \
      >/dev/null 2>&1; then
    break
  fi
  if ! podman container exists "$custom_bind_container_name" || \
     [[ "$(podman inspect "$custom_bind_container_name" --format '{{.State.Running}}')" != true ]]; then
    podman logs "$custom_bind_container_name" >&2
    exit 1
  fi
  sleep 0.25
done
podman exec "$custom_bind_container_name" /opt/md-converter/venv/bin/python -c \
  'import urllib.request; assert b"\"status\":\"ready\"" in urllib.request.urlopen("http://127.0.0.1:18080/health/ready", timeout=2).read()'
startup_logs="$(podman logs "$custom_bind_container_name" 2>&1)"
grep -Fq '"composer_connection_unavailable"' <<<"$startup_logs"
grep -Fq '"webhooks_unavailable"' <<<"$startup_logs"
podman exec "$custom_bind_container_name" /opt/md-converter/venv/bin/python -c \
  'from markweave.config import Settings; assert (Settings.load().host, Settings.load().port) == ("127.0.0.1", 18080)'
if [[ "$expect_reversion_capabilities" == true ]]; then
  podman cp "$repository/scripts/container/api_workflow_smoke.py" \
    "$custom_bind_container_name:/work/api_workflow_smoke.py"
  podman exec "$custom_bind_container_name" /opt/md-converter/venv/bin/python \
    /work/api_workflow_smoke.py \
    --base-url http://127.0.0.1:18080 \
    --expect-reversion-capabilities-unavailable
elif [[ "$expect_reversion_capabilities" != false ]]; then
  echo "MARKWEAVE_EXPECT_REVERSION_CAPABILITIES must be true or false." >&2
  exit 2
fi
podman rm --force "$custom_bind_container_name" >/dev/null
custom_bind_created=false
echo "Final-image custom bind smoke passed for $image."

reversion_capability_arguments=()
if [[ "$expect_reversion_capabilities" == true ]]; then
  settings+=(--env MARKWEAVE_REVERSION_UPLOAD_MAX_BYTES=4194304)
  reversion_capability_arguments+=(--expect-reversion-upload-max-bytes 4194304)
fi

podman run --detach \
  --name "$container_name" \
  --network "$network_name" \
  --user "$runtime_uid:0" \
  --read-only \
  --cap-drop=all \
  --security-opt=no-new-privileges \
  --security-opt="seccomp=$seccomp_profile" \
  --memory=768m \
  --cpus=2 \
  --pids-limit=256 \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777 \
  --tmpfs /work:rw,nosuid,nodev,size=256m,mode=0770 \
  --tmpfs /data:rw,nosuid,nodev,noexec,size=64m,mode=0770 \
  --shm-size=128m \
  --publish 127.0.0.1::8080 \
  "${settings[@]}" \
  --env MARKWEAVE_TEMPLATE_LIBREOFFICE_EXECUTABLE=/profile-export-unavailable \
  --volume "$repository/scripts/container/profile-export-unavailable.py:/profile-export-unavailable:ro,Z" \
  "$image" serve >/dev/null
created=true

port="$(podman port "$container_name" 8080/tcp | sed 's/.*://')"
for _ in $(seq 1 240); do
  if curl --fail --silent --show-error "http://127.0.0.1:$port/health/live" \
      | grep -Fq '"status":"ok"'; then
    break
  fi
  if ! podman container exists "$container_name" || \
     [[ "$(podman inspect "$container_name" --format '{{.State.Running}}')" != true ]]; then
    podman logs "$container_name" >&2
    exit 1
  fi
  sleep 0.25
done
curl --fail --silent --show-error "http://127.0.0.1:$port/health/ready" \
  | grep -Fq '"status":"ready"'
bash "$repository/scripts/container/wait-for-fake-clamav.sh" \
  "$clamav_name" standalone-network "$container_name" clamav
podman exec "$container_name" /opt/md-converter/venv/bin/python -c \
  'from pathlib import Path; Path("/tmp/t20-template.md").write_text("# Template\n", encoding="utf-8")'
podman exec "$container_name" pandoc /tmp/t20-template.md \
  --output=/tmp/t20-template.docx
podman cp "$container_name:/tmp/t20-template.docx" \
  "$template_directory/template.docx"
uv run python -m scripts.container.api_workflow_smoke \
  --base-url "http://127.0.0.1:$port" \
  --template "$template_directory/template.docx" \
  "${reversion_capability_arguments[@]}"

uv run python - "$port" <<'PY'
import sys

from tests.e2e.service_workflow import (
    ServiceClient,
    decode_object,
    expect,
    submit_conversion,
    validate_result,
    wait_for_job,
)

owner = ServiceClient(f"http://127.0.0.1:{sys.argv[1]}")
owner.login("admin", "t20-test-password")
_, location = submit_conversion(
    owner, None, "pdf", b"# Archival export fallback",
    document_options=(("pdf_profile", "pdf-a-2b"),),
)
terminal = wait_for_job(owner, location)
assert terminal["state"] == "succeeded", terminal
assert any(
    warning.startswith("[pdf_profile_unavailable]") for warning in terminal["warnings"]
), terminal
validate_result(owner, terminal, "pdf")
response = owner.request("GET", f"{location}/result/manifest")
expect(response, 200, "PDF profile fallback manifest")
manifest = decode_object(response, "PDF profile fallback manifest")
assert manifest["schema_version"] == 4
assert manifest["document_options"]["pdf_profile"] == "pdf-a-2b"
assert manifest["pdf_profile_applied"] is False
PY

echo "Final-image standalone conversion workflow smoke passed for $image."
