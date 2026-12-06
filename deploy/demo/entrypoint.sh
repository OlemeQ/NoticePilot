#!/usr/bin/env bash
set -euo pipefail

export PORT="${PORT:-8080}"
if ! [[ "$PORT" =~ ^[0-9]{1,5}$ ]] || (( 10#$PORT < 1 || 10#$PORT > 65535 || 10#$PORT == 3001 )); then
  echo 'Choose a listener port between 1 and 65535 other than 3001.' >&2
  exit 2
fi

node_pid=''
caddy_pid=''
stop_children() {
  local pid
  for pid in "$node_pid" "$caddy_pid"; do
    if [[ -n "$pid" ]]; then
      kill "$pid" 2>/dev/null || true
    fi
  done
  wait || true
}
trap stop_children EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

env -i PATH="$PATH" HOST=127.0.0.1 PORT=3001 NODE_ENV=production node server/src/index.js &
node_pid=$!
caddy run --config deploy/demo/Caddyfile --adapter caddyfile &
caddy_pid=$!

if wait -n "$node_pid" "$caddy_pid"; then
  exit 1
else
  exit "$?"
fi
