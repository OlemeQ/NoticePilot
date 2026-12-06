#!/usr/bin/env bash
set -euo pipefail

readonly NOTICEPILOT_CONTAINER_NAME="noticepilot-s68-postgres17-test"
readonly NOTICEPILOT_POSTGRES_IMAGE="postgres:17"
readonly NOTICEPILOT_POSTGRES_HOST="127.0.0.1"
readonly NOTICEPILOT_POSTGRES_HOST_PORT="55432"
readonly NOTICEPILOT_POSTGRES_CONTAINER_PORT="5432"
readonly NOTICEPILOT_POSTGRES_DATABASE="noticepilot_test"
readonly NOTICEPILOT_POSTGRES_USER="noticepilot_test"
readonly NOTICEPILOT_DATABASE_URL="postgresql://noticepilot_test@127.0.0.1:55432/noticepilot_test"
readonly NOTICEPILOT_HEALTH_ATTEMPTS="60"

NOTICEPILOT_REPOSITORY_ROOT="$({ cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd; })"
readonly NOTICEPILOT_REPOSITORY_ROOT
readonly NOTICEPILOT_PACKAGE_ROOT="${NOTICEPILOT_REPOSITORY_ROOT}/packages/noticepilot-knu-crawler"

NOTICEPILOT_INSPECT_IMAGE=""
NOTICEPILOT_INSPECT_STATE=""
NOTICEPILOT_INSPECT_HEALTH=""
NOTICEPILOT_INSPECT_HOST_IP=""
NOTICEPILOT_INSPECT_HOST_PORT=""
NOTICEPILOT_INSPECT_BINDING_COUNT=""

usage() {
  cat <<'EOF'
Usage: published-notice-postgres17.sh <ensure|status|test|stop>

  ensure  Create the loopback-only PostgreSQL 17 test container, or safely reuse it.
  status  Verify and report the compatible, healthy test container.
  test    Ensure the container, then run the focused published-notice PostgreSQL suite.
  stop    Stop a compatible container without removing it.
EOF
}

fail() {
  printf 'ERROR: %s\n' "$1" >&2
  exit 1
}

fail_incompatible() {
  fail "incompatible container '${NOTICEPILOT_CONTAINER_NAME}': $1; it was not changed"
}

require_docker() {
  command -v docker >/dev/null 2>&1 || fail "docker is not available on PATH"
}

container_exists() {
  docker inspect "${NOTICEPILOT_CONTAINER_NAME}" >/dev/null 2>&1
}

inspect_container_contract() {
  local summary
  local environment_lines
  local mount_lines
  local mount_type
  local mount_name
  local mount_destination
  local mount_count=0

  summary="$(
    docker inspect --format \
      '{{.Config.Image}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}|{{(index (index .HostConfig.PortBindings "5432/tcp") 0).HostIp}}|{{(index (index .HostConfig.PortBindings "5432/tcp") 0).HostPort}}|{{len (index .HostConfig.PortBindings "5432/tcp")}}' \
      "${NOTICEPILOT_CONTAINER_NAME}"
  )" || fail_incompatible "its runtime configuration cannot be inspected"

  IFS='|' read -r \
    NOTICEPILOT_INSPECT_IMAGE \
    NOTICEPILOT_INSPECT_STATE \
    NOTICEPILOT_INSPECT_HEALTH \
    NOTICEPILOT_INSPECT_HOST_IP \
    NOTICEPILOT_INSPECT_HOST_PORT \
    NOTICEPILOT_INSPECT_BINDING_COUNT <<<"${summary}"

  [[ "${NOTICEPILOT_INSPECT_IMAGE}" == "${NOTICEPILOT_POSTGRES_IMAGE}" ]] || \
    fail_incompatible "expected image ${NOTICEPILOT_POSTGRES_IMAGE}, found ${NOTICEPILOT_INSPECT_IMAGE:-unknown}"
  [[ "${NOTICEPILOT_INSPECT_BINDING_COUNT}" == "1" ]] || \
    fail_incompatible "expected exactly one PostgreSQL port binding"
  [[ "${NOTICEPILOT_INSPECT_HOST_IP}" == "${NOTICEPILOT_POSTGRES_HOST}" ]] || \
    fail_incompatible "expected loopback bind ${NOTICEPILOT_POSTGRES_HOST}, found ${NOTICEPILOT_INSPECT_HOST_IP:-unknown}"
  [[ "${NOTICEPILOT_INSPECT_HOST_PORT}" == "${NOTICEPILOT_POSTGRES_HOST_PORT}" ]] || \
    fail_incompatible "expected host port ${NOTICEPILOT_POSTGRES_HOST_PORT}, found ${NOTICEPILOT_INSPECT_HOST_PORT:-unknown}"

  mount_lines="$(
    docker inspect --format \
      '{{range .Mounts}}{{printf "%s|%s|%s\n" .Type .Name .Destination}}{{end}}' \
      "${NOTICEPILOT_CONTAINER_NAME}"
  )" || fail_incompatible "its mounts cannot be inspected"
  while IFS='|' read -r mount_type mount_name mount_destination; do
    [[ -n "${mount_type}" ]] || continue
    mount_count=$((mount_count + 1))
    [[ "${mount_type}" == "volume" ]] || \
      fail_incompatible "expected no host mount"
    [[ "${mount_name}" =~ ^[0-9a-f]{64}$ ]] || \
      fail_incompatible "expected only Docker's anonymous PostgreSQL data volume mount"
    [[ "${mount_destination}" == "/var/lib/postgresql/data" ]] || \
      fail_incompatible "unexpected mount destination"
  done <<<"${mount_lines}"
  [[ "${mount_count}" == "1" ]] || \
    fail_incompatible "expected exactly one anonymous PostgreSQL data mount"

  environment_lines="$(
    docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' \
      "${NOTICEPILOT_CONTAINER_NAME}"
  )" || fail_incompatible "its environment cannot be inspected"

  printf '%s\n' "${environment_lines}" | grep -Fxq \
    "POSTGRES_DB=${NOTICEPILOT_POSTGRES_DATABASE}" || \
    fail_incompatible "expected POSTGRES_DB=${NOTICEPILOT_POSTGRES_DATABASE}"
  printf '%s\n' "${environment_lines}" | grep -Fxq \
    "POSTGRES_USER=${NOTICEPILOT_POSTGRES_USER}" || \
    fail_incompatible "expected POSTGRES_USER=${NOTICEPILOT_POSTGRES_USER}"
  printf '%s\n' "${environment_lines}" | grep -Fxq \
    'POSTGRES_HOST_AUTH_METHOD=trust' || \
    fail_incompatible "expected loopback-only trust authentication"
}

