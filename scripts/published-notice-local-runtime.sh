#!/usr/bin/env bash
set -euo pipefail

readonly NOTICEPILOT_CONTAINER_NAME='noticepilot-published-local-postgres17'
readonly NOTICEPILOT_VOLUME_NAME='noticepilot-published-local-postgres17-data'
readonly NOTICEPILOT_POSTGRES_IMAGE='postgres:17'
readonly NOTICEPILOT_POSTGRES_HOST='127.0.0.1'
readonly NOTICEPILOT_POSTGRES_HOST_PORT='55433'
readonly NOTICEPILOT_POSTGRES_CONTAINER_PORT='5432'
readonly NOTICEPILOT_POSTGRES_DATABASE='noticepilot_local'
readonly NOTICEPILOT_POSTGRES_USER='noticepilot_local'
readonly NOTICEPILOT_SERVER_PORT='18766'
readonly NOTICEPILOT_HEALTH_ATTEMPTS='60'
readonly NOTICEPILOT_LAUNCHD_UNLOAD_ATTEMPTS='50'
readonly NOTICEPILOT_LAUNCHD_UNLOAD_POLL_SECONDS='0.1'

NOTICEPILOT_REPOSITORY_ROOT="$({ cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P; })"
readonly NOTICEPILOT_REPOSITORY_ROOT
readonly NOTICEPILOT_PACKAGE_ROOT="${NOTICEPILOT_REPOSITORY_ROOT}/packages/noticepilot-knu-crawler"
NOTICEPILOT_RUNTIME_ROOT="${NOTICEPILOT_LOCAL_RUNTIME_ROOT:-${HOME:?HOME is required for default local runtime paths}/Library/Application Support/NoticePilot/published-notice}"
readonly NOTICEPILOT_RUNTIME_ROOT
readonly NOTICEPILOT_PASSWORD_FILE="${NOTICEPILOT_RUNTIME_ROOT}/postgres-password"
readonly NOTICEPILOT_ADMIN_KEY_FILE="${NOTICEPILOT_RUNTIME_ROOT}/admin-key"
readonly NOTICEPILOT_VENV="${NOTICEPILOT_RUNTIME_ROOT}/venv"
readonly NOTICEPILOT_REQUIREMENTS_MARKER="${NOTICEPILOT_RUNTIME_ROOT}/requirements.sha256"
readonly NOTICEPILOT_REFRESH_LOCK="${NOTICEPILOT_RUNTIME_ROOT}/refresh.lock"
readonly NOTICEPILOT_REFRESH_HISTORY="${NOTICEPILOT_RUNTIME_ROOT}/refresh-history.jsonl"
readonly NOTICEPILOT_REFRESH_LAST="${NOTICEPILOT_RUNTIME_ROOT}/last-refresh.json"
readonly NOTICEPILOT_REFRESH_LOG_LIMIT='262144'
readonly NOTICEPILOT_BACKUP_ROOT="${NOTICEPILOT_RUNTIME_ROOT}/backups"
readonly NOTICEPILOT_BACKUP_FORMAT='noticepilot.postgresql17.custom.v0.1'
readonly NOTICEPILOT_APP_ROOT="${NOTICEPILOT_RUNTIME_ROOT}/app"
readonly NOTICEPILOT_APP_PREVIOUS="${NOTICEPILOT_RUNTIME_ROOT}/app.previous"
NOTICEPILOT_HOST_PYTHON="${NOTICEPILOT_LOCAL_HOST_PYTHON:-python3}"
readonly NOTICEPILOT_HOST_PYTHON
NOTICEPILOT_LAUNCH_AGENTS_ROOT="${NOTICEPILOT_LOCAL_LAUNCH_AGENTS_ROOT:-${HOME:?HOME is required for default local runtime paths}/Library/LaunchAgents}"
readonly NOTICEPILOT_LAUNCH_AGENTS_ROOT
readonly NOTICEPILOT_SERVER_LABEL='com.noticepilot.published-notice-server'
readonly NOTICEPILOT_REFRESH_LABEL='com.noticepilot.published-notice-refresh'
readonly NOTICEPILOT_LAN_LABEL='com.noticepilot.published-notice-lan'
readonly NOTICEPILOT_SERVER_TEMPLATE="${NOTICEPILOT_REPOSITORY_ROOT}/config/launchd/${NOTICEPILOT_SERVER_LABEL}.plist.template"
readonly NOTICEPILOT_REFRESH_TEMPLATE="${NOTICEPILOT_REPOSITORY_ROOT}/config/launchd/${NOTICEPILOT_REFRESH_LABEL}.plist.template"
readonly NOTICEPILOT_LAN_TEMPLATE="${NOTICEPILOT_REPOSITORY_ROOT}/config/launchd/${NOTICEPILOT_LAN_LABEL}.plist.template"
readonly NOTICEPILOT_SERVER_PLIST="${NOTICEPILOT_LAUNCH_AGENTS_ROOT}/${NOTICEPILOT_SERVER_LABEL}.plist"
readonly NOTICEPILOT_REFRESH_PLIST="${NOTICEPILOT_LAUNCH_AGENTS_ROOT}/${NOTICEPILOT_REFRESH_LABEL}.plist"
readonly NOTICEPILOT_LAN_PLIST="${NOTICEPILOT_LAUNCH_AGENTS_ROOT}/${NOTICEPILOT_LAN_LABEL}.plist"

NOTICEPILOT_INSPECT_IMAGE=''
NOTICEPILOT_INSPECT_STATE=''
NOTICEPILOT_INSPECT_HEALTH=''
NOTICEPILOT_INSPECT_RESTART=''
NOTICEPILOT_INSPECT_HOST_IP=''
NOTICEPILOT_INSPECT_HOST_PORT=''
NOTICEPILOT_INSPECT_BINDING_COUNT=''
NOTICEPILOT_REFRESH_LOCK_OWNED='false'
NOTICEPILOT_RESTORE_DATABASE=''

usage() {
  cat <<'EOF'
Usage: published-notice-local-runtime.sh <init|ensure|status|run-server|refresh|backup|restore-rehearsal|prune-backups|install-launchd|sync-installed-runtime|launchd-status|stop-db>

  init        Create or safely reuse the private runtime, persistent PostgreSQL 17, and migrations.
  ensure      Validate and start the existing runtime, then apply identical pending migrations.
  status      Report only non-secret local runtime status.
  run-server  Ensure the runtime, then run the published-notice Node server on loopback.
  refresh     Perform one bounded seven-source incremental personal refresh.
  backup      Create one private PostgreSQL custom archive and integrity manifest.
  restore-rehearsal --backup /absolute/private/path.dump
              Restore a validated archive into an isolated temporary database and compare all rows.
  prune-backups --keep-latest 2 --confirm-delete
              Validate every private backup pair, then retain only the latest two.
  install-launchd
              Render and activate the personal server, hourly refresh, and LAN user agents.
  sync-installed-runtime
              Atomically align only the validated installed runtime script with this copy.
  launchd-status
              Report whether all three personal user agents are loaded.
  stop-db     Stop the compatible PostgreSQL container without removing it or its volume.
EOF
}

fail() {
  printf 'ERROR: %s\n' "$1" >&2
  exit 1
}

fail_incompatible() {
  fail "incompatible personal runtime: $1; it was not changed"
}

file_mode() {
  if stat -f '%Lp' "$1" >/dev/null 2>&1; then
    stat -f '%Lp' "$1"
  else
    stat -c '%a' "$1"
  fi
}

file_uid() {
  if stat -f '%u' "$1" >/dev/null 2>&1; then
    stat -f '%u' "$1"
  else
    stat -c '%u' "$1"
  fi
}

file_size() {
  if stat -f '%z' "$1" >/dev/null 2>&1; then
    stat -f '%z' "$1"
  else
    stat -c '%s' "$1"
  fi
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || fail "required command is unavailable: $1"
}

