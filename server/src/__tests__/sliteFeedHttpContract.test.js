import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { chmod, mkdir, mkdtemp, readFile, rm, stat, symlink, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { after, before, test } from 'node:test'
import { buildSliteFoundation } from './support/sliteFoundationFixture.js'
import { createApp, isFeedLoopbackHost } from '../index.js'
import { ReferenceFeedGatewayError } from '../services/referenceFeedGateway.js'

const ADMIN_KEY = 'admin-key-with-at-least-thirty-two-bytes-1234'
const DATABASE_PATH = '/tmp/noticepilot-slite-contract.sqlite3'
const FEED_ID = `feed_${'a'.repeat(32)}`
const TOKEN = 'T'.repeat(43)
const NEW_TOKEN = 'N'.repeat(43)
const PYTHON = process.env.NOTICEPILOT_PYTHON || 'python3'
const MAINTENANCE_PATH = fileURLToPath(
  new URL('../../python/slite_maintenance.py', import.meta.url),
)
const PYTHON_DIRECTORY = fileURLToPath(new URL('../../python/', import.meta.url))
const CRAWLER_ROOT = fileURLToPath(
  new URL('../../../packages/noticepilot-knu-crawler/', import.meta.url),
)
let fixtureDirectory
let FOUNDATION_ROOT

before(async () => {
  fixtureDirectory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-fixture-'))
  FOUNDATION_ROOT = join(fixtureDirectory, 'foundation')
  buildSliteFoundation({ python: PYTHON, sourceRoot: CRAWLER_ROOT, destinationRoot: FOUNDATION_ROOT })
})

after(async () => {
  if (fixtureDirectory) await rm(fixtureDirectory, { recursive: true, force: true })
})

async function startTestServer(app) {
  const server = await new Promise((resolve, reject) => {
    const candidate = app.listen(0, '127.0.0.1')
    candidate.once('error', reject)
    candidate.once('listening', () => resolve(candidate))
  })
  const address = server.address()
  assert(address && typeof address !== 'string')
  let closed = false
  return {
    baseUrl: `http://127.0.0.1:${address.port}`,
    async close() {
      if (closed) return
      closed = true
      await new Promise((resolve, reject) => {
        server.close((error) => (error ? reject(error) : resolve()))
      })
      await app.locals.closeApplication()
    },
  }
}

function issueDto(token = TOKEN) {
  return {
    schemaVersion: 'noticepilot.sliteSubscriptionFeed.v0.1',
    feedId: FEED_ID,
    calendarName: 'NoticePilot 학생 일정',
    eventCount: 2,
    status: 'active',
    tokenFingerprint: createHash('sha256').update(token).digest('hex').slice(0, 12),
    subscriptionPath: `/calendar/${token}.ics`,
    persistsAcrossRestart: true,
  }
}

function statusDto(status = 'active') {
  return {
    schemaVersion: 'noticepilot.sliteSubscriptionFeed.v0.1',
    feedId: FEED_ID,
    calendarName: 'NoticePilot 학생 일정',
    eventCount: 2,
    status,
    tokenFingerprint: createHash('sha256')
      .update(TOKEN)
      .digest('hex')
      .slice(0, 12),
    createdAt: '2026-07-19T00:00:00+00:00',
    updatedAt: '2026-07-19T00:00:00+00:00',
    subscriptionPathRecoverable: false,
  }
}

function sliteOptions(gateway) {
  return {
    sliteFeedEnabled: true,
    sliteFeedAdminKey: ADMIN_KEY,
    sliteFeedDatabasePath: DATABASE_PATH,
    sliteFeedGateway: gateway,
  }
}

function adminHeaders(extra = {}) {
  return { authorization: `Bearer ${ADMIN_KEY}`, ...extra }
}

function executeSql(databasePath, sql) {
  const result = spawnSync(
    PYTHON,
    [
      '-B',
      '-c',
      'import sqlite3,sys; connection=sqlite3.connect(sys.argv[1]); connection.executescript(sys.argv[2]); connection.commit(); connection.close()',
      databasePath,
      sql,
    ],
    { encoding: 'utf8' },
  )
  assert.equal(result.status, 0, result.stderr)
}

function runMaintenance(args) {
  const foundationArgs = args.includes('--foundation-root') ? [] : ['--foundation-root', FOUNDATION_ROOT]
  return spawnSync(PYTHON, ['-B', MAINTENANCE_PATH, ...args, ...foundationArgs], {
    encoding: 'utf8',
  })
}

function runPython(code, args = []) {
  return spawnSync(PYTHON, ['-B', '-c', code, ...args], { encoding: 'utf8' })
}

function bootstrapDatabase(databasePath) {
  const result = runMaintenance(['bootstrap', '--database-path', databasePath])
  assert.equal(result.status, 0, result.stderr)
  assert.equal(result.stdout, '{"status":"bootstrapped"}\n')
  assert.equal(result.stderr, '')
}

const MEASURE_REJECTED_BOOTSTRAP = `
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from slite_maintenance import bootstrap

foundation = Path(sys.argv[2])
database = Path(sys.argv[3])
measured_path = foundation.resolve() / "baseline/layered-s26-v1/candidates/notice-candidate-documents.jsonl"
original_read_text = Path.read_text
foundation_loads = 0

def measured_read_text(self, *args, **kwargs):
    global foundation_loads
    if self == measured_path:
        foundation_loads += 1
    return original_read_text(self, *args, **kwargs)

Path.read_text = measured_read_text
try:
    bootstrap(database, foundation)
except RuntimeError:
    pass
finally:
    Path.read_text = original_read_text
print(json.dumps({"foundationLoads": foundation_loads}))
`

test('SL-00 S-Lite startup is explicit, complete, and mutually exclusive', () => {
  let factoryCalls = 0
  const factory = () => {
    factoryCalls += 1
    return {}
  }
  assert.throws(
    () =>
      createApp({
        sliteFeedEnabled: true,
        sliteFeedAdminKey: 'too-short',
        sliteFeedDatabasePath: DATABASE_PATH,
        sliteFeedGatewayFactory: factory,
      }),
    (error) => error.code === 'SLITE_ADMIN_KEY_REQUIRED',
  )
  assert.throws(
    () =>
      createApp({
        sliteFeedEnabled: true,
        sliteFeedAdminKey: ADMIN_KEY,
        sliteFeedDatabasePath: 'relative.sqlite3',
        sliteFeedGatewayFactory: factory,
      }),
    (error) => error.code === 'SLITE_DATABASE_PATH_REQUIRED',
  )
  assert.throws(
    () =>
      createApp({
        referenceFeedEnabled: true,
        sliteFeedEnabled: true,
        sliteFeedAdminKey: ADMIN_KEY,
        sliteFeedDatabasePath: DATABASE_PATH,
        sliteFeedGatewayFactory: factory,
      }),
    (error) => error.code === 'FEED_MODES_MUTUALLY_EXCLUSIVE',
  )
  assert.throws(
    () =>
      createApp({
        sliteFeedEnabled: true,
        sliteFeedAdminKey: '관리자비밀키관리자비밀키관리자비밀키관리자',
        sliteFeedDatabasePath: DATABASE_PATH,
        sliteFeedGatewayFactory: factory,
      }),
    (error) => error.code === 'SLITE_ADMIN_KEY_REQUIRED',
  )
  for (const host of ['127.0.0.1', '127.0.0.2', '::1', '[::1]']) {
    assert.equal(isFeedLoopbackHost(host), true)
  }
  for (const host of ['0.0.0.0', '::', '192.168.0.10', 'localhost']) {
    assert.equal(isFeedLoopbackHost(host), false)
    assert.throws(
      () =>
        createApp({
          sliteFeedEnabled: true,
          sliteFeedHost: host,
          sliteFeedAdminKey: ADMIN_KEY,
          sliteFeedDatabasePath: DATABASE_PATH,
          sliteFeedGatewayFactory: factory,
        }),
      (error) => error.code === 'SLITE_FEED_LOOPBACK_REQUIRED',
    )
  }
  assert.equal(factoryCalls, 0)
})

test('SL-00A maintenance import has no bridge protocol side effect', () => {
  const result = spawnSync(
    PYTHON,
    ['-B', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); import slite_maintenance', PYTHON_DIRECTORY],
    { encoding: 'utf8' },
  )
  assert.equal(result.status, 0, result.stderr)
  assert.equal(result.stdout, '')
  assert.equal(result.stderr, '')
})

test('SL-00B explicit bootstrap creates and validates a private empty database', async (t) => {
  const directory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-bootstrap-'))
  const databasePath = join(directory, 'private', 'feed.sqlite3')
  t.after(() => rm(directory, { recursive: true, force: true }))

  bootstrapDatabase(databasePath)
  assert.equal((await stat(databasePath)).mode & 0o077, 0)
  assert.equal((await stat(join(directory, 'private'))).mode & 0o077, 0)
  const schema = spawnSync(
    PYTHON,
    ['-B', '-c', 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print(sorted(r[0] for r in c.execute("select name from sqlite_master where type=\\\"table\\\""))); c.close()', databasePath],
    { encoding: 'utf8' },
  )
  assert.equal(schema.status, 0, schema.stderr)
  assert.match(schema.stdout, /slite_feed/)
  assert.match(schema.stdout, /slite_metadata/)
})

test('SL-00C bootstrap rejects relative and existing database paths without overwriting', async (t) => {
  const directory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-bootstrap-reject-'))
  const databasePath = join(directory, 'feed.sqlite3')
  t.after(() => rm(directory, { recursive: true, force: true }))

  const relative = runMaintenance(['bootstrap', '--database-path', 'relative.sqlite3'])
  assert.notEqual(relative.status, 0)
  assert.equal(relative.stdout, '')
  assert.equal(relative.stderr, 'S-Lite maintenance failed.\n')

  await writeFile(databasePath, 'preserve-me', { mode: 0o600 })
  const rejectedPreflight = runPython(MEASURE_REJECTED_BOOTSTRAP, [
    PYTHON_DIRECTORY,
    FOUNDATION_ROOT,
    databasePath,
  ])
  assert.equal(rejectedPreflight.status, 0, rejectedPreflight.stderr)
  assert.equal(rejectedPreflight.stdout, '{"foundationLoads": 0}\n')
  const existing = runMaintenance(['bootstrap', '--database-path', databasePath])
  assert.notEqual(existing.status, 0)
  assert.equal(existing.stdout, '')
  assert.equal(existing.stderr, 'S-Lite maintenance failed.\n')
  assert.equal(await readFile(databasePath, 'utf8'), 'preserve-me')

  const broadParent = join(directory, 'broad-parent')
  await mkdir(broadParent, { mode: 0o700 })
  await chmod(broadParent, 0o755)
  const broadParentResult = runMaintenance([
    'bootstrap',
    '--database-path',
    join(broadParent, 'feed.sqlite3'),
  ])
  assert.notEqual(broadParentResult.status, 0)
  assert.equal(broadParentResult.stderr, 'S-Lite maintenance failed.\n')

  const privateParent = join(directory, 'private-parent')
  await mkdir(privateParent, { mode: 0o700 })
  const linkedPath = join(privateParent, 'linked.sqlite3')
  await symlink(join(directory, 'missing-target'), linkedPath)
  const symlinkResult = runMaintenance([
    'bootstrap',
    '--database-path',
    linkedPath,
  ])
  assert.notEqual(symlinkResult.status, 0)
  assert.equal(symlinkResult.stderr, 'S-Lite maintenance failed.\n')
})

test('SL-00C1 bootstrap cleans only its failed new artifacts and allows retry', async (t) => {
  const directory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-bootstrap-cleanup-'))
  const databasePath = join(directory, 'created-parent', 'feed.sqlite3')
  const existingParent = join(directory, 'existing-parent')
  const existingDatabasePath = join(existingParent, 'feed.sqlite3')
  t.after(() => rm(directory, { recursive: true, force: true }))

  await mkdir(existingParent, { mode: 0o700 })
  const script = `
import json
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from slite_feed_bridge import SliteSqliteStore

created = Path(sys.argv[2])
existing = Path(sys.argv[3])
original = SliteSqliteStore._ensure_schema

def fail_schema(self, *, initialize_schema):
    raise RuntimeError("injected schema failure")

SliteSqliteStore._ensure_schema = fail_schema
for candidate in (created, existing):
    try:
        SliteSqliteStore.bootstrap_new(candidate)
    except RuntimeError:
        pass
after_failure = {
    "createdParentAfterFailure": created.parent.exists(),
    "createdDatabaseAfterFailure": created.exists(),
    "existingParentAfterFailure": existing.parent.exists(),
    "existingDatabaseAfterFailure": existing.exists(),
}
SliteSqliteStore._ensure_schema = original
store = SliteSqliteStore.bootstrap_new(created)
store.close()
print(json.dumps({
    **after_failure,
    "retryDatabase": created.exists(),
    "retryMode": created.stat().st_mode & 0o777,
}))
`
  const result = runPython(script, [PYTHON_DIRECTORY, databasePath, existingDatabasePath])
  assert.equal(result.status, 0, result.stderr)
  assert.deepEqual(JSON.parse(result.stdout), {
    createdParentAfterFailure: false,
    createdDatabaseAfterFailure: false,
    existingParentAfterFailure: true,
    existingDatabaseAfterFailure: false,
    retryDatabase: true,
    retryMode: 0o600,
  })
})

test('SL-00C2 bootstrap cleanup does not remove a substituted symlink', async (t) => {
  const directory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-bootstrap-substitute-'))
  const databasePath = join(directory, 'private', 'feed.sqlite3')
  const replacementPath = join(directory, 'replacement.txt')
  t.after(() => rm(directory, { recursive: true, force: true }))
  await writeFile(replacementPath, 'preserve-me', { mode: 0o600 })

  const script = `
import json
import os
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from slite_feed_bridge import SliteSqliteStore

database = Path(sys.argv[2])
replacement = Path(sys.argv[3])

def replace_then_fail(self, *, initialize_schema):
    os.unlink(database)
    os.symlink(replacement, database)
    raise RuntimeError("injected schema failure")

original = SliteSqliteStore._ensure_schema
SliteSqliteStore._ensure_schema = replace_then_fail
try:
    SliteSqliteStore.bootstrap_new(database)
except RuntimeError:
    pass
finally:
    SliteSqliteStore._ensure_schema = original
print(json.dumps({
    "databaseIsSymlink": database.is_symlink(),
    "replacement": replacement.read_text(),
}))
`
  const result = runPython(script, [PYTHON_DIRECTORY, databasePath, replacementPath])
  assert.equal(result.status, 0, result.stderr)
  assert.deepEqual(JSON.parse(result.stdout), {
    databaseIsSymlink: true,
    replacement: 'preserve-me',
  })
})

test('SL-00D readiness is generic, unauthenticated, and exact', async (t) => {
  let readinessCalls = 0
  const gateway = {
    async getSliteReadiness() {
      readinessCalls += 1
      return { status: 'ready' }
    },
  }
  const server = await startTestServer(createApp(sliteOptions(gateway)))
  t.after(() => server.close())

  const response = await fetch(`${server.baseUrl}/api/subscription-feeds/slite/readiness`)
  assert.equal(response.status, 200)
  assert.equal(response.headers.get('cache-control'), 'no-store')
  assert.deepEqual(await response.json(), { status: 'ready' })
  assert.equal(readinessCalls, 1)
})

test('SL-00E disabled readiness is generic unavailable without administrator auth', async (t) => {
  const server = await startTestServer(createApp())
  t.after(() => server.close())

  const response = await fetch(`${server.baseUrl}/api/subscription-feeds/slite/readiness`)
  assert.equal(response.status, 503)
  assert.equal(response.headers.get('cache-control'), 'no-store')
  assert.deepEqual(await response.json(), { status: 'unavailable' })
})

test('SL-01 administrator auth precedes parsing and every response is non-cacheable', async (t) => {
  let calls = 0
  const gateway = {
    async getSliteFeedStatus() {
      calls += 1
      return statusDto()
    },
    async provisionSliteFeed() {
      calls += 1
      return issueDto()
    },
  }
  const app = createApp(sliteOptions(gateway))
  const server = await startTestServer(app)
  t.after(() => server.close())

  for (const authorization of [undefined, 'Bearer wrong-key']) {
    const response = await fetch(`${server.baseUrl}/api/subscription-feeds/slite`, {
      headers: authorization ? { authorization } : {},
    })
    assert.equal(response.status, 401)
    assert.equal(response.headers.get('cache-control'), 'no-store')
    assert.equal(response.headers.get('www-authenticate'), 'Bearer')
    assert.deepEqual(await response.json(), {
      error: {
        type: 'unauthorized',
        message: 'A valid S-Lite administrator credential is required.',
      },
    })
  }

  const unauthenticatedMalformed = await fetch(
    `${server.baseUrl}/api/subscription-feeds/slite`,
    {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: '{',
    },
  )
  assert.equal(unauthenticatedMalformed.status, 401)

  const authenticatedMalformed = await fetch(
    `${server.baseUrl}/api/subscription-feeds/slite`,
    {
      method: 'POST',
      headers: adminHeaders({ 'content-type': 'application/json' }),
      body: '{',
    },
  )
  assert.equal(authenticatedMalformed.status, 400)
  assert.equal(authenticatedMalformed.headers.get('cache-control'), 'no-store')

  for (const [contentType, body] of [
    ['application/json', '[]'],
    ['application/json', 'null'],
    ['application/json', '{"unexpected":true}'],
    ['text/plain', '{}'],
  ]) {
    const invalid = await fetch(`${server.baseUrl}/api/subscription-feeds/slite`, {
      method: 'POST',
      headers: adminHeaders({ 'content-type': contentType }),
      body,
    })
    assert.equal(invalid.status, 400)
    assert.equal(invalid.headers.get('cache-control'), 'no-store')
  }

  const oversized = await fetch(`${server.baseUrl}/api/subscription-feeds/slite`, {
    method: 'POST',
    headers: adminHeaders({ 'content-type': 'application/json' }),
    body: JSON.stringify({ padding: 'x'.repeat(5_000) }),
  })
  assert.equal(oversized.status, 413)
  assert.equal(oversized.headers.get('cache-control'), 'no-store')
  assert.equal(calls, 0)
})

test('SL-01A missing and duplicate lifecycle operations keep stable admin errors', async (t) => {
  let exists = false
  const gateway = {
    async getSliteFeedStatus() {
      if (!exists) throw new ReferenceFeedGatewayError('not_found')
      return statusDto()
    },
    async provisionSliteFeed() {
      if (exists) throw new ReferenceFeedGatewayError('conflict')
      exists = true
      return issueDto()
    },
    async rotateSliteFeed() {
      if (!exists) throw new ReferenceFeedGatewayError('not_found')
      return issueDto(NEW_TOKEN)
    },
    async revokeSliteFeed() {
      if (!exists) throw new ReferenceFeedGatewayError('not_found')
      return statusDto('revoked')
    },
  }
  const server = await startTestServer(createApp(sliteOptions(gateway)))
  t.after(() => server.close())

  const missingStatus = await fetch(`${server.baseUrl}/api/subscription-feeds/slite`, {
    headers: adminHeaders(),
  })
  assert.equal(missingStatus.status, 404)

  const missingRotate = await fetch(
    `${server.baseUrl}/api/subscription-feeds/slite/rotate`,
    {
      method: 'POST',
      headers: adminHeaders({ 'content-type': 'application/json' }),
      body: '{}',
    },
  )
  assert.equal(missingRotate.status, 404)

  const missingDelete = await fetch(`${server.baseUrl}/api/subscription-feeds/slite`, {
    method: 'DELETE',
    headers: adminHeaders(),
  })
  assert.equal(missingDelete.status, 204)

  const create = () =>
    fetch(`${server.baseUrl}/api/subscription-feeds/slite`, {
      method: 'POST',
      headers: adminHeaders({ 'content-type': 'application/json' }),
      body: '{}',
    })
  assert.equal((await create()).status, 201)
  assert.equal((await create()).status, 409)
})

test('SL-02 create, inspect, rotate, and revoke expose only approved DTOs', async (t) => {
  let closeCalls = 0
  const gateway = {
    async getSliteFeedStatus() {
      return statusDto()
    },
    async provisionSliteFeed() {
      return issueDto()
    },
    async rotateSliteFeed() {
      return issueDto(NEW_TOKEN)
    },
    async revokeSliteFeed() {
      return statusDto('revoked')
    },
    async close() {
      closeCalls += 1
    },
  }
  const app = createApp(sliteOptions(gateway))
  const server = await startTestServer(app)
  t.after(() => server.close())

  const created = await fetch(`${server.baseUrl}/api/subscription-feeds/slite`, {
    method: 'POST',
    headers: adminHeaders({ 'content-type': 'application/json' }),
    body: '{}',
  })
  assert.equal(created.status, 201)
  assert.deepEqual(await created.json(), issueDto())

  const inspected = await fetch(`${server.baseUrl}/api/subscription-feeds/slite`, {
    headers: adminHeaders(),
  })
  assert.equal(inspected.status, 200)
  const safeStatus = await inspected.json()
  assert.deepEqual(safeStatus, statusDto())
  assert.equal('subscriptionPath' in safeStatus, false)

  const rotated = await fetch(
    `${server.baseUrl}/api/subscription-feeds/slite/rotate`,
    {
      method: 'POST',
      headers: adminHeaders({ 'content-type': 'application/json' }),
      body: '{}',
    },
  )
  assert.equal(rotated.status, 200)
  assert.deepEqual(await rotated.json(), issueDto(NEW_TOKEN))

  const revoked = await fetch(`${server.baseUrl}/api/subscription-feeds/slite`, {
    method: 'DELETE',
    headers: adminHeaders(),
  })
  assert.equal(revoked.status, 204)
  assert.equal(revoked.headers.get('cache-control'), 'no-store')

  await server.close()
  assert.equal(closeCalls, 1)
})

test('SL-03 public GET, HEAD, 304, and failures keep capability responses generic', async (t) => {
  const seen = []
  const gateway = {
    async renderSliteFeed(input) {
      seen.push(input)
      if (input.token === 'X'.repeat(43)) {
        throw new ReferenceFeedGatewayError('not_found')
      }
      const headers = {
        'Cache-Control': 'private, max-age=300, must-revalidate',
        ETag: '"snapshot-hash"',
        'Last-Modified': 'Mon, 13 Jul 2026 11:30:00 GMT',
        'X-NoticePilot-Snapshot-ID': 'feedsnap_reference',
      }
      if (input.ifNoneMatch === '"snapshot-hash"') {
        return { statusCode: 304, headers, body: Buffer.alloc(0) }
      }
      return {
        statusCode: 200,
        headers: {
          ...headers,
          'Content-Type': 'text/calendar; charset=utf-8',
          'Content-Disposition': `inline; filename="${FEED_ID}.ics"`,
          'Set-Cookie': 'must-not-pass=true',
        },
        body: Buffer.from('BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n'),
      }
    },
  }
  const app = createApp(sliteOptions(gateway))
  const server = await startTestServer(app)
  t.after(() => server.close())
  const path = `/calendar/${TOKEN}.ics`

  const rendered = await fetch(`${server.baseUrl}${path}`)
  assert.equal(rendered.status, 200)
  assert.match(rendered.headers.get('content-type') || '', /^text\/calendar/)
  assert.equal(rendered.headers.get('set-cookie'), null)
  assert.match(await rendered.text(), /^BEGIN:VCALENDAR/)

  const head = await fetch(`${server.baseUrl}${path}`, { method: 'HEAD' })
  assert.equal(head.status, 200)
  assert.equal(await head.text(), '')

  const notModified = await fetch(`${server.baseUrl}${path}`, {
    headers: { 'if-none-match': '"snapshot-hash"' },
  })
  assert.equal(notModified.status, 304)
  assert.equal(await notModified.text(), '')

  for (const suffix of [`${'X'.repeat(43)}.ics`, 'bad.ics', `${TOKEN}.ics/extra`]) {
    const response = await fetch(`${server.baseUrl}/calendar/${suffix}`)
    const body = await response.text()
    assert.equal(response.status, 404)
    assert.equal(body, 'not found')
    assert.equal(body.includes(TOKEN), false)
    assert.equal(response.headers.get('cache-control'), 'no-store')
  }
  for (const malformedEncoding of ['%ZZ', '%E0%A4%A']) {
    const response = await fetch(`${server.baseUrl}/calendar/${malformedEncoding}`)
    assert.equal(response.status, 404)
    assert.equal(response.headers.get('cache-control'), 'no-store')
    assert.match(response.headers.get('content-type') || '', /^text\/plain/)
    assert.equal(await response.text(), 'not found')
  }
  assert.deepEqual(seen[0], { token: TOKEN, ifNoneMatch: null })
})

test(
  'SL-04 real S-Lite link survives restart, rotates, and remains revoked after restart',
  { timeout: 120_000 },
  async (t) => {
    const directory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-'))
    const databasePath = join(directory, 'feed.sqlite3')
    t.after(() => rm(directory, { recursive: true, force: true }))
    const options = {
      sliteFeedEnabled: true,
      sliteFeedAdminKey: ADMIN_KEY,
      sliteFeedDatabasePath: databasePath,
      sliteFeedFoundationRoot: FOUNDATION_ROOT,
    }
    bootstrapDatabase(databasePath)

    const first = await startTestServer(createApp(options))
    const created = await fetch(`${first.baseUrl}/api/subscription-feeds/slite`, {
      method: 'POST',
      headers: adminHeaders({ 'content-type': 'application/json' }),
      body: '{}',
    })
    assert.equal(created.status, 201)
    const initialDto = await created.json()
    assert.equal(initialDto.eventCount, 2)
    const duplicateCreate = await fetch(
      `${first.baseUrl}/api/subscription-feeds/slite`,
      {
        method: 'POST',
        headers: adminHeaders({ 'content-type': 'application/json' }),
        body: '{}',
      },
    )
    assert.equal(duplicateCreate.status, 409)
    const initialToken = initialDto.subscriptionPath.split('/').at(-1).slice(0, -4)
    const initialCalendar = await fetch(`${first.baseUrl}${initialDto.subscriptionPath}`)
    assert.equal(initialCalendar.status, 200)
    const initialEtag = initialCalendar.headers.get('etag')
    const initialBody = await initialCalendar.text()
    assert.equal((initialBody.match(/^BEGIN:VEVENT\r?$/gm) || []).length, 2)
    await first.close()

    assert.equal((await stat(databasePath)).mode & 0o077, 0)
    const databaseBytes = await readFile(databasePath)
    assert.equal(databaseBytes.includes(Buffer.from(initialToken)), false)
    assert.equal(databaseBytes.includes(Buffer.from(initialToken.slice(0, 12))), false)

    const second = await startTestServer(createApp(options))
    const restored = await fetch(`${second.baseUrl}${initialDto.subscriptionPath}`)
    assert.equal(restored.status, 200)
    assert.equal(restored.headers.get('etag'), initialEtag)
    const restored304 = await fetch(`${second.baseUrl}${initialDto.subscriptionPath}`, {
      headers: { 'if-none-match': initialEtag },
    })
    assert.equal(restored304.status, 304)

    executeSql(
      databasePath,
      "CREATE TRIGGER reject_slite_update BEFORE UPDATE ON slite_feed BEGIN SELECT RAISE(FAIL, 'injected write failure'); END;",
    )
    const failedRotate = await fetch(
      `${second.baseUrl}/api/subscription-feeds/slite/rotate`,
      {
        method: 'POST',
        headers: adminHeaders({ 'content-type': 'application/json' }),
        body: '{}',
      },
    )
    assert.equal(failedRotate.status, 503)
    assert.equal((await fetch(`${second.baseUrl}${initialDto.subscriptionPath}`)).status, 200)
    executeSql(databasePath, 'DROP TRIGGER reject_slite_update;')

    const rotated = await fetch(
      `${second.baseUrl}/api/subscription-feeds/slite/rotate`,
      {
        method: 'POST',
        headers: adminHeaders({ 'content-type': 'application/json' }),
        body: '{}',
      },
    )
    assert.equal(rotated.status, 200)
    const rotatedDto = await rotated.json()
    assert.equal(rotatedDto.feedId, initialDto.feedId)
    assert.notEqual(rotatedDto.subscriptionPath, initialDto.subscriptionPath)
    assert.equal((await fetch(`${second.baseUrl}${initialDto.subscriptionPath}`)).status, 404)
    assert.equal((await fetch(`${second.baseUrl}${rotatedDto.subscriptionPath}`)).status, 200)

    const revoked = await fetch(`${second.baseUrl}/api/subscription-feeds/slite`, {
      method: 'DELETE',
      headers: adminHeaders(),
    })
    assert.equal(revoked.status, 204)
    await second.close()

    const third = await startTestServer(createApp(options))
    t.after(() => third.close())
    assert.equal((await fetch(`${third.baseUrl}${rotatedDto.subscriptionPath}`)).status, 404)
    const status = await fetch(`${third.baseUrl}/api/subscription-feeds/slite`, {
      headers: adminHeaders(),
    })
    assert.equal(status.status, 200)
    assert.equal((await status.json()).status, 'revoked')

    const reactivated = await fetch(
      `${third.baseUrl}/api/subscription-feeds/slite/rotate`,
      {
        method: 'POST',
        headers: adminHeaders({ 'content-type': 'application/json' }),
        body: '{}',
      },
    )
    assert.equal(reactivated.status, 200)
    const reactivatedDto = await reactivated.json()
    assert.equal(reactivatedDto.feedId, initialDto.feedId)
    assert.equal((await fetch(`${third.baseUrl}${reactivatedDto.subscriptionPath}`)).status, 200)
  },
)

test(
  'SL-05 semantically corrupted persisted rows fail closed',
  { timeout: 120_000 },
  async (t) => {
    const directory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-corrupt-'))
    const databasePath = join(directory, 'feed.sqlite3')
    t.after(() => rm(directory, { recursive: true, force: true }))
    const options = {
      sliteFeedEnabled: true,
      sliteFeedAdminKey: ADMIN_KEY,
      sliteFeedDatabasePath: databasePath,
      sliteFeedFoundationRoot: FOUNDATION_ROOT,
    }
    bootstrapDatabase(databasePath)
    const first = await startTestServer(createApp(options))
    const created = await fetch(`${first.baseUrl}/api/subscription-feeds/slite`, {
      method: 'POST',
      headers: adminHeaders({ 'content-type': 'application/json' }),
      body: '{}',
    })
    assert.equal(created.status, 201)
    const dto = await created.json()
    await first.close()

    executeSql(
      databasePath,
      "PRAGMA ignore_check_constraints=ON; UPDATE slite_feed SET token_fingerprint='000000000000';",
    )
    const corrupted = await startTestServer(createApp(options))
    t.after(() => corrupted.close())
    const status = await fetch(`${corrupted.baseUrl}/api/subscription-feeds/slite`, {
      headers: adminHeaders(),
    })
    assert.equal(status.status, 503)
    assert.equal((await fetch(`${corrupted.baseUrl}${dto.subscriptionPath}`)).status, 503)
    const readiness = await fetch(
      `${corrupted.baseUrl}/api/subscription-feeds/slite/readiness`,
    )
    assert.equal(readiness.status, 503)
    assert.equal(readiness.headers.get('cache-control'), 'no-store')
    assert.deepEqual(await readiness.json(), { status: 'unavailable' })
  },
)

test(
  'SL-06 missing database fails closed without creating files and preserves invalid capability 404',
  { timeout: 120_000 },
  async (t) => {
    const directory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-missing-'))
    const databasePath = join(directory, 'missing', 'feed.sqlite3')
    t.after(() => rm(directory, { recursive: true, force: true }))
    const server = await startTestServer(
      createApp({
        sliteFeedEnabled: true,
        sliteFeedAdminKey: ADMIN_KEY,
        sliteFeedDatabasePath: databasePath,
        sliteFeedFoundationRoot: FOUNDATION_ROOT,
      }),
    )
    t.after(() => server.close())

    for (const [method, suffix, headers, body] of [
      ['GET', '', adminHeaders(), undefined],
      ['POST', '', adminHeaders({ 'content-type': 'application/json' }), '{}'],
      ['POST', '/rotate', adminHeaders({ 'content-type': 'application/json' }), '{}'],
      ['DELETE', '', adminHeaders(), undefined],
    ]) {
      const response = await fetch(`${server.baseUrl}/api/subscription-feeds/slite${suffix}`, {
        method,
        headers,
        body,
      })
      assert.equal(response.status, 503)
    }

    const readiness = await fetch(
      `${server.baseUrl}/api/subscription-feeds/slite/readiness`,
    )
    assert.equal(readiness.status, 503)
    assert.equal(readiness.headers.get('cache-control'), 'no-store')
    assert.deepEqual(await readiness.json(), { status: 'unavailable' })
    assert.equal(
      (await fetch(`${server.baseUrl}/calendar/${TOKEN}.ics`)).status,
      503,
    )
    assert.equal((await fetch(`${server.baseUrl}/calendar/bad.ics`)).status, 404)
    await assert.rejects(stat(join(directory, 'missing')), { code: 'ENOENT' })
  },
)

test(
  'SL-07 bootstrapped empty database is ready and incompatible database is unavailable',
  { timeout: 120_000 },
  async (t) => {
    const directory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-ready-'))
    const databasePath = join(directory, 'feed.sqlite3')
    t.after(() => rm(directory, { recursive: true, force: true }))
    bootstrapDatabase(databasePath)
    const options = {
      sliteFeedEnabled: true,
      sliteFeedAdminKey: ADMIN_KEY,
      sliteFeedDatabasePath: databasePath,
      sliteFeedFoundationRoot: FOUNDATION_ROOT,
    }

    const empty = await startTestServer(createApp(options))
    const ready = await fetch(`${empty.baseUrl}/api/subscription-feeds/slite/readiness`)
    assert.equal(ready.status, 200)
    assert.equal(ready.headers.get('cache-control'), 'no-store')
    assert.deepEqual(await ready.json(), { status: 'ready' })
    const provisioned = await fetch(`${empty.baseUrl}/api/subscription-feeds/slite`, {
      method: 'POST',
      headers: adminHeaders({ 'content-type': 'application/json' }),
      body: '{}',
    })
    assert.equal(provisioned.status, 201)
    await empty.close()

    executeSql(
      databasePath,
      "UPDATE slite_feed SET current_snapshot_id='feedsnap_incompatible';",
    )
    const incompatible = await startTestServer(createApp(options))
    t.after(() => incompatible.close())
    const unavailable = await fetch(
      `${incompatible.baseUrl}/api/subscription-feeds/slite/readiness`,
    )
    assert.equal(unavailable.status, 503)
    assert.equal(unavailable.headers.get('cache-control'), 'no-store')
    assert.deepEqual(await unavailable.json(), { status: 'unavailable' })
  },
)
