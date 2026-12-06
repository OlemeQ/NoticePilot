#!/usr/bin/env bash
set -euo pipefail

readonly SMOKE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly RUNTIME_DIR="$(mktemp -d "${TMPDIR:-/tmp}/noticepilot-public-beta.XXXXXX")"
readonly CAPABILITY_STATE_PATH="$RUNTIME_DIR/capabilities.json"
readonly ENV_FILE="$RUNTIME_DIR/compose.env"
readonly COMPOSE_PROJECT="npbeta_$(node -e 'process.stdout.write(require("node:crypto").randomBytes(8).toString("hex"))')"
readonly COMPOSE_CONFIG_TIMEOUT_SECONDS=30
readonly COMPOSE_BUILD_TIMEOUT_SECONDS=240
readonly COMPOSE_STARTUP_TIMEOUT_SECONDS=120
readonly COMPOSE_CLEANUP_TIMEOUT_SECONDS=30
COMPOSE_COMMAND=''
CLEANUP_COMPLETE='false'
CLEANUP_IN_PROGRESS='false'
CLEANUP_STATUS=0
CLEANUP_FAILURE_REPORTED='false'
ACTIVE_CHILD_PID=''
WATCHDOG_PID=''

umask 077
chmod 0700 "$RUNTIME_DIR"
: > "$CAPABILITY_STATE_PATH"
chmod 0600 "$CAPABILITY_STATE_PATH"

terminate_active_child() {
  local signal="$1"

  if [[ -z "$ACTIVE_CHILD_PID" ]] || ! kill -0 "$ACTIVE_CHILD_PID" 2>/dev/null; then
    ACTIVE_CHILD_PID=''
    return 0
  fi

  kill "-$signal" "$ACTIVE_CHILD_PID" 2>/dev/null || true
  for _attempt in {1..20}; do
    if ! kill -0 "$ACTIVE_CHILD_PID" 2>/dev/null; then
      wait "$ACTIVE_CHILD_PID" 2>/dev/null || true
      ACTIVE_CHILD_PID=''
      return 0
    fi
    sleep 0.1
  done
  kill -KILL "$ACTIVE_CHILD_PID" 2>/dev/null || true
  wait "$ACTIVE_CHILD_PID" 2>/dev/null || true
  ACTIVE_CHILD_PID=''
}

stop_watchdog() {
  if [[ -n "$WATCHDOG_PID" ]] && kill -0 "$WATCHDOG_PID" 2>/dev/null; then
    kill -TERM "$WATCHDOG_PID" 2>/dev/null || true
  fi
  if [[ -n "$WATCHDOG_PID" ]]; then
    wait "$WATCHDOG_PID" 2>/dev/null || true
  fi
  WATCHDOG_PID=''
}

run_tracked_command() {
  local command_status=0

  "$@" &
  ACTIVE_CHILD_PID=$!
  if wait "$ACTIVE_CHILD_PID"; then
    command_status=0
  else
    command_status=$?
  fi
  ACTIVE_CHILD_PID=''
  return "$command_status"
}

run_bounded_command() {
  local timeout_seconds="$1"
  local command_status=0
  shift

  "$@" &
  ACTIVE_CHILD_PID=$!
  node -e '
    const pid = Number(process.argv[1])
    const timeoutMilliseconds = Number(process.argv[2]) * 1000
    setTimeout(() => {
      try { process.kill(pid, "SIGTERM") } catch {}
    }, timeoutMilliseconds)
    setTimeout(() => {
      try { process.kill(pid, "SIGKILL") } catch {}
    }, timeoutMilliseconds + 2000)
  ' "$ACTIVE_CHILD_PID" "$timeout_seconds" &
  WATCHDOG_PID=$!

  if wait "$ACTIVE_CHILD_PID"; then
    command_status=0
  else
    command_status=$?
  fi
  ACTIVE_CHILD_PID=''
  stop_watchdog
  return "$command_status"
}

run_compose_bounded() {
  local timeout_seconds="$1"
  shift

  if [[ "$COMPOSE_COMMAND" == 'docker-compose' ]]; then
    run_bounded_command "$timeout_seconds" \
      docker-compose --project-name "$COMPOSE_PROJECT" --file "$SMOKE_ROOT/docker-compose.public-beta.yml" --env-file "$ENV_FILE" "$@"
  else
    run_bounded_command "$timeout_seconds" \
      docker compose --project-name "$COMPOSE_PROJECT" --file "$SMOKE_ROOT/docker-compose.public-beta.yml" --env-file "$ENV_FILE" "$@"
  fi
}

remove_private_state() {
  local private_state_status=0
  local runtime_directory_status=0

  if rm -f "$CAPABILITY_STATE_PATH" "$ENV_FILE"; then
    :
  else
    private_state_status=$?
  fi
  if rmdir "$RUNTIME_DIR" 2>/dev/null; then
    :
  else
    runtime_directory_status=$?
    if [[ ! -e "$RUNTIME_DIR" ]]; then
      runtime_directory_status=0
    elif [[ "$private_state_status" -eq 0 ]]; then
      private_state_status="$runtime_directory_status"
    fi
  fi

  return "$private_state_status"
}

report_cleanup_failure() {
  if [[ "$CLEANUP_STATUS" -ne 0 && "$CLEANUP_FAILURE_REPORTED" == 'false' ]]; then
    CLEANUP_FAILURE_REPORTED='true'
    printf '%s\n' 'public_beta_smoke_cleanup_failed' >&2
  fi
}