validate_runtime_root_value() {
  [[ "${NOTICEPILOT_RUNTIME_ROOT}" == /* ]] || fail 'runtime root must be absolute'
  [[ "${NOTICEPILOT_RUNTIME_ROOT}" != *','* ]] || fail 'runtime root must not contain commas'
  case "${NOTICEPILOT_RUNTIME_ROOT}/" in
    "${NOTICEPILOT_REPOSITORY_ROOT}/"*)
      fail 'runtime root must remain outside the repository'
      ;;
  esac
}

create_runtime_root() {
  validate_runtime_root_value
  [[ ! -L "${NOTICEPILOT_RUNTIME_ROOT}" ]] || fail_incompatible 'runtime root is a symlink'
  mkdir -p "${NOTICEPILOT_RUNTIME_ROOT}"
  chmod 700 "${NOTICEPILOT_RUNTIME_ROOT}"
  validate_runtime_root
}

validate_runtime_root() {
  validate_runtime_root_value
  [[ -d "${NOTICEPILOT_RUNTIME_ROOT}" && ! -L "${NOTICEPILOT_RUNTIME_ROOT}" ]] || \
    fail_incompatible 'runtime root is missing or not a regular directory'
  local resolved
  resolved="$({ cd "${NOTICEPILOT_RUNTIME_ROOT}" && pwd -P; })"
  [[ "${resolved}" == "${NOTICEPILOT_RUNTIME_ROOT}" ]] || \
    fail_incompatible 'runtime root resolves through an alias or symlink'
  [[ "$(file_uid "${NOTICEPILOT_RUNTIME_ROOT}")" == "$(id -u)" ]] || \
    fail_incompatible 'runtime root has a different owner'
  [[ "$(file_mode "${NOTICEPILOT_RUNTIME_ROOT}")" == '700' ]] || \
    fail_incompatible 'runtime root must have mode 0700'
}

validate_secret_file() {
  local path="$1"
  [[ -f "${path}" && ! -L "${path}" ]] || \
    fail_incompatible "secret file is missing or not regular: ${path##*/}"
  [[ "$(file_uid "${path}")" == "$(id -u)" ]] || \
    fail_incompatible "secret file has a different owner: ${path##*/}"
  [[ "$(file_mode "${path}")" == '600' ]] || \
    fail_incompatible "secret file must have mode 0600: ${path##*/}"
  local value
  value="$(tr -d '\r\n' < "${path}")"
  [[ "${value}" =~ ^[A-Za-z0-9_-]+$ \
    && "${#value}" -ge 32 \
    && "${#value}" -le 256 ]] || \
    fail_incompatible "secret file has an invalid shape: ${path##*/}"
}

validate_private_runtime_file() {
  local path="$1"
  [[ -f "${path}" && ! -L "${path}" ]] || \
    fail_incompatible "private runtime file is not regular: ${path##*/}"
  [[ "$(file_uid "${path}")" == "$(id -u)" ]] || \
    fail_incompatible "private runtime file has a different owner: ${path##*/}"
  [[ "$(file_mode "${path}")" == '600' ]] || \
    fail_incompatible "private runtime file must have mode 0600: ${path##*/}"
}

validate_private_runtime_directory() {
  local path="$1"
  [[ -d "${path}" && ! -L "${path}" ]] || \
    fail_incompatible "private runtime directory is invalid: ${path##*/}"
  [[ "$(file_uid "${path}")" == "$(id -u)" ]] || \
    fail_incompatible "private runtime directory has a different owner: ${path##*/}"
  [[ "$(file_mode "${path}")" == '700' ]] || \
    fail_incompatible "private runtime directory must have mode 0700: ${path##*/}"
}

create_secret_file() {
  local path="$1"
  if [[ -e "${path}" || -L "${path}" ]]; then
    validate_secret_file "${path}"
    return
  fi
  local temporary="${path}.tmp.$$"
  umask 077
  openssl rand -base64 48 \
    | tr '+/' '-_' \
    | tr -d '=\r\n' > "${temporary}"
  chmod 600 "${temporary}"
  local value
  value="$(tr -d '\r\n' < "${temporary}")"
  [[ "${value}" =~ ^[A-Za-z0-9_-]+$ \
    && "${#value}" -ge 32 \
    && "${#value}" -le 256 ]] || \
    fail 'generated secret has an invalid shape'
  mv "${temporary}" "${path}"
  validate_secret_file "${path}"
}

requirements_checksum() {
  shasum -a 256 "${NOTICEPILOT_PACKAGE_ROOT}/requirements.txt" | awk '{print $1}'
}

create_python_runtime() {
  local expected_checksum
  expected_checksum="$(requirements_checksum)"
  if [[ -e "${NOTICEPILOT_VENV}" || -L "${NOTICEPILOT_VENV}" ]]; then
    validate_python_runtime "${expected_checksum}"
    return
  fi
  local temporary="${NOTICEPILOT_VENV}.tmp.$$"
  "${NOTICEPILOT_HOST_PYTHON}" -m venv "${temporary}"
  "${temporary}/bin/python" -m pip install \
    --disable-pip-version-check \
    --no-input \
    -r "${NOTICEPILOT_PACKAGE_ROOT}/requirements.txt"
  mv "${temporary}" "${NOTICEPILOT_VENV}"
  umask 077
  printf '%s\n' "${expected_checksum}" > "${NOTICEPILOT_REQUIREMENTS_MARKER}"
  chmod 600 "${NOTICEPILOT_REQUIREMENTS_MARKER}"
  validate_python_runtime "${expected_checksum}"
}

validate_python_runtime() {
  local expected_checksum="${1:-$(requirements_checksum)}"
  [[ -d "${NOTICEPILOT_VENV}" && ! -L "${NOTICEPILOT_VENV}" ]] || \
    fail_incompatible 'Python virtual environment is missing or invalid'
  [[ -x "${NOTICEPILOT_VENV}/bin/python" ]] || \
    fail_incompatible 'Python virtual environment interpreter is missing'
  [[ -f "${NOTICEPILOT_REQUIREMENTS_MARKER}" && ! -L "${NOTICEPILOT_REQUIREMENTS_MARKER}" ]] || \
    fail_incompatible 'requirements checksum marker is missing'
  [[ "$(file_mode "${NOTICEPILOT_REQUIREMENTS_MARKER}")" == '600' ]] || \
    fail_incompatible 'requirements checksum marker must have mode 0600'
  [[ "$(tr -d '\r\n' < "${NOTICEPILOT_REQUIREMENTS_MARKER}")" == "${expected_checksum}" ]] || \
    fail_incompatible 'reviewed Python requirements changed; recreate only with separate approval'
}

volume_exists() {
  docker volume inspect "${NOTICEPILOT_VOLUME_NAME}" >/dev/null 2>&1
}

validate_volume() {
  local label
  label="$(docker volume inspect --format '{{index .Labels "noticepilot.environment"}}' "${NOTICEPILOT_VOLUME_NAME}")" || \
    fail_incompatible 'persistent volume cannot be inspected'
  [[ "${label}" == 'local-personal' ]] || \
    fail_incompatible 'persistent volume has an unexpected ownership label'
}

ensure_volume() {
  if volume_exists; then
    validate_volume
    return
  fi
  docker volume create \
    --label 'noticepilot.environment=local-personal' \
    "${NOTICEPILOT_VOLUME_NAME}" >/dev/null
  validate_volume
}

container_exists() {
  docker inspect "${NOTICEPILOT_CONTAINER_NAME}" >/dev/null 2>&1
}

inspect_container_contract() {
  local summary
  summary="$(
    docker inspect --format \
      '{{.Config.Image}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}|{{.HostConfig.RestartPolicy.Name}}|{{(index (index .HostConfig.PortBindings "5432/tcp") 0).HostIp}}|{{(index (index .HostConfig.PortBindings "5432/tcp") 0).HostPort}}|{{len (index .HostConfig.PortBindings "5432/tcp")}}' \
      "${NOTICEPILOT_CONTAINER_NAME}"
  )" || fail_incompatible 'container configuration cannot be inspected'
  IFS='|' read -r \
    NOTICEPILOT_INSPECT_IMAGE \
    NOTICEPILOT_INSPECT_STATE \
    NOTICEPILOT_INSPECT_HEALTH \
    NOTICEPILOT_INSPECT_RESTART \
    NOTICEPILOT_INSPECT_HOST_IP \
    NOTICEPILOT_INSPECT_HOST_PORT \
    NOTICEPILOT_INSPECT_BINDING_COUNT <<<"${summary}"

  [[ "${NOTICEPILOT_INSPECT_IMAGE}" == "${NOTICEPILOT_POSTGRES_IMAGE}" ]] || \
    fail_incompatible "expected image ${NOTICEPILOT_POSTGRES_IMAGE}"
  [[ "${NOTICEPILOT_INSPECT_RESTART}" == 'unless-stopped' ]] || \
    fail_incompatible 'container restart policy must be unless-stopped'
  [[ "${NOTICEPILOT_INSPECT_BINDING_COUNT}" == '1' ]] || \
    fail_incompatible 'expected exactly one PostgreSQL port binding'
  [[ "${NOTICEPILOT_INSPECT_HOST_IP}" == "${NOTICEPILOT_POSTGRES_HOST}" ]] || \
    fail_incompatible 'PostgreSQL must bind only to loopback'
  [[ "${NOTICEPILOT_INSPECT_HOST_PORT}" == "${NOTICEPILOT_POSTGRES_HOST_PORT}" ]] || \
    fail_incompatible "expected host port ${NOTICEPILOT_POSTGRES_HOST_PORT}"

  local mount_lines mount_type mount_source mount_destination mount_rw
  local docker_desktop_password_file="/host_mnt${NOTICEPILOT_PASSWORD_FILE}"
  local mount_count=0 volume_count=0 secret_count=0
  mount_lines="$(
    docker inspect --format \
      '{{range .Mounts}}{{printf "%s|" .Type}}{{if eq .Type "volume"}}{{printf "%s" .Name}}{{else}}{{printf "%s" .Source}}{{end}}{{printf "|%s|%t\n" .Destination .RW}}{{end}}' \
      "${NOTICEPILOT_CONTAINER_NAME}"
  )" || fail_incompatible 'container mounts cannot be inspected'
  while IFS='|' read -r mount_type mount_source mount_destination mount_rw; do
    [[ -n "${mount_type}" ]] || continue
    mount_count=$((mount_count + 1))
    if [[ "${mount_type}" == 'volume' \
      && "${mount_source}" == "${NOTICEPILOT_VOLUME_NAME}" \
      && "${mount_destination}" == '/var/lib/postgresql/data' \
      && "${mount_rw}" == 'true' ]]; then
      volume_count=$((volume_count + 1))
    elif [[ "${mount_type}" == 'bind' \
      && ( "${mount_source}" == "${NOTICEPILOT_PASSWORD_FILE}" \
        || "${mount_source}" == "${docker_desktop_password_file}" ) \
      && "${mount_destination}" == '/run/secrets/postgres-password' \
      && "${mount_rw}" == 'false' ]]; then
      secret_count=$((secret_count + 1))
    else
      fail_incompatible 'container has an unexpected mount'
    fi
  done <<<"${mount_lines}"
  [[ "${mount_count}" == '2' && "${volume_count}" == '1' && "${secret_count}" == '1' ]] || \
    fail_incompatible 'container mount contract is incomplete'

  local environment_lines
  environment_lines="$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "${NOTICEPILOT_CONTAINER_NAME}")" || \
    fail_incompatible 'container environment cannot be inspected'
  printf '%s\n' "${environment_lines}" | grep -Fxq "POSTGRES_DB=${NOTICEPILOT_POSTGRES_DATABASE}" || \
    fail_incompatible 'container database name is unexpected'
  printf '%s\n' "${environment_lines}" | grep -Fxq "POSTGRES_USER=${NOTICEPILOT_POSTGRES_USER}" || \
    fail_incompatible 'container database user is unexpected'
  printf '%s\n' "${environment_lines}" | grep -Fxq 'POSTGRES_PASSWORD_FILE=/run/secrets/postgres-password' || \
    fail_incompatible 'container password-file configuration is missing'
  if printf '%s\n' "${environment_lines}" | grep -Eq '^POSTGRES_PASSWORD='; then
    fail_incompatible 'literal database password must not be stored in container environment'
  fi
}

