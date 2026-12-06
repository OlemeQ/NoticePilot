import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import {
  ENVIRONMENT_DEPENDENT_EXIT_CODES,
  createEnvironmentDependentResult,
  createEnvironmentDependentSchema,
} from './environment-dependent-verification-contract.mjs'

const SUITE = 'public-beta-docker-compose'
const repositoryRoot = fileURLToPath(new URL('../', import.meta.url))
const smokeRunnerPath = fileURLToPath(
  new URL('./run-public-beta-smoke.sh', import.meta.url),
)

const PRIMARY_STAGES = [
  {
    stage: 'config',
    marker: 'public_beta_compose_config_pass',
    passedReason: 'compose_config_valid',
    failedReason: 'compose_config_failed',
  },
  {
    stage: 'image_build',
    marker: 'public_beta_image_build_pass',
    passedReason: 'image_build_completed',
    failedReason: 'image_build_failed',
  },
  {
    stage: 'startup',
    marker: 'public_beta_startup_pass',
    passedReason: 'startup_completed',
    failedReason: 'startup_failed',
  },
  {
    stage: 'http_liveness',
    marker: 'public_beta_http_liveness_pass',
    passedReason: 'http_liveness_confirmed',
    failedReason: 'http_liveness_failed',
  },
  {
    stage: 'postgres_readiness',
    marker: 'public_beta_postgres_readiness_pass',
    passedReason: 'postgres_readiness_confirmed',
    failedReason: 'postgres_readiness_failed',
  },
  {
    stage: 'resource_mutation',
    marker: 'public_beta_resource_mutation_pass',
    passedReason: 'resource_mutation_completed',
    failedReason: 'resource_mutation_failed',
  },
]

function writeJson(value) {
  process.stdout.write(`${JSON.stringify(value)}\n`)
}

function stage(stageName, status, reason) {
  return { stage: stageName, status, reason }
}

function finish(status, reason, stages) {
  writeJson({
    ...createEnvironmentDependentResult(SUITE, status, reason),
    stages,
  })
  process.exitCode = ENVIRONMENT_DEPENDENT_EXIT_CODES[status]
}

function probeDockerDaemon() {
  return spawnSync('docker', ['version', '--format', '{{.Server.Version}}'], {
    cwd: repositoryRoot,
    stdio: 'ignore',
    timeout: 5_000,
  })
}

function probeCompose() {
  const plugin = spawnSync('docker', ['compose', 'version', '--short'], {
    cwd: repositoryRoot,
    stdio: 'ignore',
    timeout: 5_000,
  })
  if (plugin.status === 0) return true

  const legacy = spawnSync('docker-compose', ['version', '--short'], {
    cwd: repositoryRoot,
    stdio: 'ignore',
    timeout: 5_000,
  })
  return legacy.status === 0
}

function runSmoke() {
  return spawnSync('bash', [smokeRunnerPath], {
    cwd: repositoryRoot,
    encoding: 'utf8',
    env: process.env,
    stdio: ['ignore', 'pipe', 'pipe'],
    timeout: 600_000,
    maxBuffer: 256 * 1024,
  })
}

function analyzeSmoke(smoke, stages) {
  let primaryFailure = null

  for (const definition of PRIMARY_STAGES) {
    if (smoke.stdout.includes(definition.marker)) {
      stages.push(stage(definition.stage, 'passed', definition.passedReason))
      continue
    }
    primaryFailure = definition.failedReason
    stages.push(stage(definition.stage, 'failed', definition.failedReason))
    break
  }

  const cleanupPassed = smoke.stdout.includes('public_beta_cleanup_pass')
  stages.push(
    cleanupPassed
      ? stage('cleanup', 'passed', 'cleanup_completed')
      : stage('cleanup', 'failed', 'cleanup_failed'),
  )

  if (primaryFailure !== null) {
    finish('failed', primaryFailure, stages)
    return
  }
  if (!cleanupPassed) {
    finish('failed', 'cleanup_failed', stages)
    return
  }
  if (smoke.status !== 0 || !smoke.stdout.includes('public_beta_smoke_pass')) {
    finish('failed', 'smoke_process_failed', stages)
    return
  }

  finish('passed', 'test_suite_completed', stages)
}

function main() {
  if (process.argv[2] === '--schema') {
    writeJson(createEnvironmentDependentSchema())
    return
  }

  const stages = []
  const daemon = probeDockerDaemon()
  if (daemon.error?.code === 'ENOENT') {
    stages.push(stage('daemon', 'blocked_tooling_incompatible', 'docker_cli_unavailable'))
    finish('blocked_tooling_incompatible', 'docker_cli_unavailable', stages)
    return
  }
  if (daemon.status !== 0) {
    stages.push(stage('daemon', 'not_run_environment_unavailable', 'docker_daemon_unavailable'))
    finish('not_run_environment_unavailable', 'docker_daemon_unavailable', stages)
    return
  }
  stages.push(stage('daemon', 'passed', 'docker_daemon_available'))

  if (!probeCompose()) {
    stages.push(stage('compose_tooling', 'blocked_tooling_incompatible', 'compose_unavailable'))
    finish('blocked_tooling_incompatible', 'compose_unavailable', stages)
    return
  }
  stages.push(stage('compose_tooling', 'passed', 'compose_available'))

  const smoke = runSmoke()
  if (smoke.error?.code === 'ENOENT') {
    stages.push(stage('config', 'blocked_tooling_incompatible', 'bash_unavailable'))
    finish('blocked_tooling_incompatible', 'bash_unavailable', stages)
    return
  }
  analyzeSmoke(smoke, stages)
}

main()
