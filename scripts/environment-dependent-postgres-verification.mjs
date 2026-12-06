import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import {
  ENVIRONMENT_DEPENDENT_EXIT_CODES,
  createEnvironmentDependentResult,
  createEnvironmentDependentSchema,
} from './environment-dependent-verification-contract.mjs'

const SUITES = {
  'academic-postgres': {
    databaseUrlEnvironmentVariable: 'NOTICEPILOT_ACADEMIC_DATABASE_URL',
    requiredEnvironment: [['NOTICEPILOT_TEST_POSTGRES', 'true']],
    rawScript: 'test:academic-postgres:raw',
  },
  'general-notice-s2-postgres': {
    databaseUrlEnvironmentVariable: 'NOTICEPILOT_GENERAL_NOTICE_DATABASE_URL',
    requiredEnvironment: [],
    rawScript: 'test:general-notice-s2:raw',
  },
}

const POSTGRES_PREFLIGHT = String.raw`
import os
import sys

try:
    import psycopg
except ImportError:
    raise SystemExit(3)

try:
    with psycopg.connect(os.environ[sys.argv[1]], connect_timeout=3) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SHOW server_version_num")
            server_version_num = int(cursor.fetchone()[0])
except Exception:
    raise SystemExit(2)

if server_version_num // 10000 != 17:
    raise SystemExit(4)
`

const repositoryRoot = fileURLToPath(new URL('../', import.meta.url))

function writeJson(value) {
  process.stdout.write(`${JSON.stringify(value)}\n`)
}

function finish(suite, status, reason) {
  writeJson(createEnvironmentDependentResult(suite, status, reason))
  process.exitCode = ENVIRONMENT_DEPENDENT_EXIT_CODES[status]
}

function requiredEnvironmentIsPresent(configuration) {
  const databaseUrl = process.env[configuration.databaseUrlEnvironmentVariable]
  if (typeof databaseUrl !== 'string' || databaseUrl.length === 0) return false

  return configuration.requiredEnvironment.every(
    ([name, expected]) => process.env[name] === expected,
  )
}

function preflightPostgres(configuration) {
  return spawnSync(
    'python3',
    ['-B', '-c', POSTGRES_PREFLIGHT, configuration.databaseUrlEnvironmentVariable],
    {
      cwd: repositoryRoot,
      env: process.env,
      stdio: 'ignore',
      timeout: 5_000,
    },
  )
}

function runRawSuite(configuration) {
  return spawnSync('npm', ['run', configuration.rawScript], {
    cwd: repositoryRoot,
    env: process.env,
    stdio: 'inherit',
  })
}

function main() {
  const suite = process.argv[2]
  if (suite === '--schema') {
    writeJson(createEnvironmentDependentSchema())
    return
  }

  const configuration = SUITES[suite]
  if (!configuration) {
    process.stderr.write('environment-dependent verification suite is invalid\n')
    process.exitCode = 64
    return
  }

  if (!requiredEnvironmentIsPresent(configuration)) {
    finish(suite, 'not_run_environment_unavailable', 'required_environment_missing')
    return
  }

  const preflight = preflightPostgres(configuration)
  if (preflight.error?.code === 'ENOENT') {
    finish(suite, 'blocked_tooling_incompatible', 'python_unavailable')
    return
  }
  if (preflight.error?.code === 'ETIMEDOUT' || preflight.status === 2) {
    finish(suite, 'not_run_environment_unavailable', 'postgres_unavailable')
    return
  }
  if (preflight.status === 3) {
    finish(suite, 'blocked_tooling_incompatible', 'python_postgres_driver_unavailable')
    return
  }
  if (preflight.status === 4) {
    finish(suite, 'blocked_tooling_incompatible', 'postgres_version_incompatible')
    return
  }
  if (preflight.status !== 0) {
    finish(suite, 'failed', 'postgres_preflight_failed')
    return
  }

  const testRun = runRawSuite(configuration)
  if (testRun.error?.code === 'ENOENT') {
    finish(suite, 'blocked_tooling_incompatible', 'npm_unavailable')
    return
  }
  if (testRun.status !== 0) {
    finish(suite, 'failed', 'test_suite_failed')
    return
  }

  finish(suite, 'passed', 'test_suite_completed')
}

main()
