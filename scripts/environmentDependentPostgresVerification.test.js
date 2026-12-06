import assert from 'node:assert/strict'
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { spawnSync } from 'node:child_process'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const runnerPath = fileURLToPath(
  new URL('./environment-dependent-postgres-verification.mjs', import.meta.url),
)

function writeExecutable(path, source) {
  writeFileSync(path, source)
  chmodSync(path, 0o755)
}

function runVerification(suite, overrides = {}) {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-environment-verification-'))
  const eventPath = join(temporaryDirectory, 'events.log')

  writeExecutable(join(temporaryDirectory, 'python3'), `#!/bin/sh
exit "\${NP_FAKE_PREFLIGHT_STATUS:-0}"
`)
  writeExecutable(join(temporaryDirectory, 'npm'), `#!/bin/sh
printf '%s\\n' "$*" >> "$NP_FAKE_EVENT_PATH"
case "$*" in
  'run test:academic-postgres:raw'|'run test:general-notice-s2:raw')
    exit "\${NP_FAKE_TEST_STATUS:-0}"
    ;;
  *)
    exit 65
    ;;
esac
`)

  try {
    return spawnSync(process.execPath, [runnerPath, suite], {
      cwd: fileURLToPath(new URL('../', import.meta.url)),
      encoding: 'utf8',
      env: {
        PATH: temporaryDirectory,
        NP_FAKE_EVENT_PATH: eventPath,
        NP_FAKE_PREFLIGHT_STATUS: '0',
        NP_FAKE_TEST_STATUS: '0',
        ...overrides,
      },
    })
  } finally {
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
}

function parseResult(result) {
  assert.equal(result.stderr, '')
  return JSON.parse(result.stdout)
}

function runPackageScriptWithoutDatabase(script) {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-package-verification-'))
  writeExecutable(join(temporaryDirectory, 'python3'), `#!/bin/sh
exit 0
`)
  const environment = {
    ...process.env,
    PATH: `${temporaryDirectory}:${process.env.PATH}`,
  }
  delete environment.NOTICEPILOT_ACADEMIC_DATABASE_URL
  delete environment.NOTICEPILOT_GENERAL_NOTICE_DATABASE_URL
  delete environment.NOTICEPILOT_TEST_POSTGRES

  try {
    return spawnSync('npm', ['run', '--silent', script], {
      cwd: fileURLToPath(new URL('../', import.meta.url)),
      encoding: 'utf8',
      env: environment,
    })
  } finally {
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
}

function runPublishedNoticePostgresScriptWithoutDatabase() {
  const environment = { ...process.env }
  delete environment.NOTICEPILOT_ACADEMIC_DATABASE_URL
  delete environment.NOTICEPILOT_TEST_POSTGRES
  delete environment.PYTHONPATH

  return spawnSync(
    'npm',
    ['run', '--silent', 'test:published-notice-calendar:postgres:raw'],
    {
      cwd: fileURLToPath(new URL('../', import.meta.url)),
      encoding: 'utf8',
      env: environment,
    },
  )
}

test('schema exposes every issue #76 status and forbids silent skips', () => {
  const result = spawnSync(process.execPath, [runnerPath, '--schema'], {
    encoding: 'utf8',
  })

  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
  assert.deepEqual(JSON.parse(result.stdout), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    statuses: [
      'passed',
      'failed',
      'not_run_environment_unavailable',
      'blocked_tooling_incompatible',
      'accepted_provider_observability_limit',
    ],
    skippedSilently: false,
  })
})

test('academic verification reports missing environment as not run and exits nonzero', () => {
  const result = runVerification('academic-postgres')

  assert.equal(result.status, 2)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'academic-postgres',
    status: 'not_run_environment_unavailable',
    skippedSilently: false,
    reason: 'required_environment_missing',
  })
})

test('academic verification requires the explicit PostgreSQL test flag', () => {
  const result = runVerification('academic-postgres', {
    NOTICEPILOT_ACADEMIC_DATABASE_URL: 'postgresql://user:secret@127.0.0.1:5432/noticepilot_test',
  })

  assert.equal(result.status, 2)
  assert.equal(parseResult(result).status, 'not_run_environment_unavailable')
})

