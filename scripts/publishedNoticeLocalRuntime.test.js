import assert from 'node:assert/strict'
import { execFileSync, spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import {
  chmodSync,
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  realpathSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'

const ROOT = new URL('../', import.meta.url).pathname
const SCRIPT = join(ROOT, 'scripts', 'published-notice-local-runtime.sh')

const FAKE_DOCKER = String.raw`#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
log = Path(os.environ['NOTICEPILOT_FAKE_DOCKER_LOG'])
with log.open('a', encoding='utf-8') as handle:
    handle.write(json.dumps(args) + '\n')
state_path = Path(os.environ['NOTICEPILOT_FAKE_DOCKER_STATE'])
state = json.loads(state_path.read_text()) if state_path.exists() else {'volume': False, 'container': False}
scenario = os.environ.get('NOTICEPILOT_FAKE_DOCKER_SCENARIO', 'valid')

if args[:2] == ['volume', 'inspect']:
    if not state['volume']:
        raise SystemExit(1)
    if '--format' in args:
        print('local-personal')
    else:
        print('[]')
elif args[:2] == ['volume', 'create']:
    state['volume'] = True
    state_path.write_text(json.dumps(state))
    print(args[-1])
elif args and args[0] == 'inspect':
    if not state['container']:
        raise SystemExit(1)
    template = args[2] if len(args) > 2 and args[1] == '--format' else ''
    if 'Config.Image' in template:
        image = 'postgres:16' if scenario == 'mismatch' else 'postgres:17'
        print(f'{image}|running|healthy|unless-stopped|127.0.0.1|55433|1')
    elif 'Mounts' in template:
        runtime = os.environ['NOTICEPILOT_LOCAL_RUNTIME_ROOT']
        print('volume|noticepilot-published-local-postgres17-data|/var/lib/postgresql/data|true')
        source = f'/host_mnt{runtime}' if scenario == 'docker-desktop' else runtime
        print(f'bind|{source}/postgres-password|/run/secrets/postgres-password|false')
    elif 'Config.Env' in template:
        print('POSTGRES_DB=noticepilot_local')
        print('POSTGRES_USER=noticepilot_local')
        print('POSTGRES_PASSWORD_FILE=/run/secrets/postgres-password')
    else:
        print('[]')
elif args and args[0] == 'run':
    state['container'] = True
    state_path.write_text(json.dumps(state))
    print('fake-container-id')
elif args and args[0] in {'start', 'stop'}:
    print('noticepilot-published-local-postgres17')
elif args and args[0] == 'exec':
    command_args = args[1:]
    if command_args and command_args[0] == '-i':
        command_args = command_args[1:]
    command_args = command_args[1:]
    command = command_args[0]
    if command == 'psql':
        sql = command_args[-1]
        if 'server_version_num' in sql:
            print(os.environ.get('NOTICEPILOT_FAKE_SERVER_VERSION', '170011'))
        elif 'current_database' in sql:
            print('noticepilot_local')
        elif 'FROM pg_database' in sql:
            pass
        else:
            raise SystemExit(2)
    elif command == 'pg_dump':
        sys.stdout.write('NOTICEPILOT_FAKE_CUSTOM_DUMP_V1')
    elif command == 'pg_restore':
        if '--list' in command_args:
            print('NOTICEPILOT_FAKE_TOC')
    elif command in {'createdb', 'dropdb'}:
        pass
    else:
        raise SystemExit(2)
else:
    raise SystemExit(2)
`

const FAKE_PYTHON = String.raw`#!/usr/bin/env python3
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

args = sys.argv[1:]
if args[:2] == ['-m', 'venv']:
    target = Path(args[2])
    (target / 'bin').mkdir(parents=True)
    shutil.copy2(sys.argv[0], target / 'bin' / 'python')
    (target / 'bin' / 'python').chmod(0o755)
    raise SystemExit(0)
log = Path(os.environ['NOTICEPILOT_FAKE_PYTHON_LOG'])
with log.open('a', encoding='utf-8') as handle:
    handle.write(json.dumps({
        'argv': args,
        'database_url': os.environ.get('NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL'),
        'pythonpath': os.environ.get('PYTHONPATH'),
    }) + '\n')
if args[:3] == ['-m', 'pip', 'install']:
    raise SystemExit(0)
if args[:2] == ['-B', '-c']:
    if os.environ.get('NOTICEPILOT_BACKUP_SUMMARY_MODE') == 'true':
        digest_character = 'a'
        migration_count = int(os.environ.get('NOTICEPILOT_FAKE_BACKUP_MIGRATION_COUNT', '14'))
        if os.environ.get('NOTICEPILOT_FAKE_BACKUP_SUMMARY_CHANGES') == 'true':
            sequence_path = Path(os.environ['NOTICEPILOT_FAKE_BACKUP_SUMMARY_STATE'])
            sequence = int(sequence_path.read_text()) + 1 if sequence_path.exists() else 1
            sequence_path.write_text(str(sequence))
            digest_character = 'a' if sequence == 1 else 'b'
        print('{"migrationCount":' + str(migration_count) + ',"rowCount":71,"stateSha256":"' + (digest_character * 64) + '","tableCount":8}')
        raise SystemExit(0)
    if os.environ.get('NOTICEPILOT_BACKUP_MANIFEST_MODE') == 'validate':
        import hashlib
        if os.environ.get('NOTICEPILOT_BACKUP_EXPECTED_FORMAT') != 'noticepilot.postgresql17.custom.v0.1':
            raise SystemExit(1)
        manifest_path = Path(os.environ['NOTICEPILOT_BACKUP_MANIFEST_PATH'])
        archive_path = Path(os.environ['NOTICEPILOT_BACKUP_ARCHIVE_PATH'])
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
        if digest != manifest.get('archiveSha256'):
            raise SystemExit(1)
        print(json.dumps(manifest['schemaSummary'], sort_keys=True, separators=(',', ':')))
        raise SystemExit(0)
    version = os.environ.get('NOTICEPILOT_FAKE_SERVER_VERSION', '170011')
    expected_migration_count = (
        14 if 'migration_count == 14' in args[2]
        else 13 if 'migration_count == 13' in args[2]
        else 12
    )
    print('{"database":"noticepilot_local","migrationCount":' + str(expected_migration_count) + ',"serverVersionNum":' + version + '}')
    raise SystemExit(0)
if len(args) >= 2 and args[0] == '-B' and args[1].endswith('knu_published_notice_calendar_personal_refresh.py'):
    print('{"boardCount":7,"boards":[],"conflictCount":0,"insertedCount":0,"institutionId":"kangwon.ac.kr","invalidCount":0,"pageCount":7,"physicalRequestCount":14,"preservedCount":40,"schemaVersion":"noticepilot.publishedNoticeRefreshReport.v0.1","staleCount":0,"state":"clean","unchangedCount":6,"updatedCount":0,"validCount":6}')
    raise SystemExit(int(os.environ.get('NOTICEPILOT_FAKE_REFRESH_EXIT', '0')))
if len(args) >= 5 and args[0] == '-B' and args[1].endswith('published_notice_academic_isolation_fingerprint.py'):
    if args[2:4] != ['write-evidence', '--evidence-path']:
        raise SystemExit(2)
    evidence_path = Path(args[4])
    payload = json.loads(sys.stdin.buffer.read().decode('utf-8'))
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')
    evidence_path.write_bytes(raw)
    evidence_path.chmod(0o600)
    digest = hashlib.sha256(raw).hexdigest()
    print('{"contentSha256":"' + digest + '","schemaVersion":"noticepilot.academicIsolationEvidenceWriteResult.v0.1","state":"ready"}')
    raise SystemExit(0)
raise SystemExit(2)
`

const FAKE_OPENSSL = String.raw`#!/usr/bin/env python3
import base64
import os
from pathlib import Path

state = Path(os.environ['NOTICEPILOT_FAKE_OPENSSL_STATE'])
counter = int(state.read_text()) + 1 if state.exists() else 1
state.write_text(str(counter))
print(base64.b64encode(bytes([counter]) * 48).decode('ascii'))
`

const FAKE_NODE = String.raw`#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

Path(os.environ['NOTICEPILOT_FAKE_NODE_LOG']).write_text(json.dumps({
    'argv': sys.argv[1:],
    'host': os.environ.get('HOST'),
    'port': os.environ.get('PORT'),
    'enabled': os.environ.get('NOTICEPILOT_ENABLE_PUBLISHED_NOTICE_SUBSCRIPTION'),
    'academic_rendering_enabled': os.environ.get('NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED'),
    'academic_provisioning_enabled': os.environ.get('NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED_PROVISIONING'),
    'academic_public_beta_enabled': os.environ.get('NOTICEPILOT_PUBLIC_ACADEMIC_BETA'),
    'admin_key': os.environ.get('NOTICEPILOT_PUBLISHED_NOTICE_ADMIN_KEY'),
    'database_url': os.environ.get('NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL'),
    'academic_database_url': os.environ.get('NOTICEPILOT_ACADEMIC_DATABASE_URL'),
    'python': os.environ.get('NOTICEPILOT_PYTHON'),
}), encoding='utf-8')
`

const FAKE_CADDY = String.raw`#!/usr/bin/env python3
import sys

if sys.argv[1:] and sys.argv[1] in {'validate', 'run'}:
    raise SystemExit(0)
raise SystemExit(2)
`

const FAKE_PLUTIL = String.raw`#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
with Path(os.environ['NOTICEPILOT_FAKE_PLUTIL_LOG']).open('a', encoding='utf-8') as handle:
    handle.write(json.dumps(args) + '\n')
if len(args) == 2 and args[0] == '-lint' and Path(args[1]).is_file():
    print(args[1] + ': OK')
    raise SystemExit(0)
raise SystemExit(2)
`

const FAKE_LAUNCHCTL = String.raw`#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
log = Path(os.environ['NOTICEPILOT_FAKE_LAUNCHCTL_LOG'])
with log.open('a', encoding='utf-8') as handle:
    handle.write(json.dumps(args) + '\n')
trace_path = Path(os.environ['NOTICEPILOT_FAKE_LAUNCHCTL_TRACE'])

def trace(result):
    with trace_path.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps({'argv': args, 'result': result}) + '\n')

state_path = Path(os.environ['NOTICEPILOT_FAKE_LAUNCHCTL_STATE'])
state = json.loads(state_path.read_text()) if state_path.exists() else {}
pending = state.setdefault('_pending_unload', {})
if args[0] == 'print':
    label = args[1].split('/')[-1]
    if label in pending:
        remaining = pending[label]
        if remaining == 0:
            state[label] = False
            del pending[label]
            state_path.write_text(json.dumps(state))
        else:
            pending[label] = remaining - 1
            state_path.write_text(json.dumps(state))
    if not state.get(label):
        trace('absent')
        raise SystemExit(113)
    trace('loaded')
    print('state = running')
elif args[0] == 'bootout':
    label = args[1].split('/')[-1]
    delay = int(os.environ.get('NOTICEPILOT_FAKE_LAUNCHCTL_UNLOAD_DELAY_PRINTS', '0'))
    if delay == 0:
        state[label] = False
    else:
        pending[label] = delay
    state_path.write_text(json.dumps(state))
    trace('success')
elif args[0] == 'bootstrap':
    path = Path(args[2])
    label = path.name.removesuffix('.plist')
    if state.get(label):
        trace('old_job_loaded')
        raise SystemExit(37)
    if os.environ.get('NOTICEPILOT_FAKE_LAUNCHCTL_BOOTSTRAP_FAILURE') == 'true':
        trace('failed')
        raise SystemExit(5)
    state[label] = True
    state_path.write_text(json.dumps(state))
    trace('success')
elif args[0] in {'enable', 'kickstart'}:
    trace('success')
    pass
else:
    trace('unsupported')
    raise SystemExit(2)
`

const FAKE_SLEEP = String.raw`#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

with Path(os.environ['NOTICEPILOT_FAKE_SLEEP_LOG']).open('a', encoding='utf-8') as handle:
    handle.write(json.dumps(sys.argv[1:]) + '\n')
`

const FAKE_NPM = String.raw`#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

with Path(os.environ['NOTICEPILOT_FAKE_NPM_LOG']).open('a', encoding='utf-8') as handle:
    handle.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd()}) + '\n')
Path('node_modules').mkdir(exist_ok=True)
`

function executable(path, source) {
  writeFileSync(path, source)
  chmodSync(path, 0o755)
}

function fixture({ scenario = 'valid' } = {}) {
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'noticepilot-local-runtime-')))
  const bin = join(root, 'bin')
  const runtime = join(root, 'runtime')
  const authorityInput = join(root, 'synthetic-authority.json')
  writeFileSync(authorityInput, JSON.stringify({ fixture: 'synthetic installer input' }))
  mkdirSync(bin)
  executable(join(bin, 'docker'), FAKE_DOCKER)
  executable(join(bin, 'fake-python'), FAKE_PYTHON)
  executable(join(bin, 'openssl'), FAKE_OPENSSL)
  executable(join(bin, 'node'), FAKE_NODE)
  executable(join(bin, 'caddy'), FAKE_CADDY)
  executable(join(bin, 'plutil'), FAKE_PLUTIL)
  executable(join(bin, 'launchctl'), FAKE_LAUNCHCTL)
  executable(join(bin, 'sleep'), FAKE_SLEEP)
  executable(join(bin, 'npm'), FAKE_NPM)
  return {
    root,
    bin,
    runtime,
    dockerLog: join(root, 'docker.log'),
    pythonLog: join(root, 'python.log'),
    nodeLog: join(root, 'node.log'),
    env: {
      ...process.env,
      PATH: `${bin}:${process.env.PATH}`,
      NOTICEPILOT_LOCAL_RUNTIME_ROOT: runtime,
      NOTICEPILOT_ACADEMIC_PARENT_SCHEDULE_PATH: authorityInput,
      NOTICEPILOT_LOCAL_HOST_PYTHON: join(bin, 'fake-python'),
      NOTICEPILOT_FAKE_DOCKER_LOG: join(root, 'docker.log'),
      NOTICEPILOT_FAKE_DOCKER_STATE: join(root, 'docker-state.json'),
      NOTICEPILOT_FAKE_DOCKER_SCENARIO: scenario,
      NOTICEPILOT_FAKE_PYTHON_LOG: join(root, 'python.log'),
      NOTICEPILOT_FAKE_OPENSSL_STATE: join(root, 'openssl-state'),
      NOTICEPILOT_FAKE_NODE_LOG: join(root, 'node.log'),
      NOTICEPILOT_FAKE_PLUTIL_LOG: join(root, 'plutil.log'),
      NOTICEPILOT_FAKE_LAUNCHCTL_LOG: join(root, 'launchctl.log'),
      NOTICEPILOT_FAKE_LAUNCHCTL_TRACE: join(root, 'launchctl-trace.log'),
      NOTICEPILOT_FAKE_LAUNCHCTL_STATE: join(root, 'launchctl-state.json'),
      NOTICEPILOT_FAKE_SLEEP_LOG: join(root, 'sleep.log'),
      NOTICEPILOT_FAKE_NPM_LOG: join(root, 'npm.log'),
      NOTICEPILOT_FAKE_BACKUP_SUMMARY_STATE: join(root, 'backup-summary-state'),
      NOTICEPILOT_LOCAL_LAUNCH_AGENTS_ROOT: join(root, 'LaunchAgents'),
    },
  }
}