create_container() {
  docker run --detach \
    --name "${NOTICEPILOT_CONTAINER_NAME}" \
    --restart unless-stopped \
    --label 'noticepilot.environment=local-personal' \
    --publish "${NOTICEPILOT_POSTGRES_HOST}:${NOTICEPILOT_POSTGRES_HOST_PORT}:${NOTICEPILOT_POSTGRES_CONTAINER_PORT}" \
    --env "POSTGRES_DB=${NOTICEPILOT_POSTGRES_DATABASE}" \
    --env "POSTGRES_USER=${NOTICEPILOT_POSTGRES_USER}" \
    --env 'POSTGRES_PASSWORD_FILE=/run/secrets/postgres-password' \
    --mount "type=volume,src=${NOTICEPILOT_VOLUME_NAME},dst=/var/lib/postgresql/data" \
    --mount "type=bind,src=${NOTICEPILOT_PASSWORD_FILE},dst=/run/secrets/postgres-password,readonly" \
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
    if [[ "${NOTICEPILOT_INSPECT_STATE}" == 'running' && "${NOTICEPILOT_INSPECT_HEALTH}" == 'healthy' ]]; then
      return
    fi
    if [[ "${NOTICEPILOT_INSPECT_STATE}" == 'dead' || "${NOTICEPILOT_INSPECT_STATE}" == 'exited' ]]; then
      fail 'personal PostgreSQL stopped before becoming healthy'
    fi
    sleep 1
  done
  fail 'personal PostgreSQL did not become healthy within 60 seconds'
}

verify_postgres_identity() {
  local server_version database_name
  server_version="$(docker exec "${NOTICEPILOT_CONTAINER_NAME}" psql \
    --username "${NOTICEPILOT_POSTGRES_USER}" \
    --dbname "${NOTICEPILOT_POSTGRES_DATABASE}" \
    --tuples-only --no-align --command 'SHOW server_version_num')"
  database_name="$(docker exec "${NOTICEPILOT_CONTAINER_NAME}" psql \
    --username "${NOTICEPILOT_POSTGRES_USER}" \
    --dbname "${NOTICEPILOT_POSTGRES_DATABASE}" \
    --tuples-only --no-align --command 'SELECT current_database()')"
  [[ "${server_version}" =~ ^17[0-9]{4}$ ]] || \
    fail_incompatible 'database server is not PostgreSQL 17'
  [[ "${database_name}" == "${NOTICEPILOT_POSTGRES_DATABASE}" ]] || \
    fail_incompatible 'connected database name is unexpected'
}

ensure_container() {
  ensure_volume
  if container_exists; then
    inspect_container_contract
    if [[ "${NOTICEPILOT_INSPECT_STATE}" != 'running' ]]; then
      docker start "${NOTICEPILOT_CONTAINER_NAME}" >/dev/null
    fi
  else
    create_container
  fi
  wait_until_healthy
  verify_postgres_identity
}

database_url() {
  local password
  password="$(tr -d '\r\n' < "${NOTICEPILOT_PASSWORD_FILE}")"
  printf 'postgresql://%s:%s@%s:%s/%s' \
    "${NOTICEPILOT_POSTGRES_USER}" \
    "${password}" \
    "${NOTICEPILOT_POSTGRES_HOST}" \
    "${NOTICEPILOT_POSTGRES_HOST_PORT}" \
    "${NOTICEPILOT_POSTGRES_DATABASE}"
}

python_database_summary() {
  local migration_mode="$1"
  local expected_migration_count="$2"
  local package_root="${3:-${NOTICEPILOT_PACKAGE_ROOT}}"
  local url
  url="$(database_url)"
  NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL="${url}" \
  NOTICEPILOT_FOUNDATION_ROOT="${package_root}" \
  PYTHONDONTWRITEBYTECODE=1 \
  PYTHONPATH="${package_root}" \
    "${NOTICEPILOT_VENV}/bin/python" -B -c "
import json
import os
from pathlib import Path
import psycopg
from noticepilot_postgres_persistence import discover_postgres_migrations, execute_migration
root = Path(os.environ['NOTICEPILOT_FOUNDATION_ROOT'])
connection = psycopg.connect(os.environ['NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL'])
if '${migration_mode}' == 'apply':
    migrations = discover_postgres_migrations(root)
    assert len(migrations) >= ${expected_migration_count}
    for migration in migrations[:${expected_migration_count}]:
        execute_migration(connection, migration)
database = connection.execute('SELECT current_database()').fetchone()[0]
version = int(connection.execute('SHOW server_version_num').fetchone()[0])
migration_count = int(connection.execute('SELECT count(*) FROM noticepilot.schema_migration').fetchone()[0])
assert database == 'noticepilot_local'
assert 170000 <= version < 180000
assert migration_count == ${expected_migration_count}
print(json.dumps({'database': database, 'migrationCount': migration_count, 'serverVersionNum': version}, sort_keys=True, separators=(',', ':')))
connection.close()
"
}

validate_database_summary() {
  local summary="$1"
  local expected_migration_count="$2"
  [[ "${expected_migration_count}" == '14' ]] || \
    fail 'runtime migration count marker is invalid'
  local pattern="^\\{\"database\":\"noticepilot_local\",\"migrationCount\":${expected_migration_count},\"serverVersionNum\":17[0-9][0-9][0-9][0-9]\\}$"
  [[ "${summary}" =~ ${pattern} ]] || \
    fail_incompatible 'database migration or version summary is unexpected'
}

runtime_migration_count() {
  local marker="${NOTICEPILOT_REPOSITORY_ROOT}/.noticepilot-runtime-migration"
  if [[ ! -e "${marker}" && ! -L "${marker}" ]]; then
    marker="${NOTICEPILOT_APP_ROOT}/.noticepilot-runtime-migration"
    if [[ ! -e "${marker}" && ! -L "${marker}" ]]; then
      printf '14'
      return
    fi
  fi
  [[ -f "${marker}" && ! -L "${marker}" ]] || \
    fail_incompatible 'runtime migration marker is invalid'
  local migration_count
  migration_count="$(tr -d '\r\n' < "${marker}")"
  [[ "$(file_uid "${marker}")" == "$(id -u)" \
    && "$(file_mode "${marker}")" == '600' \
    && "${migration_count}" == '14' ]] || \
    fail_incompatible 'runtime migration marker is invalid'
  printf '%s' "${migration_count}"
}

