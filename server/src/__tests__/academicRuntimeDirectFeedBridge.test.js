import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { test } from 'node:test'
import { createApp } from '../index.js'
import { PythonAcademicRuntimeGateway } from '../services/academicRuntimeGateway.js'

const BRIDGE_PATH = fileURLToPath(
  new URL('../../python/academic_postgres_bridge.py', import.meta.url),
)
const PYTHON = process.env.NOTICEPILOT_PYTHON || 'python3'
const TOKEN = 'T'.repeat(43)
const BODY = Buffer.from('BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n', 'utf8')
const INTEGRITY_TOKEN = 'I'.repeat(43)
const UNAVAILABLE_TOKEN = 'U'.repeat(43)
const PROFILE_ID = `subprof_${'f'.repeat(32)}`
const PROFILE = { profileId: PROFILE_ID, calendarName: '강원대학교 학사일정' }

async function createStubFoundation() {
  const root = await mkdtemp(join(tmpdir(), 'noticepilot-academic-direct-feed-'))
  await mkdir(join(root, 'persistence'))
  await writeFile(join(root, 'persistence', '__init__.py'), '')
  await writeFile(
    join(root, 'persistence', 'postgres_academic_companion_store.py'),
    'class PostgresAcademicCompanionStore:\n    def __init__(self, **_kwargs): pass\n',
  )
  await writeFile(
    join(root, 'persistence', 'academic_companion_store.py'),
    'class AcademicConflictError(RuntimeError): pass\nclass AcademicIntegrityError(RuntimeError): pass\nclass AcademicNotFoundError(RuntimeError): pass\nclass AcademicStoreUnavailableError(RuntimeError): pass\nclass AcademicStoreValidationError(RuntimeError): pass\n',
  )
  await writeFile(
    join(root, 'noticepilot_postgres_direct_feed.py'),
    `from dataclasses import dataclass\nclass DirectFeedIntegrityError(RuntimeError): pass\nclass DirectFeedUnavailableError(RuntimeError): pass\n@dataclass(frozen=True)\nclass RenderedDirectFeed:\n    body: bytes\n    event_count: int\n@dataclass(frozen=True)\nclass ProvisionedDirectFeed:\n    profile_id: str\n    profile_revision: int\n    feed_id: str\n    subscription_path: str\n    token_fingerprint: str\n    subscribed_at: str\n    status: str\ndef render_direct_feed(*, database_url, token):\n    if token == '${TOKEN}': return RenderedDirectFeed(b'BEGIN:VCALENDAR\\r\\nEND:VCALENDAR\\r\\n', 0)\n    if token == '${INTEGRITY_TOKEN}': raise DirectFeedIntegrityError('host password SQL raw-token')\n    if token == '${UNAVAILABLE_TOKEN}': raise DirectFeedUnavailableError('host password SQL raw-token')\n    return None\ndef provision_direct_feed(*, database_url, subscription_profile, subscription_bundles):\n    name = subscription_profile.get('calendarName')\n    if name == 'conflict': raise DirectFeedIntegrityError('host password SQL raw-token')\n    if name == 'unavailable': raise DirectFeedUnavailableError('host password SQL raw-token')\n    if name == 'naive': timestamp = '2026-07-28T00:00:00'\n    elif name == 'invalid': timestamp = 'invalid timestamp'\n    elif name == 'reused': timestamp = '2026-07-28 09:00:00+09:00'\n    elif subscription_profile.get('profileId') == 'subprof_${'f'.repeat(32)}': timestamp = '2026-07-28T00:00:00Z'\n    else: raise ValueError('invalid profile host password SQL')\n    return ProvisionedDirectFeed('subprof_${'f'.repeat(32)}', 1, 'feed_${'a'.repeat(32)}', '/calendar/postgres/${TOKEN}.ics', '012345abcdef', timestamp, 'active')\n`,
  )
  return root
}

async function startBridge(root, token = TOKEN) {
  const child = spawn(PYTHON, ['-B', BRIDGE_PATH, '--foundation-root', root], {
    env: { ...process.env, NOTICEPILOT_ACADEMIC_DATABASE_URL: 'postgresql://placeholder_test' },
    stdio: ['pipe', 'pipe', 'pipe'],
  })
  const lines = createInterface({ input: child.stdout })
  const nextLine = once(lines, 'line')
  child.stdin.write(JSON.stringify({
    id: 'academic-direct-feed-1', method: 'render_academic_direct_feed', params: { token },
  }) + '\n')
  const [line] = await nextLine
  child.stdin.end()
  await once(child, 'exit')
  lines.close()
  return JSON.parse(line)
}

