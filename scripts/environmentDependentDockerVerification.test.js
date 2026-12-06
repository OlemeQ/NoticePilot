import assert from 'node:assert/strict'
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { spawnSync } from 'node:child_process'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const runnerPath = fileURLToPath(
  new URL('./environment-dependent-docker-verification.mjs', import.meta.url),
)
const repositoryRoot = fileURLToPath(new URL('../', import.meta.url))

const SUCCESS_MARKERS = [
  'public_beta_compose_config_pass',
  'public_beta_image_build_pass',
  'public_beta_startup_pass',
  'public_beta_http_liveness_pass',
  'public_beta_postgres_readiness_pass',
  'public_beta_setup_pass',
  'public_beta_restart_pass',
  'public_beta_write_boundary_pass',
  'public_beta_resource_mutation_pass',
  'public_beta_cleanup_pass',
  'public_beta_smoke_pass',
].join('\n') + '\n'

function writeExecutable(path, source) {
  writeFileSync(path, source)
  chmodSync(path, 0o755)
}

function runVerification({
  includeDocker = true,
  daemonStatus = 0,
  composeStatus = 0,
  smokeStatus = 0,
  smokeStdout = SUCCESS_MARKERS,
} = {}) {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-docker-verification-'))

  if (includeDocker) {
    writeExecutable(join(temporaryDirectory, 'docker'), `#!/bin/sh
if [ "\${1:-}" = 'version' ]; then exit "$NP_FAKE_DAEMON_STATUS"; fi
if [ "\${1:-}" = 'compose' ] && [ "\${2:-}" = 'version' ]; then exit "$NP_FAKE_COMPOSE_STATUS"; fi
exit 65
`)
  }
  writeExecutable(join(temporaryDirectory, 'bash'), `#!/bin/sh
printf '%s' "$NP_FAKE_SMOKE_STDOUT"
exit "$NP_FAKE_SMOKE_STATUS"
`)

  try {
    return spawnSync(process.execPath, [runnerPath], {
      cwd: repositoryRoot,
      encoding: 'utf8',
      env: {
        PATH: temporaryDirectory,
        NP_FAKE_DAEMON_STATUS: String(daemonStatus),
        NP_FAKE_COMPOSE_STATUS: String(composeStatus),
        NP_FAKE_SMOKE_STATUS: String(smokeStatus),
        NP_FAKE_SMOKE_STDOUT: smokeStdout,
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

function passedStage(stage, reason) {
  return { stage, status: 'passed', reason }
}

const DAEMON_PASSED = passedStage('daemon', 'docker_daemon_available')
const COMPOSE_PASSED = passedStage('compose_tooling', 'compose_available')

test('Docker verifier exposes the shared environment-dependent status schema', () => {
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

test('missing Docker CLI reports incompatible tooling', () => {
  const result = runVerification({ includeDocker: false })

  assert.equal(result.status, 3)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'public-beta-docker-compose',
    status: 'blocked_tooling_incompatible',
    skippedSilently: false,
    reason: 'docker_cli_unavailable',
    stages: [
      { stage: 'daemon', status: 'blocked_tooling_incompatible', reason: 'docker_cli_unavailable' },
    ],
  })
})

test('unavailable Docker daemon is not reported as a test failure or pass', () => {
  const result = runVerification({ daemonStatus: 2 })

  assert.equal(result.status, 2)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'public-beta-docker-compose',
    status: 'not_run_environment_unavailable',
    skippedSilently: false,
    reason: 'docker_daemon_unavailable',
    stages: [
      { stage: 'daemon', status: 'not_run_environment_unavailable', reason: 'docker_daemon_unavailable' },
    ],
  })
})

test('missing Compose tooling reports an incompatible blocker after daemon success', () => {
  const result = runVerification({ composeStatus: 2 })

  assert.equal(result.status, 3)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'public-beta-docker-compose',
    status: 'blocked_tooling_incompatible',
    skippedSilently: false,
    reason: 'compose_unavailable',
    stages: [
      DAEMON_PASSED,
      { stage: 'compose_tooling', status: 'blocked_tooling_incompatible', reason: 'compose_unavailable' },
    ],
  })
})

test('complete Docker smoke reports every stage as passed', () => {
  const result = runVerification()

  assert.equal(result.status, 0)
  assert.deepEqual(parseResult(result), {
    schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
    suite: 'public-beta-docker-compose',
    status: 'passed',
    skippedSilently: false,
    reason: 'test_suite_completed',
    stages: [
      DAEMON_PASSED,
      COMPOSE_PASSED,
      passedStage('config', 'compose_config_valid'),
      passedStage('image_build', 'image_build_completed'),
      passedStage('startup', 'startup_completed'),
      passedStage('http_liveness', 'http_liveness_confirmed'),
      passedStage('postgres_readiness', 'postgres_readiness_confirmed'),
      passedStage('resource_mutation', 'resource_mutation_completed'),
      passedStage('cleanup', 'cleanup_completed'),
    ],
  })
})

for (const sample of [
  {
    name: 'config',
    stdout: 'public_beta_cleanup_pass\n',
    reason: 'compose_config_failed',
    preceding: [],
  },
  {
    name: 'image_build',
    stdout: 'public_beta_compose_config_pass\npublic_beta_cleanup_pass\n',
    reason: 'image_build_failed',
    preceding: [passedStage('config', 'compose_config_valid')],
  },
  {
    name: 'startup',
    stdout: 'public_beta_compose_config_pass\npublic_beta_image_build_pass\npublic_beta_cleanup_pass\n',
    reason: 'startup_failed',
    preceding: [
      passedStage('config', 'compose_config_valid'),
      passedStage('image_build', 'image_build_completed'),
    ],
  },
  {
    name: 'http_liveness',
    stdout: 'public_beta_compose_config_pass\npublic_beta_image_build_pass\npublic_beta_startup_pass\npublic_beta_cleanup_pass\n',
    reason: 'http_liveness_failed',
    preceding: [
      passedStage('config', 'compose_config_valid'),
      passedStage('image_build', 'image_build_completed'),
      passedStage('startup', 'startup_completed'),
    ],
  },
  {
    name: 'postgres_readiness',
    stdout: 'public_beta_compose_config_pass\npublic_beta_image_build_pass\npublic_beta_startup_pass\npublic_beta_http_liveness_pass\npublic_beta_cleanup_pass\n',
    reason: 'postgres_readiness_failed',
    preceding: [
      passedStage('config', 'compose_config_valid'),
      passedStage('image_build', 'image_build_completed'),
      passedStage('startup', 'startup_completed'),
      passedStage('http_liveness', 'http_liveness_confirmed'),
    ],
  },
  {
    name: 'resource_mutation',
    stdout: 'public_beta_compose_config_pass\npublic_beta_image_build_pass\npublic_beta_startup_pass\npublic_beta_http_liveness_pass\npublic_beta_postgres_readiness_pass\npublic_beta_cleanup_pass\n',
    reason: 'resource_mutation_failed',
    preceding: [
      passedStage('config', 'compose_config_valid'),
      passedStage('image_build', 'image_build_completed'),
      passedStage('startup', 'startup_completed'),
      passedStage('http_liveness', 'http_liveness_confirmed'),
      passedStage('postgres_readiness', 'postgres_readiness_confirmed'),
    ],
  },
]) {
  test(`${sample.name} failure is identified without hiding successful cleanup`, () => {
    const result = runVerification({ smokeStatus: 9, smokeStdout: sample.stdout })

    assert.equal(result.status, 1)
    assert.deepEqual(parseResult(result), {
      schemaVersion: 'noticepilot.environmentDependentVerification.v0.1',
      suite: 'public-beta-docker-compose',
      status: 'failed',
      skippedSilently: false,
      reason: sample.reason,
      stages: [
        DAEMON_PASSED,
        COMPOSE_PASSED,
        ...sample.preceding,
        { stage: sample.name, status: 'failed', reason: sample.reason },
        passedStage('cleanup', 'cleanup_completed'),
      ],
    })
  })
}

test('cleanup failure is authoritative after all primary Docker stages pass', () => {
  const stdout = SUCCESS_MARKERS.replace('public_beta_cleanup_pass\n', '')
  const result = runVerification({ smokeStatus: 7, smokeStdout: stdout })

  assert.equal(result.status, 1)
  const parsed = parseResult(result)
  assert.equal(parsed.status, 'failed')
  assert.equal(parsed.reason, 'cleanup_failed')
  assert.deepEqual(parsed.stages.at(-1), {
    stage: 'cleanup',
    status: 'failed',
    reason: 'cleanup_failed',
  })
})

test('public package smoke command distinguishes an unavailable daemon', () => {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-docker-package-'))
  writeExecutable(join(temporaryDirectory, 'docker'), `#!/bin/sh
exit 2
`)

  try {
    const result = spawnSync('npm', ['run', '--silent', 'smoke:public-beta'], {
      cwd: repositoryRoot,
      encoding: 'utf8',
      env: {
        ...process.env,
        PATH: `${temporaryDirectory}:${process.env.PATH}`,
      },
    })

    assert.equal(result.status, 2)
    assert.equal(parseResult(result).status, 'not_run_environment_unavailable')
  } finally {
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
})