apply_migrations() {
  local summary expected_migration_count
  expected_migration_count="$(runtime_migration_count)"
  summary="$(python_database_summary apply "${expected_migration_count}")" || fail 'personal PostgreSQL migration failed'
  validate_database_summary "${summary}" "${expected_migration_count}"
}

inspect_database() {
  local summary expected_migration_count
  expected_migration_count="$(runtime_migration_count)"
  summary="$(python_database_summary inspect "${expected_migration_count}")" || fail 'personal PostgreSQL inspection failed'
  validate_database_summary "${summary}" "${expected_migration_count}"
}

database_url_for_database() {
  local database="$1"
  [[ "${database}" =~ ^[a-z0-9_]+$ ]] || fail 'database identifier is invalid'
  local password
  password="$(tr -d '\r\n' < "${NOTICEPILOT_PASSWORD_FILE}")"
  printf 'postgresql://%s:%s@%s:%s/%s' \
    "${NOTICEPILOT_POSTGRES_USER}" \
    "${password}" \
    "${NOTICEPILOT_POSTGRES_HOST}" \
    "${NOTICEPILOT_POSTGRES_HOST_PORT}" \
    "${database}"
}

validate_backup_summary() {
  local summary="$1"
  local expected_migration_count="$2"
  [[ "${expected_migration_count}" == '11' \
    || "${expected_migration_count}" == '12' \
    || "${expected_migration_count}" == '13' \
    || "${expected_migration_count}" == '14' ]] || \
    fail 'backup migration count expectation is invalid'
  local pattern="^\\{\"migrationCount\":${expected_migration_count},\"rowCount\":[0-9]+,\"stateSha256\":\"[0-9a-f]{64}\",\"tableCount\":[1-9][0-9]*\\}$"
  [[ "${summary}" =~ ${pattern} ]] || fail 'backup database summary is invalid'
}

python_backup_summary() {
  local database="$1"
  local url
  url="$(database_url_for_database "${database}")"
  NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL="${url}" \
  NOTICEPILOT_BACKUP_SUMMARY_MODE='true' \
  PYTHONDONTWRITEBYTECODE=1 \
    "${NOTICEPILOT_VENV}/bin/python" -B -c '
import hashlib
import json
import os

import psycopg
from psycopg import sql

connection = psycopg.connect(os.environ["NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL"])
connection.execute("SET TIME ZONE UTC")
tables = [
    row[0]
    for row in connection.execute(
        "SELECT tablename FROM pg_catalog.pg_tables "
        "WHERE schemaname = %s ORDER BY tablename",
        ("noticepilot",),
    ).fetchall()
]
state = hashlib.sha256()
row_count = 0
for table in tables:
    query = sql.SQL(
        "SELECT to_jsonb(candidate)::text "
        "FROM {}.{} AS candidate ORDER BY to_jsonb(candidate)::text"
    ).format(sql.Identifier("noticepilot"), sql.Identifier(table))
    rows = [row[0] for row in connection.execute(query).fetchall()]
    row_count += len(rows)
    state.update(
        json.dumps([table, rows], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
migration_count = int(
    connection.execute("SELECT count(*) FROM noticepilot.schema_migration").fetchone()[0]
)
connection.close()
print(
    json.dumps(
        {
            "migrationCount": migration_count,
            "rowCount": row_count,
            "stateSha256": state.hexdigest(),
            "tableCount": len(tables),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
)
'
}

ensure_backup_root() {
  if [[ ! -e "${NOTICEPILOT_BACKUP_ROOT}" && ! -L "${NOTICEPILOT_BACKUP_ROOT}" ]]; then
    mkdir "${NOTICEPILOT_BACKUP_ROOT}"
    chmod 700 "${NOTICEPILOT_BACKUP_ROOT}"
  fi
  validate_private_runtime_directory "${NOTICEPILOT_BACKUP_ROOT}"
  local resolved
  resolved="$({ cd "${NOTICEPILOT_BACKUP_ROOT}" && pwd -P; })"
  [[ "${resolved}" == "${NOTICEPILOT_BACKUP_ROOT}" ]] || \
    fail_incompatible 'backup root resolves through an alias or symlink'
}

create_database_backup() {
  local expected_migration_count
  expected_migration_count="$(runtime_migration_count)"
  require_command shasum
  ensure_existing_runtime
  ensure_backup_root
  acquire_refresh_lock
  trap 'rm -f -- "${temporary_archive:-}" "${temporary_manifest:-}"; release_refresh_lock' EXIT

  local created_at stamp archive manifest temporary_archive temporary_manifest
  local before_summary summary archive_sha
  created_at="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  stamp="${created_at//[-:]/}"
  archive="${NOTICEPILOT_BACKUP_ROOT}/published-notice-${stamp}.dump"
  manifest="${NOTICEPILOT_BACKUP_ROOT}/published-notice-${stamp}.json"
  [[ ! -e "${archive}" && ! -L "${archive}" \
    && ! -e "${manifest}" && ! -L "${manifest}" ]] || \
    fail 'a backup already exists for this UTC second; retry after the clock advances'
  temporary_archive="${archive}.tmp.$$"
  temporary_manifest="${manifest}.tmp.$$"
  umask 077
  before_summary="$(python_backup_summary "${NOTICEPILOT_POSTGRES_DATABASE}")" || \
    fail 'pre-backup database summary failed'
  validate_backup_summary "${before_summary}" "${expected_migration_count}"
  docker exec "${NOTICEPILOT_CONTAINER_NAME}" pg_dump \
    --username "${NOTICEPILOT_POSTGRES_USER}" \
    --dbname "${NOTICEPILOT_POSTGRES_DATABASE}" \
    --format custom \
    --no-owner \
    --no-privileges \
    --schema noticepilot > "${temporary_archive}"
  chmod 600 "${temporary_archive}"
  [[ "$(file_size "${temporary_archive}")" -gt '0' ]] || fail 'PostgreSQL backup archive is empty'
  docker exec -i "${NOTICEPILOT_CONTAINER_NAME}" pg_restore --list \
    < "${temporary_archive}" >/dev/null

  summary="$(python_backup_summary "${NOTICEPILOT_POSTGRES_DATABASE}")" || \
    fail 'backup database summary failed'
  validate_backup_summary "${summary}" "${expected_migration_count}"
  [[ "${summary}" == "${before_summary}" ]] || \
    fail 'database changed during backup; no archive was published'
  archive_sha="$(shasum -a 256 "${temporary_archive}" | awk '{print $1}')"
  [[ "${archive_sha}" =~ ^[0-9a-f]{64}$ ]] || fail 'backup archive digest is invalid'
  printf '{"archiveSha256":"%s","createdAt":"%s","format":"%s","schemaSummary":%s}\n' \
    "${archive_sha}" "${created_at}" "${NOTICEPILOT_BACKUP_FORMAT}" "${summary}" \
    > "${temporary_manifest}"
  chmod 600 "${temporary_manifest}"
  validate_private_runtime_file "${temporary_archive}"
  validate_private_runtime_file "${temporary_manifest}"
  mv "${temporary_archive}" "${archive}"
  mv "${temporary_manifest}" "${manifest}"
  validate_private_runtime_file "${archive}"
  validate_private_runtime_file "${manifest}"
  release_refresh_lock
  trap - EXIT
  printf 'backup=%s manifest=%s format=%s\n' \
    "${archive}" "${manifest}" "${NOTICEPILOT_BACKUP_FORMAT}"
}

validate_backup_archive_path() {
  local archive="$1"
  [[ "${archive}" == /* ]] || fail 'backup path must be absolute'
  ensure_backup_root
  [[ "${archive%/*}" == "${NOTICEPILOT_BACKUP_ROOT}" ]] || \
    fail 'backup must be a direct child of the private backup directory'
  [[ "${archive##*/}" =~ ^published-notice-[0-9]{8}T[0-9]{6}Z\.dump$ ]] || \
    fail 'backup filename is invalid'
  validate_private_runtime_file "${archive}"
}

validated_backup_manifest_summary() {
  local archive="$1"
  local expected_migration_count="${2:-any}"
  [[ "${expected_migration_count}" == 'any' \
    || "${expected_migration_count}" == '11' \
    || "${expected_migration_count}" == '12' \
    || "${expected_migration_count}" == '13' \
    || "${expected_migration_count}" == '14' ]] || \
    fail 'backup migration count expectation is invalid'
  local manifest="${archive%.dump}.json"
  validate_private_runtime_file "${manifest}"
  [[ "$(file_size "${manifest}")" -le '4096' ]] || fail 'backup manifest is too large'
  local summary
  summary="$({
    NOTICEPILOT_BACKUP_MANIFEST_MODE='validate' \
    NOTICEPILOT_BACKUP_MANIFEST_PATH="${manifest}" \
    NOTICEPILOT_BACKUP_ARCHIVE_PATH="${archive}" \
    NOTICEPILOT_BACKUP_EXPECTED_FORMAT="${NOTICEPILOT_BACKUP_FORMAT}" \
    NOTICEPILOT_BACKUP_EXPECTED_MIGRATION_COUNT="${expected_migration_count}" \
    PYTHONDONTWRITEBYTECODE=1 \
      "${NOTICEPILOT_VENV}/bin/python" -B -c '
import hashlib
import hmac
import json
import os
import re

try:
    manifest_path = os.environ["NOTICEPILOT_BACKUP_MANIFEST_PATH"]
    archive_path = os.environ["NOTICEPILOT_BACKUP_ARCHIVE_PATH"]
    with open(manifest_path, "r", encoding="utf-8") as handle:
        manifest = json.load(handle)
    if set(manifest) != {"archiveSha256", "createdAt", "format", "schemaSummary"}:
        raise ValueError("manifest shape")
    if manifest["format"] != os.environ["NOTICEPILOT_BACKUP_EXPECTED_FORMAT"]:
        raise ValueError("manifest format")
    if not isinstance(manifest["createdAt"], str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
        manifest["createdAt"],
    ):
        raise ValueError("manifest timestamp")
    expected_sha = manifest["archiveSha256"]
    if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise ValueError("manifest digest")
    digest = hashlib.sha256()
    with open(archive_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    if not hmac.compare_digest(digest.hexdigest(), expected_sha):
        raise ValueError("archive digest")
    summary = manifest["schemaSummary"]
    if set(summary) != {"migrationCount", "rowCount", "stateSha256", "tableCount"}:
        raise ValueError("summary shape")
    expected_migration_count = os.environ[
        "NOTICEPILOT_BACKUP_EXPECTED_MIGRATION_COUNT"
    ]
    if expected_migration_count == "any":
        if summary["migrationCount"] not in {11, 12, 13, 14}:
            raise ValueError("migration count")
    elif summary["migrationCount"] != int(expected_migration_count):
        raise ValueError("migration count")
    if not isinstance(summary["rowCount"], int) or summary["rowCount"] < 0:
        raise ValueError("row count")
    if not isinstance(summary["tableCount"], int) or summary["tableCount"] < 1:
        raise ValueError("table count")
    if not isinstance(summary["stateSha256"], str) or not re.fullmatch(
        r"[0-9a-f]{64}", summary["stateSha256"]
    ):
        raise ValueError("state digest")
    print(json.dumps(summary, sort_keys=True, separators=(",", ":")))
except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
    raise SystemExit(1)
' 2>/dev/null
  })" || fail 'backup manifest or archive is invalid'
  if [[ "${expected_migration_count}" == 'any' ]]; then
    case "${summary}" in
      '{"migrationCount":11,'*) validate_backup_summary "${summary}" 11 ;;
      '{"migrationCount":12,'*) validate_backup_summary "${summary}" 12 ;;
      '{"migrationCount":13,'*) validate_backup_summary "${summary}" 13 ;;
      '{"migrationCount":14,'*) validate_backup_summary "${summary}" 14 ;;
      *) fail 'backup database summary is invalid' ;;
    esac
  else
    validate_backup_summary "${summary}" "${expected_migration_count}"
  fi
  printf '%s' "${summary}"
}