function run(instance, ...commands) {
  return spawnSync('bash', [SCRIPT, ...commands], {
    cwd: ROOT,
    env: instance.env,
    encoding: 'utf8',
  })
}

function runWithInput(instance, input, ...commands) {
  return spawnSync('bash', [SCRIPT, ...commands], {
    cwd: ROOT,
    env: instance.env,
    encoding: 'utf8',
    input,
  })
}

function calls(path) {
  return readFileSync(path, 'utf8').trim().split('\n').filter(Boolean).map(JSON.parse)
}

function launchctlTrace(instance) {
  return calls(instance.env.NOTICEPILOT_FAKE_LAUNCHCTL_TRACE)
}

function launchctlTraceForLabel(trace, label) {
  const domainTarget = `gui/${process.getuid()}/${label}`
  return trace.filter(({ argv }) => argv.some((value) => (
    value === domainTarget || value.endsWith(`/${label}.plist`)
  )))
}

test('local init creates private secrets, persistent PostgreSQL 17, migrations, and sanitized status', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  const initialized = run(instance, 'init')
  assert.equal(initialized.status, 0, initialized.stderr)

  const password = readFileSync(join(instance.runtime, 'postgres-password'), 'utf8').trim()
  const adminKey = readFileSync(join(instance.runtime, 'admin-key'), 'utf8').trim()
  assert.match(password, /^[A-Za-z0-9_-]{32,256}$/)
  assert.match(adminKey, /^[A-Za-z0-9_-]{32,256}$/)
  assert.notEqual(password, adminKey)
  assert.equal(statSync(instance.runtime).mode & 0o777, 0o700)
  assert.equal(statSync(join(instance.runtime, 'postgres-password')).mode & 0o777, 0o600)
  assert.equal(statSync(join(instance.runtime, 'admin-key')).mode & 0o777, 0o600)
  assert.equal(statSync(join(instance.runtime, 'requirements.sha256')).mode & 0o777, 0o600)
  assert.equal(initialized.stdout.includes(password), false)
  assert.equal(initialized.stdout.includes(adminKey), false)

  const dockerCalls = calls(instance.dockerLog)
  const volumeCreate = dockerCalls.find((call) => call[0] === 'volume' && call[1] === 'create')
  assert(volumeCreate)
  assert(volumeCreate.includes('noticepilot.environment=local-personal'))
  assert.equal(volumeCreate.at(-1), 'noticepilot-published-local-postgres17-data')
  const containerRun = dockerCalls.find((call) => call[0] === 'run')
  assert(containerRun)
  assert(containerRun.includes('postgres:17'))
  assert(containerRun.includes('127.0.0.1:55433:5432'))
  assert(containerRun.includes('unless-stopped'))
  assert(containerRun.includes('POSTGRES_PASSWORD_FILE=/run/secrets/postgres-password'))
  assert(containerRun.includes('type=volume,src=noticepilot-published-local-postgres17-data,dst=/var/lib/postgresql/data'))
  assert(containerRun.includes(`type=bind,src=${instance.runtime}/postgres-password,dst=/run/secrets/postgres-password,readonly`))
  assert.equal(containerRun.some((value) => value.startsWith('POSTGRES_PASSWORD=')), false)

  const status = run(instance, 'status')
  assert.equal(status.status, 0, status.stderr)
  assert.match(status.stdout, /container=noticepilot-published-local-postgres17/)
  assert.match(status.stdout, /database=noticepilot_local server_version_num=17xxxx migrations=14/)
  assert.equal(status.stdout.includes(password), false)
  assert.equal(status.stdout.includes(adminKey), false)

  const second = run(instance, 'init')
  assert.equal(second.status, 0, second.stderr)
  const repeatedCalls = calls(instance.dockerLog)
  assert.equal(repeatedCalls.filter((call) => call[0] === 'volume' && call[1] === 'create').length, 1)
  assert.equal(repeatedCalls.filter((call) => call[0] === 'run').length, 1)
  assert.equal(readFileSync(join(instance.runtime, 'postgres-password'), 'utf8').trim(), password)
  assert.equal(readFileSync(join(instance.runtime, 'admin-key'), 'utf8').trim(), adminKey)
})