async function startHttp(app) {
  const server = await new Promise((resolve, reject) => {
    const candidate = app.listen(0, '127.0.0.1')
    candidate.once('error', reject)
    candidate.once('listening', () => resolve(candidate))
  })
  const address = server.address()
  assert(address && typeof address !== 'string')
  return {
    baseUrl: `http://127.0.0.1:${address.port}`,
    async close() {
      await new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()))
      await app.locals.closeApplication()
    },
  }
}

test('AR-DF-BR-01 bridge frames a rendered direct-feed body as a strict base64 DTO', async (t) => {
  const root = await createStubFoundation()
  t.after(() => rm(root, { recursive: true, force: true }))

  const response = await startBridge(root)

  assert.deepEqual(response, {
    id: 'academic-direct-feed-1',
    ok: true,
    result: {
      schemaVersion: 'noticepilot.academicDirectFeedRender.v0.1',
      eventCount: 0,
      bodyBase64: BODY.toString('base64'),
    },
  })
})

test('AR-DF-BR-02 bridge maps direct-feed failures without serializing secret-bearing errors', async (t) => {
  const root = await createStubFoundation()
  t.after(() => rm(root, { recursive: true, force: true }))

  for (const [token, code] of [
    ['N'.repeat(43), 'not_found'],
    [INTEGRITY_TOKEN, 'integrity_error'],
    [UNAVAILABLE_TOKEN, 'unavailable'],
  ]) {
    const response = await startBridge(root, token)
    assert.deepEqual(response, {
      id: 'academic-direct-feed-1', ok: false, error: { code },
    })
    assert.doesNotMatch(JSON.stringify(response), /host|password|SQL|raw-token/i)
  }
})

test('AR-DF-BR-03 persistent Python bridge, gateway, and HTTP route preserve bytes and hide capability context', async (t) => {
  const root = await createStubFoundation()
  t.after(() => rm(root, { recursive: true, force: true }))
  const gateway = new PythonAcademicRuntimeGateway({
    databaseUrl: 'postgresql://placeholder_test', foundationRoot: root,
  })
  const app = createApp({
    academicDirectFeedEnabled: true,
    academicDirectFeedHost: '127.0.0.1',
    academicRuntimeDatabaseUrl: 'postgresql://placeholder_test',
    academicRuntimeGateway: gateway,
  })
  const runtime = await startHttp(app)
  t.after(() => runtime.close())

  const success = await fetch(`${runtime.baseUrl}/calendar/postgres/${TOKEN}.ics`)
  assert.equal(success.status, 200)
  assert.deepEqual(Buffer.from(await success.arrayBuffer()), BODY)
  assert.equal(gateway.child.spawnargs.join(' ').includes(TOKEN), false)
  assert.equal(Object.values(gateway.bridgeEnvironment).includes(TOKEN), false)

  for (const token of ['N'.repeat(43), INTEGRITY_TOKEN, UNAVAILABLE_TOKEN]) {
    const response = await fetch(`${runtime.baseUrl}/calendar/postgres/${token}.ics`)
    assert.equal(response.status, token === 'N'.repeat(43) ? 404 : 503)
    const publicText = await response.text()
    assert.doesNotMatch(publicText, /host|password|SQL|raw-token/i)
  }
})

test('AR-DF-PROV-BR-01 bridge provisions through Task 5 and returns only the strict public DTO', async (t) => {
  const root = await createStubFoundation()
  t.after(() => rm(root, { recursive: true, force: true }))
  const child = spawn(PYTHON, ['-B', BRIDGE_PATH, '--foundation-root', root], {
    env: { ...process.env, NOTICEPILOT_ACADEMIC_DATABASE_URL: 'postgresql://placeholder_test' },
    stdio: ['pipe', 'pipe', 'pipe'],
  })
  const lines = createInterface({ input: child.stdout })
  const nextLine = once(lines, 'line')
  child.stdin.write(JSON.stringify({ id: 'provision-1', method: 'provision_academic_direct_feed', params: { subscriptionProfile: PROFILE, subscriptionBundles: ['spring_summer'] } }) + '\n')
  const [line] = await nextLine
  child.stdin.end(); await once(child, 'exit'); lines.close()
  assert.deepEqual(JSON.parse(line), { id: 'provision-1', ok: true, result: {
    schemaVersion: 'noticepilot.academicDirectFeedProvisionResult.v0.1', profileId: PROFILE_ID,
    profileRevision: 1, calendarName: '강원대학교 학사일정', status: 'active',
    tokenFingerprint: '012345abcdef', subscriptionPath: `/calendar/postgres/${TOKEN}.ics`,
    subscribedAt: '2026-07-28T00:00:00Z', persistsAcrossRestart: true,
  } })
})