cleanup_restore_database() {
  if [[ -z "${NOTICEPILOT_RESTORE_DATABASE}" ]]; then
    return
  fi
  docker exec "${NOTICEPILOT_CONTAINER_NAME}" dropdb \
    --username "${NOTICEPILOT_POSTGRES_USER}" \
    --if-exists \
    --force \
    "${NOTICEPILOT_RESTORE_DATABASE}" >/dev/null 2>&1 || true
  NOTICEPILOT_RESTORE_DATABASE=''
}

run_restore_rehearsal() {
  local archive="$1"
  ensure_existing_runtime
  validate_backup_archive_path "${archive}"
  local expected_migration_count expected_summary restored_summary existing
  expected_migration_count="$(runtime_migration_count)"
  expected_summary="$(
    validated_backup_manifest_summary "${archive}" "${expected_migration_count}"
  )"
  docker exec -i "${NOTICEPILOT_CONTAINER_NAME}" pg_restore --list \
    < "${archive}" >/dev/null || fail 'backup archive catalog is invalid'

  acquire_refresh_lock
  NOTICEPILOT_RESTORE_DATABASE="noticepilot_restore_check_$$"
  trap 'cleanup_restore_database; release_refresh_lock' EXIT
  existing="$(docker exec "${NOTICEPILOT_CONTAINER_NAME}" psql \
    --username "${NOTICEPILOT_POSTGRES_USER}" \
    --dbname postgres \
    --tuples-only --no-align \
    --command "SELECT 1 FROM pg_database WHERE datname = '${NOTICEPILOT_RESTORE_DATABASE}'")"
  [[ -z "${existing}" ]] || fail 'isolated restore database already exists'
  docker exec "${NOTICEPILOT_CONTAINER_NAME}" createdb \
    --username "${NOTICEPILOT_POSTGRES_USER}" \
    --owner "${NOTICEPILOT_POSTGRES_USER}" \
    --template template0 \
    "${NOTICEPILOT_RESTORE_DATABASE}" >/dev/null
  docker exec -i "${NOTICEPILOT_CONTAINER_NAME}" pg_restore \
    --username "${NOTICEPILOT_POSTGRES_USER}" \
    --dbname "${NOTICEPILOT_RESTORE_DATABASE}" \
    --exit-on-error \
    --single-transaction \
    --no-owner \
    --no-privileges \
    < "${archive}" >/dev/null
  restored_summary="$(python_backup_summary "${NOTICEPILOT_RESTORE_DATABASE}")" || \
    fail 'restored database summary failed'
  validate_backup_summary "${restored_summary}" "${expected_migration_count}"
  [[ "${restored_summary}" == "${expected_summary}" ]] || \
    fail 'restored database does not match the backup manifest'
  docker exec "${NOTICEPILOT_CONTAINER_NAME}" dropdb \
    --username "${NOTICEPILOT_POSTGRES_USER}" \
    --if-exists \
    --force \
    "${NOTICEPILOT_RESTORE_DATABASE}" >/dev/null || fail 'isolated restore database cleanup failed'
  NOTICEPILOT_RESTORE_DATABASE=''
  release_refresh_lock
  trap - EXIT
  printf 'restore_rehearsal=passed source_database_unchanged=true archive=%s\n' "${archive}"
}