test('run-server passes private runtime only to the loopback process and never prints it', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)
  const result = run(instance, 'run-server')
  assert.equal(result.status, 0, result.stderr)
  const payload = JSON.parse(readFileSync(instance.nodeLog, 'utf8'))
  const password = readFileSync(join(instance.runtime, 'postgres-password'), 'utf8').trim()
  const adminKey = readFileSync(join(instance.runtime, 'admin-key'), 'utf8').trim()
  assert.deepEqual(payload.argv, [join(ROOT, 'server', 'src', 'index.js')])
  assert.equal(payload.host, '127.0.0.1')
  assert.equal(payload.port, '18766')
  assert.equal(payload.enabled, 'true')
  assert.equal(payload.academic_rendering_enabled, 'true')
  assert.equal(payload.academic_provisioning_enabled, 'true')
  assert.equal(payload.academic_public_beta_enabled, 'true')
  assert.equal(payload.admin_key, adminKey)
  assert.equal(payload.database_url, `postgresql://noticepilot_local:${password}@127.0.0.1:55433/noticepilot_local`)
  assert.equal(payload.academic_database_url, payload.database_url)
  assert.equal(payload.python, join(instance.runtime, 'venv', 'bin', 'python'))
  assert.equal(result.stdout.includes(password), false)
  assert.equal(result.stdout.includes(adminKey), false)
})

