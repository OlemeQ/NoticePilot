import { execFileSync } from 'node:child_process'

const project = process.env.PUBLIC_BETA_COMPOSE_PROJECT
const composeFile = 'docker-compose.public-beta.yml'
const command = process.env.PUBLIC_BETA_COMPOSE_COMMAND === 'docker-compose'
  ? { file: 'docker-compose', prefix: [] }
  : { file: 'docker', prefix: ['compose'] }

if (!/^[a-z0-9][a-z0-9_-]{5,62}$/.test(project ?? '')) {
  throw new Error('public beta smoke configuration is invalid')
}

function runCompose(arguments_, { capture = false } = {}) {
  try {
    return execFileSync(command.file, [
      ...command.prefix,
      '--project-name', project,
      '--file', composeFile,
      ...arguments_,
    ], {
      encoding: 'utf8',
      stdio: capture ? ['ignore', 'pipe', 'ignore'] : 'ignore',
      timeout: 45_000,
      maxBuffer: 64 * 1024,
    })
  } catch {
    throw new Error('public beta smoke command failed')
  }
}

function reportFailureDiagnostics() {
  if (process.env.PUBLIC_BETA_SMOKE_DIAGNOSTICS !== 'true') return

  let appState = 'unavailable'
  let bootstrapFailure = 'none'
  try {
    const containerId = runCompose(['ps', '--quiet', 'app'], { capture: true }).trim()
    if (/^[0-9a-f]{12,64}$/.test(containerId)) {
      const output = execFileSync('docker', [
        'inspect',
        '--format',
        '{{.State.Status}}|{{.State.ExitCode}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}',
        containerId,
      ], {
        encoding: 'utf8',
        stdio: ['ignore', 'pipe', 'ignore'],
        timeout: 5_000,
        maxBuffer: 4 * 1024,
      }).trim()
      if (/^[a-z]+\|[0-9]+\|[a-z]+$/.test(output)) appState = output
    }
    const logs = runCompose(['logs', '--no-color', '--tail', '80', 'app'], { capture: true })
    const failures = [...logs.matchAll(/public_academic_beta_bootstrap_failed:([a-z_]+)/g)]
    if (failures.length > 0) bootstrapFailure = failures.at(-1)[1]
  } catch {
    // Diagnostics are best-effort and must never replace the original failure.
  }
  process.stderr.write(`public beta smoke diagnostic:app=${appState};bootstrap=${bootstrapFailure}\n`)
}

function requireCondition(condition) {
  if (!condition) throw new Error('public beta smoke assertion failed')
}

function sleep(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds))
}

async function fetchBounded(url, options = {}) {
  try {
    return await fetch(url, { ...options, signal: AbortSignal.timeout(3_000) })
  } catch {
    throw new Error('public beta smoke request failed')
  }
}

function publicBaseUrl() {
  const output = runCompose(['port', 'app', '8080'], { capture: true }).trim()
  requireCondition(/^127\.0\.0\.1:[1-9][0-9]{0,4}$/.test(output))
  const port = Number(output.slice('127.0.0.1:'.length))
  requireCondition(Number.isInteger(port) && port <= 65535)
  return `http://127.0.0.1:${port}`
}

async function waitForPublicHealth(baseUrl) {
  for (let attempt = 0; attempt < 60; attempt += 1) {
    try {
      const response = await fetchBounded(`${baseUrl}/api/health`)
      if (response.status === 200) return
    } catch {
      // The Caddy listener can be unavailable while the container starts.
    }
    await sleep(500)
  }
  throw new Error('public beta smoke health check failed')
}

function databaseCounts() {
  const output = runCompose([
    'exec', '-T', 'postgres', 'psql', '-U', 'noticepilot', '-d', 'noticepilot', '-tAc',
    'SELECT (SELECT count(*) FROM noticepilot.subscription_feed), (SELECT count(*) FROM noticepilot.academic_direct_feed_registration);',
  ], { capture: true }).trim()
  const values = output.split('|').map((value) => Number(value.trim()))
  requireCondition(values.length === 2 && values.every((value) => Number.isSafeInteger(value) && value >= 0))
  return values
}