prune_database_backups() {
  validate_existing_runtime
  ensure_backup_root
  local path archive manifest
  local archives=()
  for path in "${NOTICEPILOT_BACKUP_ROOT}"/*; do
    [[ -e "${path}" || -L "${path}" ]] || continue
    case "${path##*/}" in
      published-notice-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z.dump|\
      published-notice-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z.json)
        ;;
      *) fail_incompatible 'backup directory contains an unexpected entry' ;;
    esac
  done
  for archive in "${NOTICEPILOT_BACKUP_ROOT}"/published-notice-*.dump; do
    [[ -e "${archive}" || -L "${archive}" ]] || continue
    validate_backup_archive_path "${archive}"
    manifest="${archive%.dump}.json"
    [[ -e "${manifest}" || -L "${manifest}" ]] || \
      fail_incompatible 'backup archive has no matching manifest'
    validated_backup_manifest_summary "${archive}" >/dev/null
    archives[${#archives[@]}]="${archive}"
  done
  for manifest in "${NOTICEPILOT_BACKUP_ROOT}"/published-notice-*.json; do
    [[ -e "${manifest}" || -L "${manifest}" ]] || continue
    archive="${manifest%.json}.dump"
    [[ -e "${archive}" && ! -L "${archive}" ]] || \
      fail_incompatible 'backup manifest has no matching archive'
  done

  local pair_count="${#archives[@]}"
  local delete_count=0 index
  if ((pair_count > 2)); then
    delete_count=$((pair_count - 2))
    for ((index = 0; index < delete_count; index += 1)); do
      archive="${archives[${index}]}"
      manifest="${archive%.dump}.json"
      rm -- "${archive}" "${manifest}"
    done
  fi
  printf 'backup_retention=applied retained_pairs=%s deleted_pairs=%s\n' \
    "$((pair_count - delete_count))" "${delete_count}"
}

validate_installed_app_script() {
  local target="${NOTICEPILOT_APP_ROOT}/scripts/published-notice-local-runtime.sh"
  [[ -d "${NOTICEPILOT_APP_ROOT}" && ! -L "${NOTICEPILOT_APP_ROOT}" ]] || \
    fail_incompatible 'installed app snapshot is missing or invalid'
  [[ "$(file_uid "${NOTICEPILOT_APP_ROOT}")" == "$(id -u)" ]] || \
    fail_incompatible 'installed app snapshot has a different owner'
  [[ -d "${NOTICEPILOT_APP_ROOT}/scripts" && ! -L "${NOTICEPILOT_APP_ROOT}/scripts" ]] || \
    fail_incompatible 'installed app scripts directory is missing or invalid'
  [[ -f "${target}" && ! -L "${target}" ]] || \
    fail_incompatible 'installed runtime script is missing or invalid'
  [[ "$(file_uid "${target}")" == "$(id -u)" ]] || \
    fail_incompatible 'installed runtime script has a different owner'
  [[ "$(file_mode "${target}")" == '755' ]] || \
    fail_incompatible 'installed runtime script must have mode 0755'
}

sync_installed_runtime() {
  require_command bash
  require_command shasum
  validate_existing_runtime
  validate_installed_app_script
  local source="${NOTICEPILOT_REPOSITORY_ROOT}/scripts/published-notice-local-runtime.sh"
  local target="${NOTICEPILOT_APP_ROOT}/scripts/published-notice-local-runtime.sh"
  [[ -f "${source}" && ! -L "${source}" ]] || fail 'runtime script source is invalid'
  bash -n "${source}"
  if [[ "${source}" != "${target}" ]]; then
    local temporary="${target}.next.$$"
    [[ ! -e "${temporary}" && ! -L "${temporary}" ]] || \
      fail_incompatible 'temporary installed runtime script already exists'
    umask 077
    cp "${source}" "${temporary}"
    chmod 755 "${temporary}"
    bash -n "${temporary}"
    [[ "$(shasum -a 256 "${source}" | awk '{print $1}')" \
      == "$(shasum -a 256 "${temporary}" | awk '{print $1}')" ]] || \
      fail 'installed runtime script checksum mismatch'
    mv "${temporary}" "${target}"
  fi
  validate_installed_app_script
  [[ "$(shasum -a 256 "${source}" | awk '{print $1}')" \
    == "$(shasum -a 256 "${target}" | awk '{print $1}')" ]] || \
    fail 'installed runtime script alignment failed'
  printf 'installed_runtime_script=aligned\n'
}

initialize_runtime() {
  require_command docker
  require_command openssl
  require_command shasum
  require_command "${NOTICEPILOT_HOST_PYTHON}"
  create_runtime_root
  create_secret_file "${NOTICEPILOT_PASSWORD_FILE}"
  create_secret_file "${NOTICEPILOT_ADMIN_KEY_FILE}"
  [[ "$(tr -d '\r\n' < "${NOTICEPILOT_PASSWORD_FILE}")" != "$(tr -d '\r\n' < "${NOTICEPILOT_ADMIN_KEY_FILE}")" ]] || \
    fail 'generated runtime secrets must be distinct'
  create_python_runtime
  ensure_container
  apply_migrations
  show_status
}

validate_existing_runtime() {
  require_command docker
  validate_runtime_root
  validate_secret_file "${NOTICEPILOT_PASSWORD_FILE}"
  validate_secret_file "${NOTICEPILOT_ADMIN_KEY_FILE}"
  validate_python_runtime
}

ensure_existing_runtime() {
  validate_existing_runtime
  ensure_container
  apply_migrations
}

show_status() {
  validate_existing_runtime
  container_exists || fail 'personal PostgreSQL container is absent; run init'
  inspect_container_contract
  [[ "${NOTICEPILOT_INSPECT_STATE}" == 'running' && "${NOTICEPILOT_INSPECT_HEALTH}" == 'healthy' ]] || \
    fail 'personal PostgreSQL container is not healthy'
  verify_postgres_identity
  inspect_database
  printf 'runtime=local_single_user_same_mac\n'
  printf 'container=%s image=%s state=running health=healthy\n' \
    "${NOTICEPILOT_CONTAINER_NAME}" "${NOTICEPILOT_POSTGRES_IMAGE}"
  printf 'volume=%s persistent=true\n' "${NOTICEPILOT_VOLUME_NAME}"
  printf 'endpoint=%s:%s server_port=%s\n' \
    "${NOTICEPILOT_POSTGRES_HOST}" "${NOTICEPILOT_POSTGRES_HOST_PORT}" "${NOTICEPILOT_SERVER_PORT}"
  printf 'database=%s server_version_num=17xxxx migrations=%s\n' \
    "${NOTICEPILOT_POSTGRES_DATABASE}" "$(runtime_migration_count)"
}

run_server() {
  require_command node
  ensure_existing_runtime
  local url admin_key
  url="$(database_url)"
  admin_key="$(tr -d '\r\n' < "${NOTICEPILOT_ADMIN_KEY_FILE}")"
  exec env \
    HOST='127.0.0.1' \
    PORT="${NOTICEPILOT_SERVER_PORT}" \
    NOTICEPILOT_CALENDAR_DIAGNOSTICS_DIR="${NOTICEPILOT_RUNTIME_ROOT}/diagnostics" \
    NOTICEPILOT_ENABLE_PUBLISHED_NOTICE_SUBSCRIPTION='true' \
    NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED='true' \
    NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED_PROVISIONING='true' \
    NOTICEPILOT_PUBLIC_ACADEMIC_BETA='true' \
    NOTICEPILOT_PUBLISHED_NOTICE_ADMIN_KEY="${admin_key}" \
    NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL="${url}" \
    NOTICEPILOT_ACADEMIC_DATABASE_URL="${url}" \
    NOTICEPILOT_PYTHON="${NOTICEPILOT_VENV}/bin/python" \
    PYTHONDONTWRITEBYTECODE='1' \
    node "${NOTICEPILOT_REPOSITORY_ROOT}/server/src/index.js"
}

acquire_refresh_lock() {
  if mkdir "${NOTICEPILOT_REFRESH_LOCK}" 2>/dev/null; then
    chmod 700 "${NOTICEPILOT_REFRESH_LOCK}"
    umask 077
    printf '%s\n' "$$" > "${NOTICEPILOT_REFRESH_LOCK}/pid"
    chmod 600 "${NOTICEPILOT_REFRESH_LOCK}/pid"
    NOTICEPILOT_REFRESH_LOCK_OWNED='true'
    return
  fi
  [[ -d "${NOTICEPILOT_REFRESH_LOCK}" && ! -L "${NOTICEPILOT_REFRESH_LOCK}" ]] || \
    fail_incompatible 'refresh lock is not a regular directory'
  local pid=''
  if [[ -f "${NOTICEPILOT_REFRESH_LOCK}/pid" && ! -L "${NOTICEPILOT_REFRESH_LOCK}/pid" ]]; then
    pid="$(tr -d '\r\n' < "${NOTICEPILOT_REFRESH_LOCK}/pid")"
  fi
  if [[ "${pid}" =~ ^[0-9]+$ ]] && kill -0 "${pid}" >/dev/null 2>&1; then
    fail 'personal refresh is already running'
  fi
  fail_incompatible 'stale refresh lock requires operator review'
}

release_refresh_lock() {
  if [[ "${NOTICEPILOT_REFRESH_LOCK_OWNED}" != 'true' ]]; then
    return
  fi
  rm -- "${NOTICEPILOT_REFRESH_LOCK}/pid"
  rmdir -- "${NOTICEPILOT_REFRESH_LOCK}"
  NOTICEPILOT_REFRESH_LOCK_OWNED='false'
}

rotate_refresh_history() {
  if [[ ! -e "${NOTICEPILOT_REFRESH_HISTORY}" && ! -L "${NOTICEPILOT_REFRESH_HISTORY}" ]]; then
    return
  fi
  validate_private_runtime_file "${NOTICEPILOT_REFRESH_HISTORY}"
  if [[ "$(file_size "${NOTICEPILOT_REFRESH_HISTORY}")" -le "${NOTICEPILOT_REFRESH_LOG_LIMIT}" ]]; then
    return
  fi
  if [[ -e "${NOTICEPILOT_REFRESH_HISTORY}.1" || -L "${NOTICEPILOT_REFRESH_HISTORY}.1" ]]; then
    validate_private_runtime_file "${NOTICEPILOT_REFRESH_HISTORY}.1"
    rm -- "${NOTICEPILOT_REFRESH_HISTORY}.1"
  fi
  mv "${NOTICEPILOT_REFRESH_HISTORY}" "${NOTICEPILOT_REFRESH_HISTORY}.1"
  chmod 600 "${NOTICEPILOT_REFRESH_HISTORY}.1"
}

write_refresh_record() {
  local record="$1"
  rotate_refresh_history
  umask 077
  printf '%s\n' "${record}" >> "${NOTICEPILOT_REFRESH_HISTORY}"
  chmod 600 "${NOTICEPILOT_REFRESH_HISTORY}"
  local temporary="${NOTICEPILOT_REFRESH_LAST}.tmp.$$"
  printf '%s\n' "${record}" > "${temporary}"
  chmod 600 "${temporary}"
  mv "${temporary}" "${NOTICEPILOT_REFRESH_LAST}"
  validate_private_runtime_file "${NOTICEPILOT_REFRESH_HISTORY}"
  validate_private_runtime_file "${NOTICEPILOT_REFRESH_LAST}"
}

run_personal_refresh() {
  validate_existing_runtime
  acquire_refresh_lock
  trap 'release_refresh_lock' EXIT
  ensure_container
  apply_migrations

  local url report status recorded_at started_at record
  started_at="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  url="$(database_url)"
  set +e
  report="$(
    NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL="${url}" \
    PYTHONDONTWRITEBYTECODE=1 \
      "${NOTICEPILOT_VENV}/bin/python" -B \
      "${NOTICEPILOT_REPOSITORY_ROOT}/server/python/knu_published_notice_calendar_personal_refresh.py" \
      refresh
  )"
  status=$?
  set -e
  recorded_at="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  if [[ -n "${report}" ]]; then
    record="{\"startedAt\":\"${started_at}\",\"recordedAt\":\"${recorded_at}\",\"exitCode\":${status},\"report\":${report}}"
    printf '%s\n' "${report}"
  else
    record="{\"startedAt\":\"${started_at}\",\"recordedAt\":\"${recorded_at}\",\"exitCode\":${status},\"report\":null,\"error\":\"runner_failed\"}"
  fi
  write_refresh_record "${record}"
  return "${status}"
}