test('local runtime accepts later PostgreSQL 17 patch releases', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  instance.env.NOTICEPILOT_FAKE_SERVER_VERSION = '170099'
  const result = run(instance, 'init')
  assert.equal(result.status, 0, result.stderr)
  assert.match(result.stdout, /server_version_num=17xxxx/)
})

test('local runtime accepts Docker Desktop host-mount normalization only', (t) => {
  const instance = fixture({ scenario: 'docker-desktop' })
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  const result = run(instance, 'init')
  assert.equal(result.status, 0, result.stderr)
})

test('personal refresh rejects retired bootstrap and writes only bounded private redacted records', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)

  const history = join(instance.runtime, 'refresh-history.jsonl')
  writeFileSync(history, 'x'.repeat(300_000), { mode: 0o600 })
  const beforeRetiredCommandCalls = calls(instance.pythonLog).length
  const retired = run(instance, 'bootstrap-refresh', '--confirm-bootstrap')
  assert.equal(retired.status, 64)
  assert.doesNotMatch(retired.stderr, /bootstrap-refresh/)
  assert.equal(calls(instance.pythonLog).length, beforeRetiredCommandCalls)

  const incremental = run(instance, 'refresh')
  assert.equal(incremental.status, 0, incremental.stderr)
  assert.equal(incremental.stderr, '')
  const refreshReport = JSON.parse(incremental.stdout)
  assert.equal(refreshReport.state, 'clean')
  assert.equal(statSync(history).mode & 0o777, 0o600)
  assert.equal(statSync(`${history}.1`).mode & 0o777, 0o600)
  assert.equal(readFileSync(`${history}.1`, 'utf8').length, 300_000)
  const firstRecord = JSON.parse(readFileSync(history, 'utf8').trim())
  assert.equal(firstRecord.exitCode, 0)
  assert.equal(firstRecord.report.state, 'clean')
  assert.match(firstRecord.recordedAt, /^\d{4}-\d{2}-\d{2}T/)
  assert.match(firstRecord.startedAt, /^\d{4}-\d{2}-\d{2}T/)
  assert.ok(Date.parse(firstRecord.startedAt) <= Date.parse(firstRecord.recordedAt))
  assert.equal(statSync(join(instance.runtime, 'last-refresh.json')).mode & 0o777, 0o600)
  assert.equal(statSync(join(instance.runtime, 'refresh.lock'), { throwIfNoEntry: false }), undefined)

  const pythonCalls = calls(instance.pythonLog)
  assert.deepEqual(calls(instance.pythonLog).at(-1).argv.slice(-1), ['refresh'])
  assert.equal(readFileSync(history, 'utf8').trim().split('\n').length, 1)

  mkdirSync(join(instance.runtime, 'refresh.lock'))
  writeFileSync(join(instance.runtime, 'refresh.lock', 'pid'), `${process.pid}\n`, { mode: 0o600 })
  const beforeCalls = calls(instance.pythonLog).length
  const blocked = run(instance, 'refresh')
  assert.notEqual(blocked.status, 0)
  assert.match(blocked.stderr, /already running/i)
  assert.equal(calls(instance.pythonLog).length, beforeCalls)
})

