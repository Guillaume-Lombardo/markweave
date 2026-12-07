#!/usr/bin/env bash
set -euo pipefail

# Official veraPDF CLI 1.30.4 image for Linux/AMD64.
readonly validator='docker.io/verapdf/cli@sha256:be0e34d8d82182018bcb2a9712e4f3eec1af95b88e940491f3efca69dc377811'
readonly pdf="$1"
readonly report="$2"

bash scripts/ci/pull-immutable-image.sh "$validator" "${validator##*@}"
podman run --rm --pull=never --network=none --read-only --userns=keep-id --cap-drop=ALL \
  --user "$(id -u):$(id -g)" \
  --memory=1g --pids-limit=128 \
  --security-opt=no-new-privileges \
  --volume "$pdf:/data/profile.pdf:ro,Z" \
  "$validator" --format xml --flavour 2b /data/profile.pdf >"$report"

uv run python - "$report" <<'PY'
import sys

from defusedxml.ElementTree import parse

reports = parse(sys.argv[1]).findall("./jobs/job/validationReport")
if len(reports) != 1 or reports[0].get("isCompliant") != "true":
    raise SystemExit("veraPDF did not validate the final-image PDF/A-2b result.")
print("veraPDF validated the final-image PDF/A-2b result.")
PY
