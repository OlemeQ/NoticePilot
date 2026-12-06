import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const readinessSmokePath = fileURLToPath(
  new URL('./public-beta-readiness-smoke.mjs', import.meta.url),
)
const repositoryRoot = fileURLToPath(new URL('../', import.meta.url))
const readinessQuery = [
  "SELECT current_setting('server_version_num')::integer / 10000,",
  "to_regclass('noticepilot.subscription_feed') IS NOT NULL,",
  "to_regclass('noticepilot.academic_direct_feed_registration') IS NOT NULL;",
].join(' ')

function writeExecutable(path, source) {
  writeFileSync(path, source)
  chmodSync(path, 0o755)
}

async function closeServer(server) {
  await new Promise((resolve, reject) => {
    server.close((error) => error ? reject(error) : resolve())
  })
}

async function runReadinessSmoke({
  healthBodies = [{ status: 'ok', service: 'noticepilot-analyze-api' }],
  postgresStatus = 0,
  postgresOutput = '17|t|t\n',
} = {}) {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-public-beta-readiness-'))
  let healthRequests = 0
  const server = createServer((_request, response) => {
    const body = healthBodies[Math.min(healthRequests, healthBodies.length - 1)]
    healthRequests += 1
    response.writeHead(200, { 'content-type': 'application/json' })
    response.end(JSON.stringify(body))
  })
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const address = server.address()
  assert.ok(address && typeof address === 'object')

  writeExecutable(join(temporaryDirectory, 'docker'), `#!/usr/bin/env bash
set -euo pipefail
arguments=" $* "
if [[ "$arguments" == *' port app 8080 '* ]]; then
  printf '127.0.0.1:%s\\n' "$NP_FAKE_PUBLIC_PORT"
  exit 0
fi
if [[ "$arguments" == *' exec -T postgres env PGOPTIONS=-c statement_timeout=3000 -c default_transaction_read_only=on psql -U noticepilot -d noticepilot -v ON_ERROR_STOP=1 -tAc '* ]]; then
  if [[ "\${!#}" != "$NP_EXPECTED_READINESS_QUERY" ]]; then exit 67; fi
  printf '%s' "$NP_FAKE_POSTGRES_OUTPUT"
  exit "$NP_FAKE_POSTGRES_STATUS"
fi
exit 65
`)

  try {
    const child = spawn(process.execPath, [readinessSmokePath], {
      cwd: repositoryRoot,
      env: {
        ...process.env,
        PATH: `${temporaryDirectory}:${process.env.PATH}`,
        PUBLIC_BETA_COMPOSE_COMMAND: 'docker',
        PUBLIC_BETA_COMPOSE_PROJECT: 'npbeta_test',
        NP_FAKE_PUBLIC_PORT: String(address.port),
        NP_EXPECTED_READINESS_QUERY: readinessQuery,
        NP_FAKE_POSTGRES_OUTPUT: postgresOutput,
        NP_FAKE_POSTGRES_STATUS: String(postgresStatus),
        NOTICEPILOT_ACADEMIC_DATABASE_URL: 'postgresql://user:secret@db/noticepilot',
      },
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    let stdout = ''
    let stderr = ''
    child.stdout.on('data', (chunk) => { stdout += chunk })
    child.stderr.on('data', (chunk) => { stderr += chunk })
    const status = await new Promise((resolve, reject) => {
      child.once('error', reject)
      child.once('exit', (code) => resolve(code))
    })
    return { status, stdout, stderr, healthRequests }
  } finally {
    await closeServer(server)
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
}

test('readiness smoke reports exact HTTP liveness before read-only PostgreSQL readiness', async () => {
  const result = await runReadinessSmoke()

  assert.equal(result.status, 0)
  assert.equal(result.stdout, 'public_beta_http_liveness_pass\npublic_beta_postgres_readiness_pass\n')
  assert.equal(result.stderr, '')
  assert.equal(result.healthRequests, 1)
})

test('readiness smoke does not accept a status-only health lookalike', async () => {
  const result = await runReadinessSmoke({
    healthBodies: [
      { status: 'ok', service: 'wrong-service' },
      { status: 'ok', service: 'noticepilot-analyze-api' },
    ],
  })

  assert.equal(result.status, 0)
  assert.equal(result.healthRequests, 2)
  assert.equal(result.stdout, 'public_beta_http_liveness_pass\npublic_beta_postgres_readiness_pass\n')
})

test('PostgreSQL readiness failure preserves liveness evidence without disclosing credentials', async () => {
  const result = await runReadinessSmoke({ postgresStatus: 9 })

  assert.equal(result.status, 1)
  assert.equal(result.stdout, 'public_beta_http_liveness_pass\n')
  assert.equal(result.stderr, 'public beta readiness smoke failed:postgres_readiness\n')
  assert.doesNotMatch(result.stderr, /user|secret|postgresql|noticepilot/i)
})