test('launchd install renders no secrets and atomically activates only the personal jobs', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)
  const installed = run(instance, 'install-launchd')
  assert.equal(installed.status, 0, installed.stderr)

  const launchRoot = instance.env.NOTICEPILOT_LOCAL_LAUNCH_AGENTS_ROOT
  const serverPath = join(launchRoot, 'com.noticepilot.published-notice-server.plist')
  const refreshPath = join(launchRoot, 'com.noticepilot.published-notice-refresh.plist')
  const lanPath = join(launchRoot, 'com.noticepilot.published-notice-lan.plist')
  const server = readFileSync(serverPath, 'utf8')
  const refresh = readFileSync(refreshPath, 'utf8')
  const lan = readFileSync(lanPath, 'utf8')
  const password = readFileSync(join(instance.runtime, 'postgres-password'), 'utf8').trim()
  const adminKey = readFileSync(join(instance.runtime, 'admin-key'), 'utf8').trim()
  for (const value of [server, refresh, lan]) {
    assert.equal(value.includes('__REPOSITORY_ROOT__'), false)
    assert.equal(value.includes('__RUNTIME_ROOT__'), false)
    assert.equal(value.includes(password), false)
    assert.equal(value.includes(adminKey), false)
  }
  assert.match(server, /com\.noticepilot\.published-notice-server/)
  assert.match(server, /run-server/)
  assert.match(server, /<key>KeepAlive<\/key>\s*<true\/>/)
  assert.match(server, /<key>PATH<\/key>\s*<string>[^<]+<\/string>/)
  assert.equal(server.includes(instance.bin), true)
  assert.match(refresh, /com\.noticepilot\.published-notice-refresh/)
  assert.match(refresh, /<integer>3600<\/integer>/)
  assert.equal(refresh.includes(instance.bin), true)
  assert.match(lan, /com\.noticepilot\.published-notice-lan/)
  assert.match(lan, /run-published-notice-lan-caddy\.mjs/)
  assert.match(lan, /<string>supervise<\/string>/)
  assert.match(lan, /<key>RunAtLoad<\/key>\s*<true\/>/)
  assert.match(lan, /<key>KeepAlive<\/key>\s*<true\/>/)
  assert.match(lan, /<key>ProcessType<\/key>\s*<string>Background<\/string>/)
  assert.match(lan, /<key>ThrottleInterval<\/key>\s*<integer>30<\/integer>/)
  assert.match(lan, /<key>Umask<\/key>\s*<integer>63<\/integer>/)
  assert.equal(lan.includes(instance.bin), true)
  assert.equal(statSync(serverPath).mode & 0o777, 0o600)
  assert.equal(statSync(refreshPath).mode & 0o777, 0o600)
  assert.equal(statSync(lanPath).mode & 0o777, 0o600)
  const appRoot = join(instance.runtime, 'app')
  assert.match(server, new RegExp(appRoot.replaceAll(/[.*+?^${}()|[\]\\]/g, '\\$&')))
  assert.equal(server.includes(ROOT), false)
  assert.equal(refresh.includes(ROOT), false)
  assert.equal(lan.includes(ROOT), false)
  assert.equal(statSync(join(appRoot, 'scripts', 'published-notice-local-runtime.sh')).mode & 0o777, 0o755)
  assert.equal(statSync(join(appRoot, 'scripts', 'deployment', 'run-published-notice-lan-caddy.mjs')).isFile(), true)
  assert.equal(statSync(join(appRoot, 'deploy', 'caddy', 'Caddyfile.published-lan')).isFile(), true)
  assert.equal(statSync(join(appRoot, 'config', 'launchd', 'com.noticepilot.published-notice-lan.plist.template')).isFile(), true)
  assert.equal(statSync(join(appRoot, 'server', 'src', 'index.js')).isFile(), true)
  assert.equal(statSync(join(appRoot, 'server', 'python', 'knu_published_notice_calendar_personal_refresh.py')).isFile(), true)
  assert.equal(statSync(join(appRoot, 'packages', 'noticepilot-knu-crawler', 'migrations', 'postgresql', '0011_published_notice_subscription.sql')).isFile(), true)
  assert.equal(statSync(join(appRoot, 'packages', 'noticepilot-knu-crawler', 'configs', 'knu_board_registry.v0.2.json')).isFile(), true)
  for (const relativePath of [
    'configs/academic_live_source_registry.v0.1.json',
    'configs/academic_parent_schedules/knu_2026_academic_calendar.v0.1.json',
    'configs/academic_term_bundle_policy.v0.1.json',
  ]) {
    assert.equal(
      readFileSync(
        join(appRoot, 'packages', 'noticepilot-knu-crawler', relativePath),
        'utf8',
      ),
      readFileSync(
        relativePath.startsWith('configs/academic_parent_schedules/')
          ? instance.env.NOTICEPILOT_ACADEMIC_PARENT_SCHEDULE_PATH
          : join(ROOT, 'packages', 'noticepilot-knu-crawler', relativePath),
        'utf8',
      ),
    )
  }
  const persistenceRoot = join(appRoot, 'packages', 'noticepilot-knu-crawler', 'persistence')
  assert.deepEqual(
    execFileSync('/bin/ls', ['-1', persistenceRoot], { encoding: 'utf8' }).trim().split('\n'),
    [
      '__init__.py',
      'academic_companion_store.py',
      'persisted_academic_eligibility.py',
      'postgres_academic_companion_store.py',
      'postgres_published_notice_calendar_store.py',
    ],
  )
  assert.equal(readFileSync(join(persistenceRoot, '__init__.py'), 'utf8'), '')
  const runtimeRoot = join(appRoot, 'packages', 'noticepilot-knu-crawler', 'runtime')
  assert.deepEqual(
    execFileSync('/bin/ls', ['-1', runtimeRoot], { encoding: 'utf8' }).trim().split('\n'),
    [
      'academic_feed_eligibility.py',
      'academic_revision_authority_adapter.py',
      'domain_feed_eligibility_dispatch.py',
    ],
  )
  assert.equal(statSync(join(appRoot, 'node_modules')).isDirectory(), true)
  const npmCall = JSON.parse(readFileSync(instance.env.NOTICEPILOT_FAKE_NPM_LOG, 'utf8').trim())
  assert.deepEqual(npmCall.argv, ['ci', '--omit=dev', '--ignore-scripts', '--no-audit', '--no-fund'])
  assert.match(npmCall.cwd, new RegExp(`^${appRoot.replaceAll(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\.next\\.[0-9]+$`))

  const launchCalls = calls(instance.env.NOTICEPILOT_FAKE_LAUNCHCTL_LOG)
  assert.equal(launchCalls.filter((call) => call[0] === 'bootstrap').length, 3)
  assert.equal(launchCalls.filter((call) => call[0] === 'enable').length, 3)
  assert.deepEqual(
    launchCalls.filter((call) => call[0] === 'kickstart').map((call) => call.at(-1)),
    [
      `gui/${process.getuid()}/com.noticepilot.published-notice-server`,
      `gui/${process.getuid()}/com.noticepilot.published-notice-lan`,
    ],
  )

  const status = run(instance, 'launchd-status')
  assert.equal(status.status, 0, status.stderr)
  assert.match(status.stdout, /server=loaded refresh=loaded lan=loaded/)
  assert.equal(status.stdout.includes(password), false)
  assert.equal(status.stdout.includes(adminKey), false)

  writeFileSync(join(appRoot, '.noticepilot-runtime-migration'), '14\n', { mode: 0o600 })
  const reinstall = run(instance, 'install-launchd')
  assert.equal(reinstall.status, 0, reinstall.stderr)
  assert.equal(readFileSync(join(instance.runtime, 'app', '.noticepilot-runtime-migration'), 'utf8'), '14\n')
  const repeatedCalls = calls(instance.env.NOTICEPILOT_FAKE_LAUNCHCTL_LOG)
  assert.equal(repeatedCalls.filter((call) => call[0] === 'bootout').length, 3)
  assert.equal(repeatedCalls.filter((call) => call[0] === 'bootstrap').length, 6)
})

