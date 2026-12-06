#!/usr/bin/env bash
set -euo pipefail

readonly SMOKE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly MODE="${1:-}"
readonly RUNTIME_DIR="${2:-}"

if [[ "$#" -ne 2 ]] || [[ "$MODE" != 'setup' && "$MODE" != 'verify-restart' && "$MODE" != 'cleanup' ]]; then
  printf '%s\n' 'render public beta smoke runner failed' >&2
  exit 64
fi

cd "$SMOKE_ROOT"
node scripts/render-public-beta-smoke.mjs "$MODE" "$RUNTIME_DIR"