function requireDatabaseCounts(expected) {
  const actual = databaseCounts()
  requireCondition(actual.length === expected.length && actual.every((value, index) => value === expected[index]))
}

async function requireNotFound(baseUrl, path, options) {
  const response = await fetchBounded(`${baseUrl}${path}`, options)
  requireCondition(response.status === 404)
}

async function phaseA(baseUrl) {
  await waitForPublicHealth(baseUrl)
  requireCondition(runCompose(['exec', '-T', 'app', 'id', '-u'], { capture: true }).trim().match(/^[1-9][0-9]*$/))
  const root = await fetchBounded(`${baseUrl}/`)
  requireCondition(root.status === 200)
  const html = await root.text()
  const assetMatch = /(?:src|href)="(\/assets\/[^"?]+\.js)"/.exec(html)
  requireCondition(assetMatch !== null)
  const asset = await fetchBounded(`${baseUrl}${assetMatch[1]}`)
  requireCondition(asset.status === 200)
  requireCondition((await asset.text()).includes('Public Beta'))
  requireCondition((await fetchBounded(`${baseUrl}/api/health`)).status === 200)
}

async function phaseB(baseUrl) {
  await requireNotFound(baseUrl, '/api/subscription-feeds/academic', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: '{}',
  })
  requireDatabaseCounts([0, 0])
}

async function phaseC(baseUrl) {
  await requireNotFound(baseUrl, '/api/internal/academic-events/readiness')
  await requireNotFound(baseUrl, '/api/internal/academic-events/activate', { method: 'POST' })
  await requireNotFound(baseUrl, '/api/subscription-feeds/academic')
  await requireNotFound(baseUrl, '/api/subscription-feeds/academic?retry=1', { method: 'POST' })
  await requireNotFound(baseUrl, '/api/subscription-feeds/academic/', { method: 'POST' })
  await requireNotFound(baseUrl, '/calendar/postgres/not-a-valid-token.ics')
  await requireNotFound(baseUrl, '/calendar/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA.ics')
}

async function phaseD() {
  smokePhase = 'persistence_restart_command'
  runCompose(['restart', 'app'])
  smokePhase = 'persistence_restart_health'
  const restartedBaseUrl = publicBaseUrl()
  await waitForPublicHealth(restartedBaseUrl)
  await requireNotFound(restartedBaseUrl, '/api/subscription-feeds/academic', { method: 'POST' })
}

async function phaseE() {
  requireDatabaseCounts([0, 0])
  smokePhase = 'write_boundary_restart_command'
  runCompose(['restart', 'app'])
  smokePhase = 'write_boundary_restart_health'
  const restartedBaseUrl = publicBaseUrl()
  await waitForPublicHealth(restartedBaseUrl)
  await requireNotFound(restartedBaseUrl, '/api/subscription-feeds/academic', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: '{}',
  })
  smokePhase = 'write_boundary_database_counts'
  requireDatabaseCounts([0, 0])
}

let smokePhase = 'startup'

async function main() {
  const baseUrl = publicBaseUrl()
  await phaseA(baseUrl)
  smokePhase = 'public_provisioning_boundary'
  await phaseB(baseUrl)
  process.stdout.write('public_beta_setup_pass\n')
  smokePhase = 'public_boundary'
  await phaseC(baseUrl)
  smokePhase = 'persistence_restart'
  await phaseD()
  process.stdout.write('public_beta_restart_pass\n')
  smokePhase = 'write_boundary'
  await phaseE()
  process.stdout.write('public_beta_write_boundary_pass\n')
}

try {
  await main()
} catch (error) {
  process.stderr.write(`public beta smoke failed:${smokePhase}\n`)
  reportFailureDiagnostics()
  process.exitCode = 1
}