test('launchd reinstall observes delayed job removal before bootstrapping once', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)
  assert.equal(run(instance, 'install-launchd').status, 0)
  const traceOffset = launchctlTrace(instance).length
  instance.env.NOTICEPILOT_FAKE_LAUNCHCTL_UNLOAD_DELAY_PRINTS = '1'

  const reinstalled = run(instance, 'install-launchd')
  const trace = launchctlTrace(instance).slice(traceOffset)
  assert.equal(reinstalled.status, 0, JSON.stringify(trace))

  for (const label of [
    'com.noticepilot.published-notice-server',
    'com.noticepilot.published-notice-refresh',
    'com.noticepilot.published-notice-lan',
  ]) {
    const jobTrace = launchctlTraceForLabel(trace, label)
    assert.deepEqual(
      jobTrace.slice(0, 6).map(({ argv, result }) => `${argv[0]}:${result}`),
      [
        'print:loaded',
        'bootout:success',
        'print:loaded',
        'print:absent',
        'bootstrap:success',
        'enable:success',
      ],
    )
    assert.equal(jobTrace.filter(({ argv }) => argv[0] === 'bootout').length, 1)
    assert.equal(jobTrace.filter(({ argv }) => argv[0] === 'bootstrap').length, 1)
  }
})

test('launchd install bootstraps an already absent job without bootout or waiting', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)

  const installed = run(instance, 'install-launchd')
  const trace = launchctlTrace(instance)
  assert.equal(installed.status, 0, JSON.stringify(trace))

  for (const label of [
    'com.noticepilot.published-notice-server',
    'com.noticepilot.published-notice-refresh',
    'com.noticepilot.published-notice-lan',
  ]) {
    const jobTrace = launchctlTraceForLabel(trace, label)
    assert.deepEqual(
      jobTrace.slice(0, 3).map(({ argv, result }) => `${argv[0]}:${result}`),
      ['print:absent', 'bootstrap:success', 'enable:success'],
    )
    assert.equal(jobTrace.some(({ argv }) => argv[0] === 'bootout'), false)
  }
  assert.equal(statSync(instance.env.NOTICEPILOT_FAKE_SLEEP_LOG, { throwIfNoEntry: false }), undefined)
})