validate_launch_agents_root() {
  [[ "${NOTICEPILOT_LAUNCH_AGENTS_ROOT}" == /* ]] || \
    fail 'LaunchAgents root must be absolute'
  [[ ! -L "${NOTICEPILOT_LAUNCH_AGENTS_ROOT}" ]] || \
    fail_incompatible 'LaunchAgents root is a symlink'
  if [[ ! -e "${NOTICEPILOT_LAUNCH_AGENTS_ROOT}" ]]; then
    mkdir -p "${NOTICEPILOT_LAUNCH_AGENTS_ROOT}"
    chmod 700 "${NOTICEPILOT_LAUNCH_AGENTS_ROOT}"
  fi
  [[ -d "${NOTICEPILOT_LAUNCH_AGENTS_ROOT}" ]] || \
    fail_incompatible 'LaunchAgents root is not a directory'
  [[ "$(file_uid "${NOTICEPILOT_LAUNCH_AGENTS_ROOT}")" == "$(id -u)" ]] || \
    fail_incompatible 'LaunchAgents root has a different owner'
}

validate_existing_plist_target() {
  local path="$1"
  if [[ ! -e "${path}" && ! -L "${path}" ]]; then
    return
  fi
  [[ -f "${path}" && ! -L "${path}" ]] || \
    fail_incompatible "launchd target is not a regular file: ${path##*/}"
  [[ "$(file_uid "${path}")" == "$(id -u)" ]] || \
    fail_incompatible "launchd target has a different owner: ${path##*/}"
}

render_launchd_template() {
  local template="$1"
  local target="$2"
  [[ -f "${template}" && ! -L "${template}" ]] || \
    fail 'launchd template is missing'
  validate_existing_plist_target "${target}"
  local content
  local command_path
  command_path="$(launchd_command_path)"
  content="$(<"${template}")"
  content="${content//__REPOSITORY_ROOT__/${NOTICEPILOT_APP_ROOT}}"
  content="${content//__RUNTIME_ROOT__/${NOTICEPILOT_RUNTIME_ROOT}}"
  content="${content//__COMMAND_PATH__/${command_path}}"
  [[ "${content}" != *'__REPOSITORY_ROOT__'* \
    && "${content}" != *'__RUNTIME_ROOT__'* \
    && "${content}" != *'__COMMAND_PATH__'* ]] || \
    fail 'launchd template rendering is incomplete'
  local temporary="${target}.tmp.$$"
  umask 077
  printf '%s\n' "${content}" > "${temporary}"
  chmod 600 "${temporary}"
  plutil -lint "${temporary}" >/dev/null
  mv "${temporary}" "${target}"
  chmod 600 "${target}"
  validate_private_runtime_file "${target}"
}

launchd_command_path() {
  local node_command docker_command caddy_command
  node_command="$(command -v node)" || fail 'Node command is unavailable'
  docker_command="$(command -v docker)" || fail 'Docker command is unavailable'
  caddy_command="$(command -v caddy)" || fail 'Caddy command is unavailable'
  printf '%s:%s:%s:/usr/bin:/bin:/usr/sbin:/sbin' \
    "${node_command%/*}" "${docker_command%/*}" "${caddy_command%/*}"
}

build_launchd_app_snapshot_at() {
  local temporary="$1"
  require_command npm
  [[ ! -e "${temporary}" && ! -L "${temporary}" ]] || \
    fail_incompatible 'temporary launchd app snapshot already exists'

  mkdir -p \
    "${temporary}/scripts" \
    "${temporary}/scripts/deployment" \
    "${temporary}/config" \
    "${temporary}/deploy/caddy" \
    "${temporary}/packages/noticepilot-knu-crawler"
  cp "${NOTICEPILOT_REPOSITORY_ROOT}/package.json" "${temporary}/package.json"
  cp "${NOTICEPILOT_REPOSITORY_ROOT}/package-lock.json" "${temporary}/package-lock.json"
  cp -R "${NOTICEPILOT_REPOSITORY_ROOT}/server" "${temporary}/server"
  cp -R "${NOTICEPILOT_REPOSITORY_ROOT}/shared" "${temporary}/shared"
  cp "${NOTICEPILOT_REPOSITORY_ROOT}/scripts/published-notice-local-runtime.sh" \
    "${temporary}/scripts/published-notice-local-runtime.sh"
  chmod 755 "${temporary}/scripts/published-notice-local-runtime.sh"
  cp "${NOTICEPILOT_REPOSITORY_ROOT}/scripts/deployment/run-published-notice-lan-caddy.mjs" \
    "${temporary}/scripts/deployment/run-published-notice-lan-caddy.mjs"
  chmod 755 "${temporary}/scripts/deployment/run-published-notice-lan-caddy.mjs"
  cp "${NOTICEPILOT_REPOSITORY_ROOT}/deploy/caddy/Caddyfile.published-lan" \
    "${temporary}/deploy/caddy/Caddyfile.published-lan"
  cp -R "${NOTICEPILOT_REPOSITORY_ROOT}/config/launchd" "${temporary}/config/launchd"

  local snapshot_migration
  snapshot_migration="$(runtime_migration_count)"
  [[ "${snapshot_migration}" == '14' ]] || \
    fail 'snapshot runtime migration is invalid'
  umask 077
  printf '%s\n' "${snapshot_migration}" > "${temporary}/.noticepilot-runtime-migration"
  chmod 600 "${temporary}/.noticepilot-runtime-migration"

  local package_source="${NOTICEPILOT_REPOSITORY_ROOT}/packages/noticepilot-knu-crawler"
  local package_target="${temporary}/packages/noticepilot-knu-crawler"
  cp "${package_source}/requirements.txt" "${package_target}/requirements.txt"
  cp "${package_source}/"*.py "${package_target}/"
  mkdir "${package_target}/configs"
  cp "${package_source}/configs/knu_board_registry.v0.2.json" \
    "${package_target}/configs/knu_board_registry.v0.2.json"
  cp "${package_source}/configs/published_notice_personal_calendar.v0.2.json" \
    "${package_target}/configs/published_notice_personal_calendar.v0.2.json"
  cp "${package_source}/configs/academic_live_source_registry.v0.1.json" \
    "${package_target}/configs/academic_live_source_registry.v0.1.json"
  cp "${package_source}/configs/academic_term_bundle_policy.v0.1.json" \
    "${package_target}/configs/academic_term_bundle_policy.v0.1.json"
  local parent_schedule="${NOTICEPILOT_ACADEMIC_PARENT_SCHEDULE_PATH:-${package_source}/configs/academic_parent_schedules/knu_2026_academic_calendar.v0.1.json}"
  [[ -f "${parent_schedule}" && ! -L "${parent_schedule}" ]] || \
    fail 'set NOTICEPILOT_ACADEMIC_PARENT_SCHEDULE_PATH to an authorized academic schedule file'
  mkdir "${package_target}/configs/academic_parent_schedules"
  cp "${parent_schedule}" \
    "${package_target}/configs/academic_parent_schedules/knu_2026_academic_calendar.v0.1.json"
  cp -R "${package_source}/migrations" "${package_target}/migrations"
  mkdir "${package_target}/persistence"
  : > "${package_target}/persistence/__init__.py"
  cp "${package_source}/persistence/academic_companion_store.py" \
    "${package_target}/persistence/academic_companion_store.py"
  cp "${package_source}/persistence/persisted_academic_eligibility.py" \
    "${package_target}/persistence/persisted_academic_eligibility.py"
  cp "${package_source}/persistence/postgres_academic_companion_store.py" \
    "${package_target}/persistence/postgres_academic_companion_store.py"
  cp "${package_source}/persistence/postgres_published_notice_calendar_store.py" \
    "${package_target}/persistence/postgres_published_notice_calendar_store.py"
  mkdir "${package_target}/runtime"
  cp "${package_source}/runtime/academic_feed_eligibility.py" \
    "${package_target}/runtime/academic_feed_eligibility.py"
  cp "${package_source}/runtime/academic_revision_authority_adapter.py" \
    "${package_target}/runtime/academic_revision_authority_adapter.py"
  cp "${package_source}/runtime/domain_feed_eligibility_dispatch.py" \
    "${package_target}/runtime/domain_feed_eligibility_dispatch.py"

  (
    cd "${temporary}"
    npm ci --omit=dev --ignore-scripts --no-audit --no-fund
    node --input-type=module -e "await import('./server/src/index.js')"
  ) >/dev/null
  PYTHONDONTWRITEBYTECODE=1 \
  PYTHONPATH="${temporary}/packages/noticepilot-knu-crawler:${temporary}/server/python" \
  NOTICEPILOT_APP_VALIDATION_ROOT="${temporary}" \
    "${NOTICEPILOT_VENV}/bin/python" -B -c \
    'from pathlib import Path; import os; import knu_published_notice_calendar_personal_refresh, published_notice_academic_isolation_fingerprint, published_notice_subscription_bridge; import noticepilot_postgres_direct_feed, noticepilot_qrs_direct_feed; from noticepilot_public_academic_beta_seed import build_public_academic_beta_seed_inputs; from persistence.postgres_academic_companion_store import PostgresAcademicCompanionStore; from knu_repeatable_ingestion import base; from knu_public_bbs_adapters import make_board_adapter; root=Path(os.environ["NOTICEPILOT_APP_VALIDATION_ROOT"])/"packages/noticepilot-knu-crawler"; foundation=base._load_foundation(root); [make_board_adapter(board_id, foundation) for board_id in ("504","715","717","719","720","721","biz-community-notice")]; assert len(build_public_academic_beta_seed_inputs(observed_at="2026-01-01T00:00:00+00:00")) == 10' \
    >/dev/null
}

build_launchd_app_snapshot() {
  local temporary="${NOTICEPILOT_APP_ROOT}.next.$$"
  if [[ -e "${NOTICEPILOT_APP_PREVIOUS}" || -L "${NOTICEPILOT_APP_PREVIOUS}" ]]; then
    fail_incompatible 'previous launchd app snapshot requires operator review'
  fi
  build_launchd_app_snapshot_at "${temporary}"

  if [[ -e "${NOTICEPILOT_APP_ROOT}" || -L "${NOTICEPILOT_APP_ROOT}" ]]; then
    [[ -d "${NOTICEPILOT_APP_ROOT}" && ! -L "${NOTICEPILOT_APP_ROOT}" ]] || \
      fail_incompatible 'launchd app snapshot is not a regular directory'
    mv "${NOTICEPILOT_APP_ROOT}" "${NOTICEPILOT_APP_PREVIOUS}"
  fi
  mv "${temporary}" "${NOTICEPILOT_APP_ROOT}"
}

validate_launchd_snapshot_migration() {
  local expected="$(runtime_migration_count)"
  local marker="${NOTICEPILOT_APP_ROOT}/.noticepilot-runtime-migration"
  [[ -f "${marker}" && ! -L "${marker}" \
    && "$(file_uid "${marker}")" == "$(id -u)" \
    && "$(file_mode "${marker}")" == '600' \
    && "$(tr -d '\r\n' < "${marker}")" == "${expected}" ]] || \
    fail_incompatible 'candidate launchd app snapshot migration marker is invalid'
}

launchd_loaded() {
  local label="$1"
  launchctl print "gui/$(id -u)/${label}" >/dev/null 2>&1
}

wait_for_launchd_unloaded() {
  local label="$1"
  local attempt
  for ((attempt = 1; attempt <= NOTICEPILOT_LAUNCHD_UNLOAD_ATTEMPTS; attempt += 1)); do
    if ! launchd_loaded "${label}"; then
      return
    fi
    if ((attempt < NOTICEPILOT_LAUNCHD_UNLOAD_ATTEMPTS)); then
      sleep "${NOTICEPILOT_LAUNCHD_UNLOAD_POLL_SECONDS}"
    fi
  done
  fail "launchd job removal did not complete before timeout: ${label}"
}

replace_launchd_job() {
  local label="$1"
  local plist="$2"
  if launchd_loaded "${label}"; then
    launchctl bootout "gui/$(id -u)/${label}" >/dev/null
    wait_for_launchd_unloaded "${label}"
  fi
  launchctl bootstrap "gui/$(id -u)" "${plist}"
  launchctl enable "gui/$(id -u)/${label}"
}

install_launchd() {
  require_command launchctl
  require_command plutil
  ensure_existing_runtime
  build_launchd_app_snapshot
  validate_launchd_snapshot_migration
  validate_launch_agents_root
  render_launchd_template "${NOTICEPILOT_SERVER_TEMPLATE}" "${NOTICEPILOT_SERVER_PLIST}"
  render_launchd_template "${NOTICEPILOT_REFRESH_TEMPLATE}" "${NOTICEPILOT_REFRESH_PLIST}"
  render_launchd_template "${NOTICEPILOT_LAN_TEMPLATE}" "${NOTICEPILOT_LAN_PLIST}"
  replace_launchd_job "${NOTICEPILOT_SERVER_LABEL}" "${NOTICEPILOT_SERVER_PLIST}"
  replace_launchd_job "${NOTICEPILOT_REFRESH_LABEL}" "${NOTICEPILOT_REFRESH_PLIST}"
  replace_launchd_job "${NOTICEPILOT_LAN_LABEL}" "${NOTICEPILOT_LAN_PLIST}"
  launchctl kickstart -k "gui/$(id -u)/${NOTICEPILOT_SERVER_LABEL}"
  launchctl kickstart -k "gui/$(id -u)/${NOTICEPILOT_LAN_LABEL}"
  printf 'launchd server=loaded refresh=loaded lan=loaded interval_seconds=3600\n'
}

show_launchd_status() {
  require_command launchctl
  validate_existing_runtime
  validate_launch_agents_root
  validate_existing_plist_target "${NOTICEPILOT_SERVER_PLIST}"
  validate_existing_plist_target "${NOTICEPILOT_REFRESH_PLIST}"
  validate_existing_plist_target "${NOTICEPILOT_LAN_PLIST}"
  launchd_loaded "${NOTICEPILOT_SERVER_LABEL}" || fail 'personal server launchd job is not loaded'
  launchd_loaded "${NOTICEPILOT_REFRESH_LABEL}" || fail 'personal refresh launchd job is not loaded'
  launchd_loaded "${NOTICEPILOT_LAN_LABEL}" || fail 'personal LAN launchd job is not loaded'
  printf 'launchd server=loaded refresh=loaded lan=loaded interval_seconds=3600\n'
}

stop_database() {
  validate_existing_runtime
  if ! container_exists; then
    printf 'personal PostgreSQL container is already absent; persistent volume was not changed\n'
    return
  fi
  inspect_container_contract
  if [[ "${NOTICEPILOT_INSPECT_STATE}" == 'running' ]]; then
    docker stop "${NOTICEPILOT_CONTAINER_NAME}" >/dev/null
  fi
  printf 'personal PostgreSQL container stopped; persistent volume was not removed\n'
}

main() {
  if [[ "$#" == '0' ]]; then
    usage >&2
    exit 64
  fi
  case "$1" in
    init|ensure|status|run-server|refresh|backup|install-launchd|sync-installed-runtime|launchd-status|stop-db)
      [[ "$#" == '1' ]] || { usage >&2; exit 64; }
      case "$1" in
        init) initialize_runtime ;;
        ensure) ensure_existing_runtime ;;
        status) show_status ;;
        run-server) run_server ;;
        refresh) run_personal_refresh ;;
        backup) create_database_backup ;;
        install-launchd) install_launchd ;;
        sync-installed-runtime) sync_installed_runtime ;;
        launchd-status) show_launchd_status ;;
        stop-db) stop_database ;;
      esac
      ;;
    restore-rehearsal)
      [[ "$#" == '3' && "$2" == '--backup' ]] || { usage >&2; exit 64; }
      run_restore_rehearsal "$3"
      ;;
    prune-backups)
      [[ "$#" == '4' && "$2" == '--keep-latest' && "$3" == '2' \
        && "$4" == '--confirm-delete' ]] || { usage >&2; exit 64; }
      prune_database_backups
      ;;
    *) usage >&2; exit 64 ;;
  esac
}

main "$@"
