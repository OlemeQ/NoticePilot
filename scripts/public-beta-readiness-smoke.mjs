import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const project = process.env.PUBLIC_BETA_COMPOSE_PROJECT
const repositoryRoot = fileURLToPath(new URL('../', import.meta.url))
const composeFile = 'docker-compose.public-beta.yml'
const command = process.env.PUBLIC_BETA_COMPOSE_COMMAND === 'docker-compose'
  ? { file: 'docker-compose', prefix: [] }
  : { file: 'docker', prefix: ['compose'] }
const postgresReadinessQuery = [
  "SELECT current_setting('server_version_num')::integer / 10000,",
  "to_regclass('noticepilot.subscription_feed') IS NOT NULL,",
  "to_regclass('noticepilot.academic_direct_feed_registration') IS NOT NULL;",
].join(' ')

if (!/^[a-z0-9][a-z0-9_-]{5,62}$/.test(project ?? '')) {
  throw new Error('public beta readiness smoke configuration is invalid')
}

function runCompose(arguments_, { capture = false } = {}) {
  try {
    return execFileSync(command.file, [
      ...command.prefix,
      '--project-name', project,
      '--file', composeFile,
      ...arguments_,
    ], {
      cwd: repositoryRoot,
      encoding: 'utf8',
      stdio: capture ? ['ignore', 'pipe', 'ignore'] : 'ignore',
      timeout: 5_000,
      maxBuffer: 16 * 1024,
    })
  } catch {
    throw new Error('public beta readiness command failed')
  }
}

function requireCondition(condition) {
  if (!condition) throw new Error('public beta readiness assertion failed')
}

function publicBaseUrl() {
  const output = runCompose(['port', 'app', '8080'], { capture: true }).trim()
  requireCondition(/^127\.0\.0\.1:[1-9][0-9]{0,4}$/.test(output))
  const port = Number(output.slice('127.0.0.1:'.length))
  requireCondition(Number.isInteger(port) && port <= 65535)
  return `http://127.0.0.1:${port}`
}

function sleep(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds))
}

function isExactHealth(body) {
  if (body === null || typeof body !== 'object' || Array.isArray(body)) return false
  const keys = Object.keys(body)
  return keys.length === 2 &&
    keys.includes('status') &&
    keys.includes('service') &&
    body.status === 'ok' &&
    body.service === 'noticepilot-analyze-api'
}

async function waitForHttpLiveness(baseUrl) {
  for (let attempt = 0; attempt < 60; attempt += 1) {
    try {
      const response = await fetch(`${baseUrl}/api/health`, {
        headers: { accept: 'application/json' },
        signal: AbortSignal.timeout(1_000),
      })
      if (response.status === 200 && isExactHealth(await response.json())) return
    } catch {
      // The public listener can be unavailable or incomplete during startup.
    }
    await sleep(500)
  }
  throw new Error('public beta HTTP liveness failed')
}

function requirePostgresReadiness() {
  const output = runCompose([
    'exec', '-T', 'postgres',
    'env', 'PGOPTIONS=-c statement_timeout=3000 -c default_transaction_read_only=on',
    'psql', '-U', 'noticepilot', '-d', 'noticepilot', '-v', 'ON_ERROR_STOP=1', '-tAc',
    postgresReadinessQuery,
  ], { capture: true }).trim()
  requireCondition(output === '17|t|t')
}

let readinessPhase = 'http_liveness'

try {
  const baseUrl = publicBaseUrl()
  await waitForHttpLiveness(baseUrl)
  process.stdout.write('public_beta_http_liveness_pass\n')
  readinessPhase = 'postgres_readiness'
  requirePostgresReadiness()
  process.stdout.write('public_beta_postgres_readiness_pass\n')
} catch {
  process.stderr.write(`public beta readiness smoke failed:${readinessPhase}\n`)
  process.exitCode = 1
}
