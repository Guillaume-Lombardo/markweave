#!/usr/bin/env bash
set -euo pipefail

hook_root="$(cd -- "$(dirname -- "$0")/.." && pwd -P)"
exec uv run --project "$hook_root" --locked --no-dev --extra server -- \
  markweave validate -- "$@"