test('launchd reinstall times out before bootstrap when removal never completes', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)
  assert.equal(run(instance, 'install-launchd').status, 0)
  const traceOffset = launchctlTrace(instance).length
  instance.env.NOTICEPILOT_FAKE_LAUNCHCTL_UNLOAD_DELAY_PRINTS = '1000'

  const reinstalled = run(instance, 'install-launchd')
  const trace = launchctlTrace(instance).slice(traceOffset)
  const serverTrace = launchctlTraceForLabel(
    trace,
    'com.noticepilot.published-notice-server',
  )
  assert.notEqual(reinstalled.status, 0)
  assert.match(reinstalled.stderr, /launchd job removal did not complete before timeout/)
  assert.equal(serverTrace.filter(({ argv }) => argv[0] === 'bootout').length, 1)
  assert.equal(serverTrace.filter(({ argv }) => argv[0] === 'bootstrap').length, 0)
  assert.equal(serverTrace.at(-1).result, 'loaded')
  assert.equal(calls(instance.env.NOTICEPILOT_FAKE_SLEEP_LOG).length > 0, true)
})

test('launchd reinstall does not retry bootstrap failure after synchronized removal', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)
  assert.equal(run(instance, 'install-launchd').status, 0)
  const traceOffset = launchctlTrace(instance).length
  instance.env.NOTICEPILOT_FAKE_LAUNCHCTL_UNLOAD_DELAY_PRINTS = '1'
  instance.env.NOTICEPILOT_FAKE_LAUNCHCTL_BOOTSTRAP_FAILURE = 'true'

  const reinstalled = run(instance, 'install-launchd')
  const trace = launchctlTrace(instance).slice(traceOffset)
  const serverTrace = launchctlTraceForLabel(
    trace,
    'com.noticepilot.published-notice-server',
  )
  assert.notEqual(reinstalled.status, 0)
  assert.deepEqual(
    serverTrace.slice(0, 5).map(({ argv, result }) => `${argv[0]}:${result}`),
    [
      'print:loaded',
      'bootout:success',
      'print:loaded',
      'print:absent',
      'bootstrap:failed',
    ],
  )
  assert.equal(serverTrace.filter(({ argv }) => argv[0] === 'bootout').length, 1)
  assert.equal(serverTrace.filter(({ argv }) => argv[0] === 'bootstrap').length, 1)
})

test('backup and isolated restore rehearsal preserve a private capability-safe PostgreSQL archive', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)

  const backedUp = run(instance, 'backup')
  assert.equal(backedUp.status, 0, backedUp.stderr)
  assert.equal(backedUp.stderr, '')
  const backupRoot = join(instance.runtime, 'backups')
  assert.equal(statSync(backupRoot).mode & 0o777, 0o700)
  const backupNames = readdirSync(backupRoot).sort()
  assert.equal(backupNames.length, 2)
  const archiveName = backupNames.find((name) => name.endsWith('.dump'))
  const manifestName = backupNames.find((name) => name.endsWith('.json'))
  assert.match(archiveName, /^published-notice-[0-9]{8}T[0-9]{6}Z\.dump$/)
  assert.equal(manifestName, archiveName.replace(/\.dump$/, '.json'))
  const archivePath = join(backupRoot, archiveName)
  const manifestPath = join(backupRoot, manifestName)
  assert.equal(statSync(archivePath).mode & 0o777, 0o600)
  assert.equal(statSync(manifestPath).mode & 0o777, 0o600)
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))
  assert.deepEqual(Object.keys(manifest).sort(), [
    'archiveSha256',
    'createdAt',
    'format',
    'schemaSummary',
  ])
  assert.equal(manifest.format, 'noticepilot.postgresql17.custom.v0.1')
  assert.deepEqual(manifest.schemaSummary, {
    migrationCount: 14,
    rowCount: 71,
    stateSha256: 'a'.repeat(64),
    tableCount: 8,
  })
  const password = readFileSync(join(instance.runtime, 'postgres-password'), 'utf8').trim()
  const adminKey = readFileSync(join(instance.runtime, 'admin-key'), 'utf8').trim()
  assert.equal(backedUp.stdout.includes(password), false)
  assert.equal(backedUp.stdout.includes(adminKey), false)
  assert.equal(readFileSync(manifestPath, 'utf8').includes(password), false)
  assert.equal(readFileSync(manifestPath, 'utf8').includes(adminKey), false)

  const beforeRehearsal = calls(instance.dockerLog).length
  const rehearsed = run(instance, 'restore-rehearsal', '--backup', archivePath)
  assert.equal(rehearsed.status, 0, rehearsed.stderr)
  assert.match(rehearsed.stdout, /restore_rehearsal=passed/)
  const rehearsalCalls = calls(instance.dockerLog).slice(beforeRehearsal)
  assert.equal(rehearsalCalls.some((call) => call[0] === 'stop'), false)
  assert.equal(rehearsalCalls.some((call) => call[0] === 'run'), false)
  assert.equal(rehearsalCalls.filter((call) => call.includes('createdb')).length, 1)
  assert.equal(rehearsalCalls.filter((call) => call.includes('dropdb')).length, 1)
  assert.equal(rehearsalCalls.filter((call) => call.includes('pg_restore') && call.includes('--list')).length, 1)
  assert.equal(rehearsalCalls.filter((call) => call.includes('pg_restore') && call.includes('--single-transaction')).length, 1)
  assert.equal(rehearsed.stdout.includes(manifest.schemaSummary.stateSha256), false)
  assert.equal(rehearsed.stdout.includes(password), false)
  assert.equal(rehearsed.stdout.includes(adminKey), false)
})

test('restore rehearsal rejects a modified archive before creating a database', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)
  assert.equal(run(instance, 'backup').status, 0)
  const backupRoot = join(instance.runtime, 'backups')
  const archivePath = join(backupRoot, readdirSync(backupRoot).find((name) => name.endsWith('.dump')))
  writeFileSync(archivePath, 'modified', { mode: 0o600 })

  const beforeRehearsal = calls(instance.dockerLog).length
  const rejected = run(instance, 'restore-rehearsal', '--backup', archivePath)
  assert.notEqual(rejected.status, 0)
  assert.match(rejected.stderr, /backup manifest or archive is invalid/i)
  const rehearsalCalls = calls(instance.dockerLog).slice(beforeRehearsal)
  assert.equal(rehearsalCalls.some((call) => call.includes('createdb')), false)
  assert.equal(rehearsalCalls.some((call) => call.includes('pg_restore')), false)
})

