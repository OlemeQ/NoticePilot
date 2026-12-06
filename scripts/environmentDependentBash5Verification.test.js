import assert from 'node:assert/strict'
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { spawnSync } from 'node:child_process'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const runnerPath = fileURLToPath(
  new URL('./environment-dependent-bash5-verification.mjs', import.meta.url),
)
const repositoryRoot = fileURLToPath(new URL('../', import.meta.url))

function writeExecutable(path, source) {
  writeFileSync(path, source)
  chmodSync(path, 0o755)
}

function runVerification({ bashMajor = '5', testStatus = '0', includeBash = true } = {}) {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-bash5-verification-'))

  if (includeBash) {
    writeExecutable(join(temporaryDirectory, 'bash'), `#!/bin/sh
printf '%s' "$NP_FAKE_BASH_MAJOR"
`)
  }
  writeExecutable(join(temporaryDirectory, 'npm'), `#!/bin/sh
case "$*" in
  'run test:public-beta-bash5:raw')
    exit "$NP_FAKE_TEST_STATUS"
    ;;
  *)
    exit 65
    ;;
esac
`)

  try {
    return spawnSync(process.execPath, [runnerPath], {
      cwd: repositoryRoot,
      encoding: 'utf8',
      env: {
        PATH: temporaryDirectory,
        NP_FAKE_BASH_MAJOR: bashMajor,
        NP_FAKE_TEST_STATUS: testStatus,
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

function runPackageScriptWithBash3() {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-bash5-package-'))
  writeExecutable(join(temporaryDirectory, 'bash'), `#!/bin/sh
printf '3'
`)

  try {
    return spawnSync('npm', ['run', '--silent', 'test:public-beta-bash5'], {
      cwd: repositoryRoot,
      encoding: 'utf8',
      env: {
        ...process.env,
        PATH: `${temporaryDirectory}:${process.env.PATH}`,
      },
    })
  } finally {
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
}

test('Bash verifier exposes the shared environment-dependent status schema', () => {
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

test('missing Bash reports incompatible tooling without running tests', () => {
  const result = runVerification({ includeBash: false })

  assert.equal(result.status, 3)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'public-beta-bash5',
    status: 'blocked_tooling_incompatible',
    skippedSilently: false,
    reason: 'bash_unavailable',
  })
})

test('Bash 3 reports incompatible tooling instead of a passing skip', () => {
  const result = runVerification({ bashMajor: '3' })

  assert.equal(result.status, 3)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'public-beta-bash5',
    status: 'blocked_tooling_incompatible',
    skippedSilently: false,
    reason: 'bash_5_unavailable',
  })
})

test('Bash 5 runs the raw suite and reports passed', () => {
  const result = runVerification({ bashMajor: '5' })

  assert.equal(result.status, 0)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'public-beta-bash5',
    status: 'passed',
    skippedSilently: false,
    reason: 'test_suite_completed',
  })
})

test('Bash 5 preserves a raw suite failure', () => {
  const result = runVerification({ bashMajor: '5', testStatus: '9' })

  assert.equal(result.status, 1)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'public-beta-bash5',
    status: 'failed',
    skippedSilently: false,
    reason: 'test_suite_failed',
  })
})

test('public package command reports local Bash 3 as a blocker', () => {
  const result = runPackageScriptWithBash3()

  assert.equal(result.status, 3)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'public-beta-bash5',
    status: 'blocked_tooling_incompatible',
    skippedSilently: false,
    reason: 'bash_5_unavailable',
  })
})
