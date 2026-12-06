import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import {
  ENVIRONMENT_DEPENDENT_EXIT_CODES,
  createEnvironmentDependentResult,
  createEnvironmentDependentSchema,
} from './environment-dependent-verification-contract.mjs'

const SUITE = 'public-beta-bash5'
const RAW_SCRIPT = 'test:public-beta-bash5:raw'
const repositoryRoot = fileURLToPath(new URL('../', import.meta.url))

function writeJson(value) {
  process.stdout.write(`${JSON.stringify(value)}\n`)
}

function finish(status, reason) {
  writeJson(createEnvironmentDependentResult(SUITE, status, reason))
  process.exitCode = ENVIRONMENT_DEPENDENT_EXIT_CODES[status]
}

function probeBashMajorVersion() {
  return spawnSync('bash', ['-c', 'printf "%s" "${BASH_VERSINFO[0]:-0}"'], {
    cwd: repositoryRoot,
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'ignore'],
    timeout: 5_000,
  })
}

function runRawSuite() {
  return spawnSync('npm', ['run', RAW_SCRIPT], {
    cwd: repositoryRoot,
    env: process.env,
    stdio: 'inherit',
  })
}

function main() {
  if (process.argv[2] === '--schema') {
    writeJson(createEnvironmentDependentSchema())
    return
  }

  const probe = probeBashMajorVersion()
  if (probe.error?.code === 'ENOENT') {
    finish('blocked_tooling_incompatible', 'bash_unavailable')
    return
  }
  if (probe.status !== 0 || !/^[0-9]+$/.test(probe.stdout)) {
    finish('failed', 'bash_version_probe_failed')
    return
  }
  if (Number(probe.stdout) < 5) {
    finish('blocked_tooling_incompatible', 'bash_5_unavailable')
    return
  }

  const testRun = runRawSuite()
  if (testRun.error?.code === 'ENOENT') {
    finish('blocked_tooling_incompatible', 'npm_unavailable')
    return
  }
  if (testRun.status !== 0) {
    finish('failed', 'test_suite_failed')
    return
  }

  finish('passed', 'test_suite_completed')
}

main()