test('backup fails closed without artifacts when database state changes during the dump', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)
  instance.env.NOTICEPILOT_FAKE_BACKUP_SUMMARY_CHANGES = 'true'

  const rejected = run(instance, 'backup')
  assert.notEqual(rejected.status, 0)
  assert.match(rejected.stderr, /database changed during backup/i)
  assert.deepEqual(readdirSync(join(instance.runtime, 'backups')), [])
  assert.equal(statSync(join(instance.runtime, 'refresh.lock'), { throwIfNoEntry: false }), undefined)
})

test('installed runtime sync atomically aligns only the validated snapshot script', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)
  assert.equal(run(instance, 'install-launchd').status, 0)
  const installedScript = join(instance.runtime, 'app', 'scripts', 'published-notice-local-runtime.sh')
  writeFileSync(installedScript, '#!/usr/bin/env bash\nexit 99\n', { mode: 0o755 })
  const launchCallsBefore = calls(instance.env.NOTICEPILOT_FAKE_LAUNCHCTL_LOG).length

  const aligned = run(instance, 'sync-installed-runtime')
  assert.equal(aligned.status, 0, aligned.stderr)
  assert.equal(aligned.stdout, 'installed_runtime_script=aligned\n')
  assert.equal(readFileSync(installedScript, 'utf8'), readFileSync(SCRIPT, 'utf8'))
  assert.equal(statSync(installedScript).mode & 0o777, 0o755)
  assert.equal(calls(instance.env.NOTICEPILOT_FAKE_LAUNCHCTL_LOG).length, launchCallsBefore)

  const repeated = run(instance, 'sync-installed-runtime')
  assert.equal(repeated.status, 0, repeated.stderr)
  assert.equal(repeated.stdout, 'installed_runtime_script=aligned\n')
})

test('installed migration-14 runtime reports status and preserves backup restore support', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)
  assert.equal(run(instance, 'install-launchd').status, 0)
  const installedRoot = join(instance.runtime, 'app')
  instance.env.NOTICEPILOT_FAKE_BACKUP_MIGRATION_COUNT = '14'
  const installedScript = join(installedRoot, 'scripts', 'published-notice-local-runtime.sh')

  const status = spawnSync('bash', [installedScript, 'status'], {
    cwd: installedRoot,
    env: instance.env,
    encoding: 'utf8',
  })
  assert.equal(status.status, 0, status.stderr)
  assert.match(status.stdout, /migrations=14/)

  const backedUp = spawnSync('bash', [installedScript, 'backup'], {
    cwd: installedRoot,
    env: instance.env,
    encoding: 'utf8',
  })
  assert.equal(backedUp.status, 0, backedUp.stderr)
  const backupRoot = join(instance.runtime, 'backups')
  const manifestName = readdirSync(backupRoot).find((name) => name.endsWith('.json'))
  const manifest = JSON.parse(readFileSync(join(backupRoot, manifestName), 'utf8'))
  assert.equal(manifest.schemaSummary.migrationCount, 14)

  const archivePath = join(backupRoot, manifestName.replace(/\.json$/, '.dump'))
  const rehearsed = spawnSync(
    'bash',
    [installedScript, 'restore-rehearsal', '--backup', archivePath],
    {
      cwd: installedRoot,
      env: instance.env,
      encoding: 'utf8',
    },
  )
  assert.equal(rehearsed.status, 0, rehearsed.stderr)
  assert.match(rehearsed.stdout, /restore_rehearsal=passed/)
})

test('backup retention deletes only validated pairs older than the latest two after exact confirmation', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)
  assert.equal(run(instance, 'backup').status, 0)
  const backupRoot = join(instance.runtime, 'backups')
  const currentArchive = readdirSync(backupRoot).find((name) => name.endsWith('.dump'))
  const currentManifest = currentArchive.replace(/\.dump$/, '.json')
  for (const stamp of ['20260101T000000Z', '20260102T000000Z']) {
    copyFileSync(join(backupRoot, currentArchive), join(backupRoot, `published-notice-${stamp}.dump`))
    copyFileSync(join(backupRoot, currentManifest), join(backupRoot, `published-notice-${stamp}.json`))
    chmodSync(join(backupRoot, `published-notice-${stamp}.dump`), 0o600)
    chmodSync(join(backupRoot, `published-notice-${stamp}.json`), 0o600)
  }

  const unconfirmed = run(instance, 'prune-backups', '--keep-latest', '2')
  assert.notEqual(unconfirmed.status, 0)
  assert.equal(readdirSync(backupRoot).length, 6)

  const pruned = run(instance, 'prune-backups', '--keep-latest', '2', '--confirm-delete')
  assert.equal(pruned.status, 0, pruned.stderr)
  assert.equal(pruned.stdout, 'backup_retention=applied retained_pairs=2 deleted_pairs=1\n')
  assert.deepEqual(
    readdirSync(backupRoot).sort(),
    [
      'published-notice-20260102T000000Z.dump',
      'published-notice-20260102T000000Z.json',
      currentArchive,
      currentManifest,
    ].sort(),
  )
})

test('an incompatible existing personal container fails closed without mutation', (t) => {
  const instance = fixture()
  t.after(() => rmSync(instance.root, { recursive: true, force: true }))
  assert.equal(run(instance, 'init').status, 0)
  instance.env.NOTICEPILOT_FAKE_DOCKER_SCENARIO = 'mismatch'
  const before = calls(instance.dockerLog).length
  const failed = run(instance, 'ensure')
  assert.notEqual(failed.status, 0)
  assert.match(failed.stderr, /incompatible/i)
  const later = calls(instance.dockerLog).slice(before)
  assert.equal(later.some((call) => ['run', 'start', 'stop'].includes(call[0])), false)
})
