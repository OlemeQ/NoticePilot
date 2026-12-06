import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const exitPolicyPath = fileURLToPath(new URL('./public-beta-smoke-exit-policy.sh', import.meta.url))
const nodeSmokePath = fileURLToPath(new URL('./public-beta-smoke.mjs', import.meta.url))
const smokeRunnerPath = fileURLToPath(new URL('./run-public-beta-smoke.sh', import.meta.url))

function runExitPolicy(primaryStatus, cleanupStatus) {
  return spawnSync('bash', [exitPolicyPath, String(primaryStatus), String(cleanupStatus)], {
    encoding: 'utf8',
  })
}

function writeExecutable(path, source) {
  writeFileSync(path, source)
  chmodSync(path, 0o755)
}

function runSmokeRunner({
  primaryStatus,
  cleanupStatus,
  configStatus = 0,
  buildStatus = 0,
  startupStatus = 0,
  readinessStatus = 0,
  readinessStdout = 'public_beta_http_liveness_pass\npublic_beta_postgres_readiness_pass\n',
  remainingResources = '',
  remainingImages = '',
  privateFileRemovalStatus = 0,
  runtimeDirectoryRemovalStatus = 0,
}) {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-public-beta-cleanup-policy-'))
  const fakeDockerPath = join(temporaryDirectory, 'docker')
  const fakeNodePath = join(temporaryDirectory, 'node')
  const fakeRmPath = join(temporaryDirectory, 'rm')
  const fakeRmdirPath = join(temporaryDirectory, 'rmdir')

  writeExecutable(fakeDockerPath, `#!/usr/bin/env bash
set -euo pipefail
arguments=" $* "
if [[ "\${1:-}" == 'compose' && "\${2:-}" == 'version' ]]; then exit 0; fi
if [[ "$arguments" == *' config --quiet '* ]]; then exit "\${NP_FAKE_CONFIG_STATUS}"; fi
if [[ "$arguments" == *' build '* ]]; then exit "\${NP_FAKE_BUILD_STATUS}"; fi
if [[ "$arguments" == *' up --detach --no-build '* ]]; then exit "\${NP_FAKE_STARTUP_STATUS}"; fi
if [[ "$arguments" == *' down '* ]]; then exit "\${NP_FAKE_CLEANUP_STATUS}"; fi
if [[ "\${1:-}" == 'image' ]]; then
  printf '%s' "\${NP_FAKE_REMAINING_IMAGES}"
  exit 0
fi
if [[ "\${1:-}" == 'ps' || "\${1:-}" == 'volume' || "\${1:-}" == 'network' ]]; then
  printf '%s' "\${NP_FAKE_REMAINING_RESOURCES}"
  exit 0
fi
exit 0
`)
  writeExecutable(fakeNodePath, `#!/usr/bin/env bash
set -euo pipefail
if [[ "\${1:-}" == 'scripts/public-beta-smoke.mjs' ]]; then
  printf '%s\\n' public_beta_setup_pass public_beta_restart_pass public_beta_write_boundary_pass
  exit "\${NP_FAKE_PRIMARY_STATUS}"
fi
if [[ "\${1:-}" == 'scripts/public-beta-readiness-smoke.mjs' ]]; then
  printf '%s' "\${NP_FAKE_READINESS_STDOUT}"
  exit "\${NP_FAKE_READINESS_STATUS}"
fi
exec "\${NP_REAL_NODE}" "$@"
`)
  writeExecutable(fakeRmPath, `#!/usr/bin/env bash
set -euo pipefail
if [[ "\${NP_FAKE_PRIVATE_FILE_REMOVAL_STATUS}" -ne 0 ]]; then
  exit "\${NP_FAKE_PRIVATE_FILE_REMOVAL_STATUS}"
fi
exec /bin/rm "$@"
`)
  writeExecutable(fakeRmdirPath, `#!/usr/bin/env bash
set -euo pipefail
if [[ "\${NP_FAKE_RUNTIME_DIRECTORY_REMOVAL_STATUS}" -ne 0 ]]; then
  exit "\${NP_FAKE_RUNTIME_DIRECTORY_REMOVAL_STATUS}"
fi
exec /bin/rmdir "$@"
`)

  try {
    return spawnSync('bash', [smokeRunnerPath], {
      cwd: fileURLToPath(new URL('../', import.meta.url)),
      encoding: 'utf8',
      env: {
        ...process.env,
        PATH: `${temporaryDirectory}:${process.env.PATH}`,
        NP_REAL_NODE: process.execPath,
        NP_FAKE_PRIMARY_STATUS: String(primaryStatus),
        NP_FAKE_CLEANUP_STATUS: String(cleanupStatus),
        NP_FAKE_CONFIG_STATUS: String(configStatus),
        NP_FAKE_BUILD_STATUS: String(buildStatus),
        NP_FAKE_STARTUP_STATUS: String(startupStatus),
        NP_FAKE_READINESS_STATUS: String(readinessStatus),
        NP_FAKE_READINESS_STDOUT: readinessStdout,
        NP_FAKE_REMAINING_RESOURCES: remainingResources,
        NP_FAKE_REMAINING_IMAGES: remainingImages,
        NP_FAKE_PRIVATE_FILE_REMOVAL_STATUS: String(privateFileRemovalStatus),
        NP_FAKE_RUNTIME_DIRECTORY_REMOVAL_STATUS: String(runtimeDirectoryRemovalStatus),
      },
    })
  } finally {
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
}

test('cleanup exit policy makes cleanup failure authoritative after a passing primary smoke', () => {
  const result = runExitPolicy(0, 7)

  assert.equal(result.status, 7)
})

test('cleanup exit policy preserves the primary smoke failure when cleanup also fails', () => {
  const result = runExitPolicy(9, 7)

  assert.equal(result.status, 9)
})

test('cleanup exit policy returns success only when both primary smoke and cleanup pass', () => {
  const result = runExitPolicy(0, 0)

  assert.equal(result.status, 0)
})

test('cleanup exit policy preserves the primary smoke failure when cleanup passes', () => {
  const result = runExitPolicy(9, 0)

  assert.equal(result.status, 9)
})

test('cleanup exit policy rejects invalid status input', () => {
  const result = runExitPolicy('invalid', 0)

  assert.equal(result.status, 64)
})

test('shell runner makes a cleanup failure authoritative and withholds final pass output', () => {
  const result = runSmokeRunner({
    primaryStatus: 0,
    cleanupStatus: 7,
    privateFileRemovalStatus: 6,
  })

  assert.equal(result.status, 7)
  assert.doesNotMatch(result.stdout, /public_beta_smoke_pass/)
  assert.equal(result.stderr, 'public_beta_smoke_cleanup_failed\n')
})

test('shell runner prints final pass only after a successful cleanup', () => {
  const result = runSmokeRunner({ primaryStatus: 0, cleanupStatus: 0 })

  assert.equal(result.status, 0)
  assert.equal(result.stdout, [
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
    '',
  ].join('\n'))
  assert.equal(result.stderr, '')
})

for (const sample of [
  {
    name: 'HTTP liveness',
    readinessStatus: 21,
    readinessStdout: '',
    expectedStatus: 21,
    expectedStdout: 'public_beta_compose_config_pass\npublic_beta_image_build_pass\npublic_beta_startup_pass\npublic_beta_cleanup_pass\n',
  },
  {
    name: 'PostgreSQL readiness',
    readinessStatus: 22,
    readinessStdout: 'public_beta_http_liveness_pass\n',
    expectedStatus: 22,
    expectedStdout: 'public_beta_compose_config_pass\npublic_beta_image_build_pass\npublic_beta_startup_pass\npublic_beta_http_liveness_pass\npublic_beta_cleanup_pass\n',
  },
]) {
  test(`shell runner stops after ${sample.name} failure and still cleans up`, () => {
    const result = runSmokeRunner({
      primaryStatus: 0,
      cleanupStatus: 0,
      readinessStatus: sample.readinessStatus,
      readinessStdout: sample.readinessStdout,
    })

    assert.equal(result.status, sample.expectedStatus)
    assert.equal(result.stdout, sample.expectedStdout)
    assert.equal(result.stderr, '')
  })
}

for (const sample of [
  {
    name: 'config',
    override: { configStatus: 11 },
    expectedStatus: 11,
    expectedStdout: 'public_beta_cleanup_pass\n',
  },
  {
    name: 'image build',
    override: { buildStatus: 12 },
    expectedStatus: 12,
    expectedStdout: 'public_beta_compose_config_pass\npublic_beta_cleanup_pass\n',
  },
  {
    name: 'startup',
    override: { startupStatus: 13 },
    expectedStatus: 13,
    expectedStdout: 'public_beta_compose_config_pass\npublic_beta_image_build_pass\npublic_beta_cleanup_pass\n',
  },
]) {
  test(`shell runner stops after ${sample.name} failure and still cleans up`, () => {
    const result = runSmokeRunner({
      primaryStatus: 0,
      cleanupStatus: 0,
      ...sample.override,
    })

    assert.equal(result.status, sample.expectedStatus)
    assert.equal(result.stdout, sample.expectedStdout)
    assert.equal(result.stderr, '')
  })
}

test('shell runner preserves a primary failure and still reports a cleanup failure', () => {
  const result = runSmokeRunner({ primaryStatus: 9, cleanupStatus: 7 })

  assert.equal(result.status, 9)
  assert.doesNotMatch(result.stdout, /public_beta_smoke_pass/)
  assert.equal(result.stderr, 'public_beta_smoke_cleanup_failed\n')
})

test('shell runner fails cleanup when Compose project resources remain', () => {
  const result = runSmokeRunner({ primaryStatus: 0, cleanupStatus: 0, remainingResources: 'resource-id\n' })

  assert.notEqual(result.status, 0)
  assert.doesNotMatch(result.stdout, /public_beta_smoke_pass/)
  assert.match(result.stderr, /public_beta_smoke_cleanup_failed/)
})

test('shell runner fails cleanup when a Compose project image remains', () => {
  const result = runSmokeRunner({
    primaryStatus: 0,
    cleanupStatus: 0,
    remainingImages: 'image-id\n',
  })

  assert.notEqual(result.status, 0)
  assert.doesNotMatch(result.stdout, /public_beta_cleanup_pass|public_beta_smoke_pass/)
  assert.match(result.stderr, /public_beta_smoke_cleanup_failed/)
})

test('shell runner makes private file removal failure authoritative', () => {
  const result = runSmokeRunner({
    primaryStatus: 0,
    cleanupStatus: 0,
    privateFileRemovalStatus: 6,
  })

  assert.equal(result.status, 6)
  assert.doesNotMatch(result.stdout, /public_beta_smoke_pass/)
  assert.equal(result.stderr, 'public_beta_smoke_cleanup_failed\n')
})

test('shell runner makes final runtime directory removal failure authoritative', () => {
  const result = runSmokeRunner({
    primaryStatus: 0,
    cleanupStatus: 0,
    runtimeDirectoryRemovalStatus: 8,
  })

  assert.equal(result.status, 8)
  assert.doesNotMatch(result.stdout, /public_beta_smoke_pass/)
  assert.equal(result.stderr, 'public_beta_smoke_cleanup_failed\n')
})

test('Node smoke does not own the final pass marker', () => {
  const nodeSmoke = readFileSync(nodeSmokePath, 'utf8')

  assert.doesNotMatch(nodeSmoke, /public_beta_smoke_pass/)
})

test('legacy Compose fallback stops before startup when the Docker CLI is unavailable', () => {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-public-beta-legacy-compose-'))
  const eventPath = join(temporaryDirectory, 'docker-compose-events.log')

  writeExecutable(join(temporaryDirectory, 'docker'), `#!/usr/bin/env bash
exit 1
`)
  writeExecutable(join(temporaryDirectory, 'docker-compose'), `#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "\${NP_FAKE_EVENT_PATH}"
exit 0
`)
  writeExecutable(join(temporaryDirectory, 'node'), `#!/usr/bin/env bash
set -euo pipefail
exec "\${NP_REAL_NODE}" "$@"
`)

  try {
    const result = spawnSync('bash', [smokeRunnerPath], {
      cwd: fileURLToPath(new URL('../', import.meta.url)),
      encoding: 'utf8',
      env: {
        ...process.env,
        PATH: `${temporaryDirectory}:/usr/bin:/bin`,
        NP_FAKE_EVENT_PATH: eventPath,
        NP_REAL_NODE: process.execPath,
      },
    })

    assert.equal(result.status, 1)
    assert.equal(existsSync(eventPath), false)
    assert.match(result.stderr, /public beta smoke setup failed/)
  } finally {
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
})

test('SIGTERM handler reports cleanup failure while preserving the signal exit status', () => {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-public-beta-signal-cleanup-'))

  writeExecutable(join(temporaryDirectory, 'docker'), `#!/usr/bin/env bash
set -euo pipefail
if [[ " $* " == *' down -v --rmi local --remove-orphans '* ]]; then exit 7; fi
if [[ "\${1:-}" == 'ps' || "\${1:-}" == 'volume' || "\${1:-}" == 'network' || "\${1:-}" == 'image' ]]; then exit 0; fi
exit 1
`)
  writeExecutable(join(temporaryDirectory, 'rm'), `#!/usr/bin/env bash
set -euo pipefail
exit 6
`)

  try {
    const result = spawnSync('bash', [
      '-c',
      'source "$1"; COMPOSE_COMMAND=docker; handle_signal TERM 143',
      'public-beta-signal-handler',
      smokeRunnerPath,
    ], {
      cwd: fileURLToPath(new URL('../', import.meta.url)),
      encoding: 'utf8',
      env: {
        ...process.env,
        PATH: `${temporaryDirectory}:${process.env.PATH}`,
      },
    })

    assert.equal(result.status, 143)
    assert.equal((result.stderr.match(/public_beta_smoke_cleanup_failed/g) ?? []).length, 1)
  } finally {
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
})