create_container() {
  docker run --detach \
    --name "${NOTICEPILOT_CONTAINER_NAME}" \
    --restart=no \
    --label 'noticepilot.environment=local-test' \
    --publish "${NOTICEPILOT_POSTGRES_HOST}:${NOTICEPILOT_POSTGRES_HOST_PORT}:${NOTICEPILOT_POSTGRES_CONTAINER_PORT}" \
    --env "POSTGRES_DB=${NOTICEPILOT_POSTGRES_DATABASE}" \
    --env "POSTGRES_USER=${NOTICEPILOT_POSTGRES_USER}" \
    --env 'POSTGRES_HOST_AUTH_METHOD=trust' \
    --health-cmd "pg_isready -U ${NOTICEPILOT_POSTGRES_USER} -d ${NOTICEPILOT_POSTGRES_DATABASE}" \
    --health-interval 1s \
    --health-timeout 5s \
    --health-retries 30 \
    "${NOTICEPILOT_POSTGRES_IMAGE}" >/dev/null
}

wait_until_healthy() {
  local attempt

  for ((attempt = 1; attempt <= NOTICEPILOT_HEALTH_ATTEMPTS; attempt += 1)); do
    inspect_container_contract
    if [[ "${NOTICEPILOT_INSPECT_STATE}" == "running" && "${NOTICEPILOT_INSPECT_HEALTH}" == "healthy" ]]; then
      return 0
    fi
    if [[ "${NOTICEPILOT_INSPECT_STATE}" == "dead" || "${NOTICEPILOT_INSPECT_STATE}" == "exited" ]]; then
      fail "PostgreSQL test container stopped before becoming healthy"
    fi
    sleep 1
  done

  fail "PostgreSQL test container did not become healthy within ${NOTICEPILOT_HEALTH_ATTEMPTS} seconds"
}

verify_server_contract() {
  local server_version
  local database_name

  server_version="$(
    docker exec "${NOTICEPILOT_CONTAINER_NAME}" \
      psql --username "${NOTICEPILOT_POSTGRES_USER}" \
      --dbname "${NOTICEPILOT_POSTGRES_DATABASE}" \
      --tuples-only --no-align --command 'SHOW server_version_num'
  )"
  database_name="$(
    docker exec "${NOTICEPILOT_CONTAINER_NAME}" \
      psql --username "${NOTICEPILOT_POSTGRES_USER}" \
      --dbname "${NOTICEPILOT_POSTGRES_DATABASE}" \
      --tuples-only --no-align --command 'SELECT current_database()'
  )"

  [[ "${server_version}" =~ ^17[0-9]{4}$ ]] || \
    fail_incompatible "expected PostgreSQL 17, found server_version_num=${server_version:-unknown}"
  [[ "${database_name}" == "${NOTICEPILOT_POSTGRES_DATABASE}" ]] || \
    fail_incompatible "expected database ${NOTICEPILOT_POSTGRES_DATABASE}, found ${database_name:-unknown}"
}

ensure_container() {
  require_docker

  if container_exists; then
    inspect_container_contract
    if [[ "${NOTICEPILOT_INSPECT_STATE}" != "running" ]]; then
      docker start "${NOTICEPILOT_CONTAINER_NAME}" >/dev/null
    fi
  else
    create_container
  fi

  wait_until_healthy
  verify_server_contract
  printf 'PostgreSQL 17 test container is ready: %s\n' "${NOTICEPILOT_CONTAINER_NAME}"
}