test('AR-DF-PROV-BR-02 bridge canonicalizes reused timestamps and sanitizes provisioning failures', async (t) => {
  const root = await createStubFoundation()
  t.after(() => rm(root, { recursive: true, force: true }))
  async function provision(calendarName) {
    const child = spawn(PYTHON, ['-B', BRIDGE_PATH, '--foundation-root', root], { env: { ...process.env, NOTICEPILOT_ACADEMIC_DATABASE_URL: 'postgresql://placeholder_test' }, stdio: ['pipe', 'pipe', 'pipe'] })
    const lines = createInterface({ input: child.stdout }); const nextLine = once(lines, 'line')
    child.stdin.write(JSON.stringify({ id: 'provision-2', method: 'provision_academic_direct_feed', params: { subscriptionProfile: { ...PROFILE, calendarName }, subscriptionBundles: ['spring_summer'] } }) + '\n')
    const [line] = await nextLine; child.stdin.end(); await once(child, 'exit'); lines.close(); return JSON.parse(line)
  }
  assert.equal((await provision('reused')).result.subscribedAt, '2026-07-28T00:00:00Z')
  for (const [calendarName, code] of [['naive', 'invalid_request'], ['invalid', 'invalid_request'], ['conflict', 'conflict'], ['unavailable', 'unavailable']]) {
    const response = await provision(calendarName)
    assert.deepEqual(response, { id: 'provision-2', ok: false, error: { code } })
    assert.doesNotMatch(JSON.stringify(response), /host|password|SQL|raw-token/i)
  }
})

test('AR-DF-PROV-TR-01 HTTP reaches the persistent bridge once per Task 5 provisioning attempt', async (t) => {
  const root = await createStubFoundation()
  t.after(() => rm(root, { recursive: true, force: true }))
  const gateway = new PythonAcademicRuntimeGateway({ databaseUrl: 'postgresql://placeholder_test', foundationRoot: root })
  const originalRequest = gateway._request.bind(gateway)
  let bridgeCalls = 0
  gateway._request = async (...args) => { bridgeCalls += 1; return originalRequest(...args) }
  const app = createApp({ academicDirectFeedEnabled: true, academicDirectFeedProvisioningEnabled: true, academicDirectFeedHost: '127.0.0.1', academicRuntimeDatabaseUrl: 'postgresql://placeholder_test', academicRuntimeGateway: gateway })
  const runtime = await startHttp(app)
  t.after(() => runtime.close())
  async function provision(calendarName) {
    return fetch(`${runtime.baseUrl}/api/subscription-feeds/academic`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ schemaVersion: 'noticepilot.academicDirectFeedProvisionRequest.v0.1', subscriptionProfile: { ...PROFILE, calendarName }, subscriptionBundles: ['spring_summer'] }) })
  }
  const success = await provision(PROFILE.calendarName)
  assert.equal(success.status, 201)
  const successBody = await success.json()
  assert.equal(successBody.subscriptionPath, `/calendar/postgres/${TOKEN}.ics`)
  assert.equal(Object.hasOwn(successBody, 'feedId'), false)
  assert.equal(Object.hasOwn(successBody, 'token'), false)
  assert.doesNotMatch(JSON.stringify(successBody), /postgresql|placeholder_test/i)
  const invalid = await provision('invalid')
  assert.equal(invalid.status, 400)
  const conflict = await provision('conflict')
  assert.equal(conflict.status, 409)
  const unavailable = await provision('unavailable')
  assert.equal(unavailable.status, 503)
  assert.equal(bridgeCalls, 4)
  for (const response of [invalid, conflict, unavailable]) assert.doesNotMatch(JSON.stringify(await response.clone().json()), /host|password|SQL|raw-token|postgresql/i)
})