cleanup() {
  if [[ "$CLEANUP_COMPLETE" == 'true' ]]; then
    return 0
  fi
  if [[ "$CLEANUP_IN_PROGRESS" == 'true' ]]; then
    CLEANUP_STATUS=1
    report_cleanup_failure
    return 1
  fi
  CLEANUP_IN_PROGRESS='true'

  local cleanup_status=0
  if [[ -n "$COMPOSE_COMMAND" ]]; then
    if run_compose_bounded "$COMPOSE_CLEANUP_TIMEOUT_SECONDS" \
      down -v --rmi local --remove-orphans >/dev/null 2>&1; then
      :
    else
      cleanup_status=$?
    fi

    local containers volumes networks images
    if containers="$(docker ps -a --filter "label=com.docker.compose.project=$COMPOSE_PROJECT" --quiet)" \
      && volumes="$(docker volume ls --filter "label=com.docker.compose.project=$COMPOSE_PROJECT" --quiet)" \
      && networks="$(docker network ls --filter "label=com.docker.compose.project=$COMPOSE_PROJECT" --quiet)" \
      && images="$(docker image ls --filter "label=com.docker.compose.project=$COMPOSE_PROJECT" --quiet)"; then
      if [[ -n "$containers$volumes$networks$images" && "$cleanup_status" -eq 0 ]]; then
        cleanup_status=1
      fi
    elif [[ "$cleanup_status" -eq 0 ]]; then
      cleanup_status=1
    fi
  fi
  local private_state_status=0
  if remove_private_state; then
    :
  else
    private_state_status=$?
    if [[ "$cleanup_status" -eq 0 ]]; then
      cleanup_status="$private_state_status"
    fi
  fi
  CLEANUP_STATUS="$cleanup_status"
  CLEANUP_IN_PROGRESS='false'
  CLEANUP_COMPLETE='true'
  report_cleanup_failure
  return "$cleanup_status"
}

handle_signal() {
  local signal="$1"
  local exit_status="$2"
  local private_state_status=0

  trap 'remove_private_state' SIGINT SIGTERM
  stop_watchdog
  if [[ "$CLEANUP_IN_PROGRESS" == 'true' ]]; then
    CLEANUP_STATUS=1
    report_cleanup_failure
  fi
  terminate_active_child "$signal"
  if cleanup; then
    :
  fi
  CLEANUP_COMPLETE='true'
  if remove_private_state; then
    :
  else
    private_state_status=$?
    if [[ "$CLEANUP_STATUS" -eq 0 ]]; then
      CLEANUP_STATUS="$private_state_status"
    fi
    report_cleanup_failure
  fi
  exit "$exit_status"
}

main() {
  trap cleanup EXIT
  trap 'handle_signal INT 130' SIGINT
  trap 'handle_signal TERM 143' SIGTERM

  if docker compose version >/dev/null 2>&1; then
    COMPOSE_COMMAND='docker'
  elif command -v docker-compose >/dev/null 2>&1 && docker version >/dev/null 2>&1; then
    COMPOSE_COMMAND='docker-compose'
  else
    printf '%s\n' 'public beta smoke setup failed' >&2
    exit 1
  fi

  readonly POSTGRES_PASSWORD="$(node -e 'process.stdout.write(require("node:crypto").randomBytes(48).toString("base64url"))')"
  export POSTGRES_PASSWORD
  printf 'POSTGRES_PASSWORD=%s\n' "$POSTGRES_PASSWORD" > "$ENV_FILE"
  chmod 0600 "$ENV_FILE"

  primary_status=0
  cleanup_status=0

  cd "$SMOKE_ROOT"
  if run_compose_bounded "$COMPOSE_CONFIG_TIMEOUT_SECONDS" config --quiet >/dev/null 2>&1; then
    printf '%s\n' 'public_beta_compose_config_pass'
  else
    primary_status=$?
  fi

  if [[ "$primary_status" -eq 0 ]]; then
    if run_compose_bounded "$COMPOSE_BUILD_TIMEOUT_SECONDS" build >/dev/null 2>&1; then
      printf '%s\n' 'public_beta_image_build_pass'
    else
      primary_status=$?
    fi
  fi

  if [[ "$primary_status" -eq 0 ]]; then
    if run_compose_bounded "$COMPOSE_STARTUP_TIMEOUT_SECONDS" up --detach --no-build >/dev/null 2>&1; then
      printf '%s\n' 'public_beta_startup_pass'
    else
      primary_status=$?
    fi
  fi

  if [[ "$primary_status" -eq 0 ]]; then
    if run_tracked_command env \
      PUBLIC_BETA_COMPOSE_COMMAND="$COMPOSE_COMMAND" \
      PUBLIC_BETA_COMPOSE_PROJECT="$COMPOSE_PROJECT" \
      node scripts/public-beta-readiness-smoke.mjs; then
      :
    else
      primary_status=$?
    fi
  fi

  if [[ "$primary_status" -eq 0 ]]; then
    if run_tracked_command env \
      PUBLIC_BETA_COMPOSE_COMMAND="$COMPOSE_COMMAND" \
      PUBLIC_BETA_COMPOSE_PROJECT="$COMPOSE_PROJECT" \
      PUBLIC_BETA_CAPABILITY_STATE_PATH="$CAPABILITY_STATE_PATH" \
      node scripts/public-beta-smoke.mjs; then
      printf '%s\n' 'public_beta_resource_mutation_pass'
    else
      primary_status=$?
    fi
  fi

  if cleanup; then
    printf '%s\n' 'public_beta_cleanup_pass'
  fi
  cleanup_status="$CLEANUP_STATUS"

  if bash "$SMOKE_ROOT/scripts/public-beta-smoke-exit-policy.sh" "$primary_status" "$cleanup_status"; then
    printf '%s\n' 'public_beta_smoke_pass'
    exit 0
  else
    exit "$?"
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
