#!/usr/bin/env bash
set -euo pipefail

readonly CONFIGURATION_ERROR_MESSAGE='NoticePilot startup configuration is invalid.'
NODE_PID=''
CADDY_PID=''
BOOTSTRAP_PID=''
RECEIVED_SIGNAL=''

fail_configuration() {
  printf '%s\n' "$CONFIGURATION_ERROR_MESSAGE" >&2
  exit 64
}

terminate_child() {
  local signal="$1"
  local child_pid="$2"

  if [[ -n "$child_pid" ]] && kill -0 "$child_pid" 2>/dev/null; then
    kill "-$signal" "$child_pid" 2>/dev/null || true
  fi
}

terminate_children() {
  local signal="$1"

  terminate_child "$signal" "$NODE_PID"
  terminate_child "$signal" "$CADDY_PID"
  terminate_child "$signal" "$BOOTSTRAP_PID"
}

handle_signal() {
  RECEIVED_SIGNAL="$1"
  terminate_children "$1"
}

reap_children() {
  if [[ -n "$BOOTSTRAP_PID" ]]; then
    wait "$BOOTSTRAP_PID" 2>/dev/null || true
  fi
  if [[ -n "$NODE_PID" ]]; then
    wait "$NODE_PID" 2>/dev/null || true
  fi
  if [[ -n "$CADDY_PID" ]]; then
    wait "$CADDY_PID" 2>/dev/null || true
  fi
}

exit_for_signal() {
  if [[ "$RECEIVED_SIGNAL" == 'INT' ]]; then
    terminate_children INT
    reap_children
    exit 130
  fi
  if [[ "$RECEIVED_SIGNAL" == 'TERM' ]]; then
    terminate_children TERM
    reap_children
    exit 143
  fi
}

trap 'handle_signal TERM' SIGTERM
trap 'handle_signal INT' SIGINT

if [[ ! ${PORT+x} ]] || [[ -z "${PORT//[[:space:]]/}" ]] || [[ ! "$PORT" =~ ^[0-9]+$ ]]; then
  fail_configuration
fi

normalized_port="${PORT#"${PORT%%[!0]*}"}"
if [[ -z "$normalized_port" ]]; then
  normalized_port='0'
fi
if (( ${#normalized_port} > 5 )) \
  || [[ ${#normalized_port} -eq 5 && "$normalized_port" > '65535' ]] \
  || [[ "$normalized_port" == '0' ]] \
  || [[ "$normalized_port" == '3001' ]]; then
  fail_configuration
fi

if [[ ! ${NOTICEPILOT_ACADEMIC_DATABASE_URL+x} ]] \
  || [[ -z "${NOTICEPILOT_ACADEMIC_DATABASE_URL//[[:space:]]/}" ]]; then
  fail_configuration
fi

PUBLIC_PORT="$PORT"
readonly PUBLIC_PORT

python3 -B server/python/public_academic_beta_bootstrap.py &
BOOTSTRAP_PID=$!
exit_for_signal

bootstrap_exit_status=0
if wait "$BOOTSTRAP_PID"; then
  bootstrap_exit_status=0
else
  bootstrap_exit_status=$?
fi
exit_for_signal
BOOTSTRAP_PID=''

if [[ "$bootstrap_exit_status" -ne 0 ]]; then
  exit "$bootstrap_exit_status"
fi

(
  export HOST=127.0.0.1
  export PORT=3001
  export NOTICEPILOT_API_PORT=3001
  export NOTICEPILOT_ENABLE_REFERENCE_FEED=false
  export NOTICEPILOT_ENABLE_SLITE_FEED=false
  export NOTICEPILOT_ENABLE_ACADEMIC_RUNTIME=false
  export NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED=true
  export NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED_PROVISIONING=false
  export NOTICEPILOT_PUBLIC_ACADEMIC_BETA=true
  export NODE_ENV=production
  exec node server/src/index.js
) &
NODE_PID=$!
exit_for_signal

node_ready='false'
for _attempt in $(seq 1 60); do
  exit_for_signal
  if ! kill -0 "$NODE_PID" 2>/dev/null; then
    exit_for_signal
    reap_children
    printf '%s\n' 'NoticePilot API exited during startup.' >&2
    exit 1
  fi

  if node -e '
    const request = fetch("http://127.0.0.1:3001/api/health", {
      headers: { accept: "application/json" },
      signal: AbortSignal.timeout(500),
    })
      .then(async (response) => {
        if (response.status !== 200) process.exit(1)
        const body = await response.json()
        if (body?.status !== "ok") process.exit(1)
      })
      .catch(() => process.exit(1))
    await request
  '; then
    node_ready='true'
    break
  fi

  exit_for_signal

  sleep 0.25
done

if [[ "$node_ready" != 'true' ]]; then
  exit_for_signal
  terminate_child TERM "$NODE_PID"
  reap_children
  printf '%s\n' 'NoticePilot API health check failed.' >&2
  exit 1
fi

(
  export PORT="$PUBLIC_PORT"
  unset NOTICEPILOT_ACADEMIC_DATABASE_URL
  exec caddy run --config deploy/public/Caddyfile --adapter caddyfile
) &
CADDY_PID=$!
exit_for_signal

first_exit_status=0
if wait -n "$NODE_PID" "$CADDY_PID"; then
  first_exit_status=0
else
  first_exit_status=$?
fi

terminate_children TERM
reap_children

exit_for_signal

if [[ "$first_exit_status" -eq 0 ]]; then
  exit 1
fi
exit "$first_exit_status"