show_status() {
  require_docker
  container_exists || fail "PostgreSQL test container is absent; run 'ensure' first"
  inspect_container_contract
  [[ "${NOTICEPILOT_INSPECT_STATE}" == "running" ]] || \
    fail "PostgreSQL test container is ${NOTICEPILOT_INSPECT_STATE:-not running}"
  [[ "${NOTICEPILOT_INSPECT_HEALTH}" == "healthy" ]] || \
    fail "PostgreSQL test container health is ${NOTICEPILOT_INSPECT_HEALTH:-unknown}"
  verify_server_contract
  printf 'container=%s\n' "${NOTICEPILOT_CONTAINER_NAME}"
  printf 'image=%s\n' "${NOTICEPILOT_INSPECT_IMAGE}"
  printf 'state=%s health=%s\n' "${NOTICEPILOT_INSPECT_STATE}" "${NOTICEPILOT_INSPECT_HEALTH}"
  printf 'endpoint=%s:%s\n' "${NOTICEPILOT_POSTGRES_HOST}" "${NOTICEPILOT_POSTGRES_HOST_PORT}"
  printf 'database=%s server_version_num=17xxxx\n' "${NOTICEPILOT_POSTGRES_DATABASE}"
}

run_focused_tests() {
  local test_python="${NOTICEPILOT_TEST_PYTHON:-python3}"
  local prior_pythonpath="${PYTHONPATH:-}"

  ensure_container
  command -v "${test_python}" >/dev/null 2>&1 || \
    fail "test Python is unavailable: ${test_python}; set NOTICEPILOT_TEST_PYTHON"
  command -v node >/dev/null 2>&1 || fail "Node.js is unavailable on PATH"
  docker exec "${NOTICEPILOT_CONTAINER_NAME}" dropdb \
    --username "${NOTICEPILOT_POSTGRES_USER}" \
    --if-exists \
    --force \
    "${NOTICEPILOT_POSTGRES_DATABASE}" >/dev/null
  docker exec "${NOTICEPILOT_CONTAINER_NAME}" createdb \
    --username "${NOTICEPILOT_POSTGRES_USER}" \
    --owner "${NOTICEPILOT_POSTGRES_USER}" \
    --template template0 \
    "${NOTICEPILOT_POSTGRES_DATABASE}" >/dev/null

  cd "${NOTICEPILOT_PACKAGE_ROOT}/tests"
  NOTICEPILOT_TEST_POSTGRES=true \
  NOTICEPILOT_ACADEMIC_DATABASE_URL="${NOTICEPILOT_DATABASE_URL}" \
  PYTHONDONTWRITEBYTECODE=1 \
  PYTHONPATH="${NOTICEPILOT_PACKAGE_ROOT}:${NOTICEPILOT_PACKAGE_ROOT}/tests${prior_pythonpath:+:${prior_pythonpath}}" \
    "${test_python}" -B -m unittest -v \
      test_academic_postgres_migrations.py \
      test_published_notice_calendar_contracts.py \
      test_published_notice_calendar_postgres.py \
      test_published_notice_subscription_postgres.py

  cd "${NOTICEPILOT_REPOSITORY_ROOT}"
  PYTHONDONTWRITEBYTECODE=1 \
  PYTHONPATH="${NOTICEPILOT_PACKAGE_ROOT}:${NOTICEPILOT_REPOSITORY_ROOT}/server/python" \
    "${test_python}" -B -m unittest -v \
      server/python/tests/test_published_notice_academic_isolation_fingerprint.py

  NOTICEPILOT_TEST_POSTGRES=true \
  NOTICEPILOT_TEST_POSTGRES_RESTART=true \
  NOTICEPILOT_TEST_POSTGRES_CONTAINER="${NOTICEPILOT_CONTAINER_NAME}" \
  NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL="${NOTICEPILOT_DATABASE_URL}" \
  NOTICEPILOT_PYTHON="${test_python}" \
  PYTHONDONTWRITEBYTECODE=1 \
    node --test \
      server/src/__tests__/publishedNoticeSubscriptionBridge.test.js \
      server/src/__tests__/publishedNoticeSubscriptionGateway.test.js \
      server/src/__tests__/publishedNoticeSubscriptionRoutes.test.js \
      server/src/__tests__/publishedNoticeSubscriptionPostgresE2E.test.js
}

stop_container() {
  require_docker
  if ! container_exists; then
    printf 'PostgreSQL test container is already absent; nothing to stop\n'
    return 0
  fi

  inspect_container_contract
  if [[ "${NOTICEPILOT_INSPECT_STATE}" == "running" ]]; then
    docker stop "${NOTICEPILOT_CONTAINER_NAME}" >/dev/null
  fi
  printf 'PostgreSQL test container is stopped and was not removed: %s\n' \
    "${NOTICEPILOT_CONTAINER_NAME}"
}

main() {
  if [[ "$#" != "1" ]]; then
    usage >&2
    exit 64
  fi

  case "$1" in
    ensure)
      ensure_container
      ;;
    status)
      show_status
      ;;
    test)
      run_focused_tests
      ;;
    stop)
      stop_container
      ;;
    *)
      usage >&2
      exit 64
      ;;
  esac
}

main "$@"
