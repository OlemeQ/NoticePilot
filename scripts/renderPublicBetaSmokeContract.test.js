import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createServer } from 'node:http'
import { chmodSync, existsSync, mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'

import {
  runRenderPublicBetaSmoke,
  validateRenderPublicBetaOrigin,
} from './render-public-beta-smoke.mjs'

// A fabricated provider origin for stubbed fetch calls. The tests never contact it.
const BASE_ORIGIN = 'https://noticepilot-release-fixture.onrender.com'
const smokeSource = readFileSync(new URL('./render-public-beta-smoke.mjs', import.meta.url), 'utf8')
const smokeRunnerPath = new URL('./run-render-public-beta-smoke.sh', import.meta.url)

function createRuntimeDirectory() {
  const runtimeDirectory = mkdtempSync(join(process.cwd(), 'noticepilot-render-s5.'))
  const capabilityStatePath = join(runtimeDirectory, 'capabilities.json')
  chmodSync(runtimeDirectory, 0o700)
  writeFileSync(capabilityStatePath, '', { mode: 0o600 })
  chmodSync(capabilityStatePath, 0o600)
  return { runtimeDirectory, capabilityStatePath }
}

async function createBoundary() {
  const requests = []
  let provisioningCount = 0

  const server = createServer(async (request, response) => {
    const chunks = []
    for await (const chunk of request) chunks.push(chunk)
    const method = request.method ?? 'GET'
    const path = request.url ?? '/'
    const body = Buffer.concat(chunks).toString('utf8')
    requests.push({ method, path, body: body || null })
    const send = (status, responseBody = '', headers = {}) => {
      response.writeHead(status, headers)
      response.end(responseBody)
    }

    if (path === '/' && method === 'GET') return send(200, '<script src="/assets/main.js"></script>')
    if (path === '/assets/main.js' && method === 'GET') return send(200, 'NoticePilot Public Beta')
    if (path === '/api/health' && method === 'GET') return send(200, '{"ok":true}')
    if (path === '/api/internal/academic-events/ready' && method === 'GET') return send(404)
    if (path === '/api/internal/academic-events/activate' && method === 'POST') return send(404)
    if (path === '/api/subscription-feeds/academic' && method === 'GET') return send(404)
    if (path === '/calendar/postgres/invalid.ics' && method === 'GET') return send(404)
    if (path === '/calendar/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA.ics' && method === 'GET') return send(404)

    if (path === '/api/subscription-feeds/academic' && method === 'POST') {
      provisioningCount += 1
      return send(404)
    }
    return send(404)
  })
  await new Promise((resolveListen, rejectListen) => {
    server.once('error', rejectListen)
    server.listen(0, '127.0.0.1', resolveListen)
  })
  const address = server.address()
  const localBaseOrigin = `http://127.0.0.1:${address.port}`

  async function fetchImpl(input, options = {}) {
    const requested = new URL(typeof input === 'string' ? input : input.url)
    return fetch(`${localBaseOrigin}${requested.pathname}${requested.search}`, options)
  }

  return {
    fetchImpl,
    requests,
    provisioningCount: () => provisioningCount,
    close: () => new Promise((resolveClose, rejectClose) => server.close((error) => error ? rejectClose(error) : resolveClose())),
  }
}

async function run(mode, runtimeDirectory, capabilityStatePath, boundary, stdout, options = {}) {
  return runRenderPublicBetaSmoke({
    mode,
    runtimeDirectory,
    capabilityStatePath,
    baseOrigin: BASE_ORIGIN,
    fetchImpl: boundary.fetchImpl,
    writeStdout: (value) => stdout.push(value),
    now: () => 0,
    sleep: async () => {},
    ...options,
  })
}

test('setup accepts only a read-only public boundary and stores no capability paths', async (t) => {
  const { runtimeDirectory, capabilityStatePath } = createRuntimeDirectory()
  const boundary = await createBoundary()
  const stdout = []
  t.after(() => rmSync(runtimeDirectory, { recursive: true, force: true }))
  t.after(() => boundary.close())

  await run('setup', runtimeDirectory, capabilityStatePath, boundary, stdout)

  assert.deepEqual(
    JSON.parse(readFileSync(capabilityStatePath, 'utf8')),
    { baseOrigin: BASE_ORIGIN },
  )
  assert.equal(statSync(capabilityStatePath).mode & 0o777, 0o600)
  assert.ok(
    boundary.requests.some(
      (request) => request.method === 'POST' &&
        request.path === '/api/subscription-feeds/academic',
    ),
  )
  assert.deepEqual(stdout, ['render_public_beta_setup_pass\n'])
})

test('verify-restart rechecks the read-only public boundary', async (t) => {
  const { runtimeDirectory, capabilityStatePath } = createRuntimeDirectory()
  const setupBoundary = await createBoundary()
  const restartBoundary = await createBoundary()
  const setupStdout = []
  const restartStdout = []
  t.after(() => rmSync(runtimeDirectory, { recursive: true, force: true }))
  t.after(() => setupBoundary.close())
  t.after(() => restartBoundary.close())

  await run('setup', runtimeDirectory, capabilityStatePath, setupBoundary, setupStdout)
  await run('verify-restart', runtimeDirectory, capabilityStatePath, restartBoundary, restartStdout)

  assert.equal(restartBoundary.provisioningCount(), 1)
  assert.deepEqual(restartStdout, ['render_public_beta_restart_pass\n'])
  assert.equal(existsSync(capabilityStatePath), true)
})

test('cleanup removes private state and the empty runtime directory', async (t) => {
  const { runtimeDirectory, capabilityStatePath } = createRuntimeDirectory()
  const boundary = await createBoundary()
  const stdout = []
  t.after(() => rmSync(runtimeDirectory, { recursive: true, force: true }))
  t.after(() => boundary.close())

  await run('setup', runtimeDirectory, capabilityStatePath, boundary, [])
  await run('cleanup', runtimeDirectory, capabilityStatePath, boundary, stdout)
  assert.equal(existsSync(runtimeDirectory), false)
  assert.deepEqual(stdout, ['render_public_beta_cleanup_pass\n'])
})

test('cleanup preserves legitimate unrelated runtime metadata and still succeeds', async (t) => {
  const { runtimeDirectory, capabilityStatePath } = createRuntimeDirectory()
  const boundary = await createBoundary()
  const stdout = []
  t.after(() => rmSync(runtimeDirectory, { recursive: true, force: true }))
  t.after(() => boundary.close())

  await run('setup', runtimeDirectory, capabilityStatePath, boundary, [])
  const metadataPath = join(runtimeDirectory, 'render.env')
  writeFileSync(metadataPath, 'retain')

  await run('cleanup', runtimeDirectory, capabilityStatePath, boundary, stdout)
  assert.equal(existsSync(capabilityStatePath), false)
  assert.equal(readFileSync(metadataPath, 'utf8'), 'retain')
  assert.equal(existsSync(runtimeDirectory), true)
  assert.deepEqual(stdout, ['render_public_beta_cleanup_pass\n'])
})

test('unsafe runtime aliases and symlinks are rejected before state mutation or requests', async (t) => {
  const parentDirectory = mkdtempSync(join(process.cwd(), '.noticepilot-render-public-beta-parent-'))
  const runtimeDirectory = join(parentDirectory, 'noticepilot-render-s5.abcdef')
  const capabilityStatePath = join(runtimeDirectory, 'capabilities.json')
  const symlinkPath = join(parentDirectory, 'runtime-link')
  const componentSymlinkPath = join(parentDirectory, 'parent-link')
  const outsideRuntimeDirectory = join(parentDirectory, 'not-a-task5-runtime')
  const outsideStatePath = join(outsideRuntimeDirectory, 'capabilities.json')
  mkdirSync(runtimeDirectory, { mode: 0o700 })
  chmodSync(runtimeDirectory, 0o700)
  writeFileSync(capabilityStatePath, '', { mode: 0o600 })
  chmodSync(capabilityStatePath, 0o600)
  mkdirSync(outsideRuntimeDirectory, { mode: 0o700 })
  chmodSync(outsideRuntimeDirectory, 0o700)
  writeFileSync(outsideStatePath, '', { mode: 0o600 })
  chmodSync(outsideStatePath, 0o600)
  symlinkSync(runtimeDirectory, symlinkPath)
  symlinkSync(parentDirectory, componentSymlinkPath)
  const boundary = await createBoundary()
  t.after(() => rmSync(parentDirectory, { recursive: true, force: true }))
  t.after(() => boundary.close())

  for (const [unsafeRuntimeDirectory, unsafeStatePath] of [
    [`${runtimeDirectory}/..`, capabilityStatePath],
    [`${runtimeDirectory}/.`, capabilityStatePath],
    [symlinkPath, capabilityStatePath],
    [join(componentSymlinkPath, 'not-a-task5-runtime'), join(componentSymlinkPath, 'not-a-task5-runtime', 'capabilities.json')],
    [join(componentSymlinkPath, 'noticepilot-render-s5.abcdef'), join(componentSymlinkPath, 'noticepilot-render-s5.abcdef', 'capabilities.json')],
  ]) {
    await assert.rejects(
      () => run('setup', unsafeRuntimeDirectory, unsafeStatePath, boundary, []),
      /configuration is invalid/,
    )
  }

  assert.equal(readFileSync(capabilityStatePath, 'utf8'), '')
  assert.equal(boundary.requests.length, 0)
})

test('a Task 5 runtime created beneath the real system TMPDIR is accepted after canonical resolution', async (t) => {
  const runtimeDirectory = mkdtempSync(join(realpathSync(tmpdir()), 'noticepilot-render-s5.'))
  const capabilityStatePath = join(runtimeDirectory, 'capabilities.json')
  const boundary = await createBoundary()
  chmodSync(runtimeDirectory, 0o700)
  writeFileSync(capabilityStatePath, '', { mode: 0o600 })
  chmodSync(capabilityStatePath, 0o600)
  t.after(() => rmSync(runtimeDirectory, { recursive: true, force: true }))
  t.after(() => boundary.close())

  await run('setup', runtimeDirectory, capabilityStatePath, boundary, [])
  assert.deepEqual(JSON.parse(readFileSync(capabilityStatePath, 'utf8')), { baseOrigin: BASE_ORIGIN })
})

test('the exact Task 5 shell template accepts TMPDIR’s redundant separator after canonical resolution', async (t) => {
  const task5Runtime = spawnSync('bash', ['-c', 'mktemp -d "${TMPDIR:-/tmp}/noticepilot-render-s5.XXXXXX"'], {
    encoding: 'utf8',
    env: { ...process.env, TMPDIR: `${realpathSync(tmpdir())}/` },
  })
  assert.equal(task5Runtime.status, 0)
  const runtimeDirectory = task5Runtime.stdout.trim()
  const capabilityStatePath = `${runtimeDirectory}/capabilities.json`
  const boundary = await createBoundary()
  assert.match(runtimeDirectory, /\/\/noticepilot-render-s5\./)
  chmodSync(runtimeDirectory, 0o700)
  writeFileSync(capabilityStatePath, '', { mode: 0o600 })
  chmodSync(capabilityStatePath, 0o600)
  t.after(() => rmSync(runtimeDirectory, { recursive: true, force: true }))
  t.after(() => boundary.close())

  await run('setup', runtimeDirectory, capabilityStatePath, boundary, [])
  assert.deepEqual(JSON.parse(readFileSync(capabilityStatePath, 'utf8')), { baseOrigin: BASE_ORIGIN })
})

test('setup claims only Task 5’s pre-created empty capabilities file', async (t) => {
  const { runtimeDirectory, capabilityStatePath } = createRuntimeDirectory()
  const boundary = await createBoundary()
  writeFileSync(capabilityStatePath, 'already-claimed', { mode: 0o600 })
  chmodSync(capabilityStatePath, 0o600)
  t.after(() => rmSync(runtimeDirectory, { recursive: true, force: true }))
  t.after(() => boundary.close())

  await assert.rejects(() => run('setup', runtimeDirectory, capabilityStatePath, boundary, []), /configuration is invalid/)
  assert.equal(readFileSync(capabilityStatePath, 'utf8'), 'already-claimed')
  assert.equal(boundary.requests.length, 0)
})

test('wrapper performs no mkdir or chmod before Node rejects a dotdot runtime alias', (t) => {
  const parentDirectory = mkdtempSync(join(process.cwd(), '.noticepilot-render-wrapper-'))
  const statePath = join(parentDirectory, 'capabilities.json')
  const nonexistentChild = join(parentDirectory, 'must-not-exist')
  writeFileSync(statePath, '', { mode: 0o600 })
  chmodSync(statePath, 0o600)
  chmodSync(parentDirectory, 0o700)
  t.after(() => rmSync(parentDirectory, { recursive: true, force: true }))

  const result = spawnSync('bash', [smokeRunnerPath, 'setup', `${nonexistentChild}/..`], {
    cwd: process.cwd(),
    encoding: 'utf8',
    env: {
      ...process.env,
      NOTICEPILOT_RENDER_BASE_URL: BASE_ORIGIN,
      NOTICEPILOT_RENDER_CAPABILITY_STATE_PATH: statePath,
    },
  })

  assert.notEqual(result.status, 0)
  assert.equal(existsSync(nonexistentChild), false)
  assert.doesNotMatch(`${result.stdout}${result.stderr}`, /capabilities|onrender\.com/)
})

test('root aliases and non-private runtime or state resources are rejected without touching unrelated files', async (t) => {
  const { runtimeDirectory, capabilityStatePath } = createRuntimeDirectory()
  const unrelatedPath = join(runtimeDirectory, 'render.env')
  const boundary = await createBoundary()
  writeFileSync(unrelatedPath, 'keep')
  t.after(() => rmSync(runtimeDirectory, { recursive: true, force: true }))
  t.after(() => boundary.close())

  await assert.rejects(() => run('cleanup', '/./', '/capabilities.json', boundary, []), /configuration is invalid/)
  chmodSync(runtimeDirectory, 0o755)
  await assert.rejects(() => run('setup', runtimeDirectory, capabilityStatePath, boundary, []), /configuration is invalid/)
  chmodSync(runtimeDirectory, 0o700)
  chmodSync(capabilityStatePath, 0o644)
  await assert.rejects(() => run('setup', runtimeDirectory, capabilityStatePath, boundary, []), /configuration is invalid/)

  assert.equal(readFileSync(unrelatedPath, 'utf8'), 'keep')
  assert.equal(boundary.requests.length, 0)
})

test('cleanup fails closed when the declared owned state path becomes a symlink', async (t) => {
  const { runtimeDirectory, capabilityStatePath } = createRuntimeDirectory()
  const targetPath = join(runtimeDirectory, 'render.env')
  const boundary = await createBoundary()
  t.after(() => rmSync(runtimeDirectory, { recursive: true, force: true }))
  t.after(() => boundary.close())
  writeFileSync(targetPath, 'keep')
  rmSync(capabilityStatePath)
  symlinkSync(targetPath, capabilityStatePath)

  await assert.rejects(() => run('cleanup', runtimeDirectory, capabilityStatePath, boundary, []), /configuration is invalid/)
  assert.equal(readFileSync(targetPath, 'utf8'), 'keep')
})

test('health polling never starts a request or sleep beyond the 240-second overall deadline', async (t) => {
  const { runtimeDirectory, capabilityStatePath } = createRuntimeDirectory()
  let clock = 0
  const requestStarts = []
  const requestTimeouts = []
  const sleeps = []
  t.after(() => rmSync(runtimeDirectory, { recursive: true, force: true }))

  await assert.rejects(
    () => run('setup', runtimeDirectory, capabilityStatePath, {
      fetchImpl: async () => {
        requestStarts.push(clock - requestTimeouts.at(-1))
        return new Response('', { status: 503 })
      },
    }, [], {
      now: () => clock,
      sleep: async (milliseconds) => { sleeps.push(milliseconds); clock += milliseconds },
      abortSignalTimeout: (milliseconds) => { requestTimeouts.push(milliseconds); clock += milliseconds; return AbortSignal.abort() },
    }),
    /assertion failed/,
  )

  assert.equal(clock, 240_000)
  assert.ok(requestStarts.every((startedAt) => startedAt < 240_000))
  assert.ok(requestTimeouts.length > 0 && requestTimeouts.every((milliseconds) => milliseconds > 0 && milliseconds <= 15_000))
  assert.equal(requestTimeouts.at(-1), 2_000)
  assert.ok(sleeps.every((milliseconds) => milliseconds > 0 && milliseconds <= 2_000))
})

test('only a credential-free HTTPS Render root origin is accepted', () => {
  assert.equal(validateRenderPublicBetaOrigin(BASE_ORIGIN), BASE_ORIGIN)
  for (const invalid of [
    'http://noticepilot-release-fixture.onrender.com',
    'https://noticepilot-release-fixture.onrender.com/not-root',
    'https://noticepilot-release-fixture.onrender.com/?query=1',
    'https://noticepilot-release-fixture.onrender.com/#fragment',
    'https://user:pass@noticepilot-release-fixture.onrender.com/',
    'https://noticepilot-public-beta.example.com/',
    'https://noticepilot-release-fixture.onrender.com:444/',
  ]) {
    assert.throws(() => validateRenderPublicBetaOrigin(invalid), /configuration is invalid/)
  }
})

test('smoke keeps its public boundary configuration external and contains no provisioning DTO', () => {
  assert.doesNotMatch(smokeSource, /academicSubscriptionProfile|academicSubscriptionApi|academicDirectFeedProvisionRequest/)
  assert.match(smokeSource, /NOTICEPILOT_RENDER_BASE_URL/)
  assert.match(smokeSource, /NOTICEPILOT_RENDER_CAPABILITY_STATE_PATH/)
  assert.doesNotMatch(smokeSource, /RENDER_PUBLIC_BETA_BASE_ORIGIN/)
})