test('unavailable PostgreSQL reports not run without exposing its URL', () => {
  const databaseUrl = 'postgresql://sentinel-user:sentinel-secret@127.0.0.1:5432/noticepilot_test'
  const result = runVerification('academic-postgres', {
    NOTICEPILOT_ACADEMIC_DATABASE_URL: databaseUrl,
    NOTICEPILOT_TEST_POSTGRES: 'true',
    NP_FAKE_PREFLIGHT_STATUS: '2',
  })

  assert.equal(result.status, 2)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'academic-postgres',
    status: 'not_run_environment_unavailable',
    skippedSilently: false,
    reason: 'postgres_unavailable',
  })
  assert.doesNotMatch(`${result.stdout}\n${result.stderr}`, /sentinel-user|sentinel-secret/)
})

test('missing PostgreSQL driver reports incompatible tooling', () => {
  const result = runVerification('general-notice-s2-postgres', {
    NOTICEPILOT_GENERAL_NOTICE_DATABASE_URL: 'postgresql://user:secret@127.0.0.1:5432/general_notice_s2_test',
    NP_FAKE_PREFLIGHT_STATUS: '3',
  })

  assert.equal(result.status, 3)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'general-notice-s2-postgres',
    status: 'blocked_tooling_incompatible',
    skippedSilently: false,
    reason: 'python_postgres_driver_unavailable',
  })
})

test('non-PostgreSQL 17 server reports incompatible tooling', () => {
  const result = runVerification('general-notice-s2-postgres', {
    NOTICEPILOT_GENERAL_NOTICE_DATABASE_URL: 'postgresql://user:secret@127.0.0.1:5432/general_notice_s2_test',
    NP_FAKE_PREFLIGHT_STATUS: '4',
  })

  assert.equal(result.status, 3)
  assert.equal(parseResult(result).reason, 'postgres_version_incompatible')
})

test('ready academic environment runs the raw suite and reports passed', () => {
  const result = runVerification('academic-postgres', {
    NOTICEPILOT_ACADEMIC_DATABASE_URL: 'postgresql://user:secret@127.0.0.1:5432/noticepilot_test',
    NOTICEPILOT_TEST_POSTGRES: 'true',
  })

  assert.equal(result.status, 0)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'academic-postgres',
    status: 'passed',
    skippedSilently: false,
    reason: 'test_suite_completed',
  })
})

test('published notice PostgreSQL raw script imports shared test support in standalone execution', () => {
  const result = runPublishedNoticePostgresScriptWithoutDatabase()
  const output = `${result.stdout}\n${result.stderr}`

  assert.equal(result.status, 0, output)
  assert.match(output, /Ran 14 tests/)
  assert.doesNotMatch(output, /ModuleNotFoundError/)
})

test('ready General Notice environment runs the raw suite and preserves failure', () => {
  const result = runVerification('general-notice-s2-postgres', {
    NOTICEPILOT_GENERAL_NOTICE_DATABASE_URL: 'postgresql://user:secret@127.0.0.1:5432/general_notice_s2_test',
    NP_FAKE_TEST_STATUS: '9',
  })

  assert.equal(result.status, 1)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'general-notice-s2-postgres',
    status: 'failed',
    skippedSilently: false,
    reason: 'test_suite_failed',
  })
})

for (const [script, suite] of [
  ['test:academic-postgres', 'academic-postgres'],
  ['test:general-notice-s2', 'general-notice-s2-postgres'],
]) {
  test(`${script} does not report success when its database environment is absent`, () => {
    const result = runPackageScriptWithoutDatabase(script)

    assert.equal(result.status, 2)
    assert.deepEqual(JSON.parse(result.stdout), {
      schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
      suite,
      status: 'not_run_environment_unavailable',
      skippedSilently: false,
      reason: 'required_environment_missing',
    })
  })
}
