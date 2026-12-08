#!/usr/bin/env bash
set -euo pipefail

if [[ "${1:-}" == --version ]]; then
  exec /usr/local/bin/mmdc "$@"
fi

readonly evidence_directory=/evidence
printf '%s\n' "$$" >"$evidence_directory/active.pid"

terminated() {
  printf 'terminated\n' >"$evidence_directory/terminated"
  exit 143
}
trap terminated TERM INT

while true; do
  sleep 120 &
  wait "$!"
done
