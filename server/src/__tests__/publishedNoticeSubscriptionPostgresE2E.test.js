import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { once } from 'node:events'
import { createServer } from 'node:net'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { createApp } from '../index.js'

const DATABASE_URL = process.env.NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL
const ENABLED =
  process.env.NOTICEPILOT_TEST_POSTGRES === 'true' && Boolean(DATABASE_URL)
const RESTART_CONTAINER = process.env.NOTICEPILOT_TEST_POSTGRES_CONTAINER
const RESTART_ENABLED =
  ENABLED &&
  process.env.NOTICEPILOT_TEST_POSTGRES_RESTART === 'true' &&
  RESTART_CONTAINER === 'noticepilot-s68-postgres17-test'
const PYTHON = process.env.NOTICEPILOT_PYTHON || 'python3'
const ADMIN_KEY = 'published-notice-e2e-admin-key-with-at-least-32-bytes'
const SERVER_ENTRY = fileURLToPath(new URL('../index.js', import.meta.url))

function runDatabaseScript(source) {
  const result = spawnSync(PYTHON, ['-B', '-c', source], {
    env: process.env,
    encoding: 'utf8',
  })
  assert.equal(result.status, 0, 'published-notice PostgreSQL E2E database helper failed')
  return result.stdout.trim()
}

function resetSubscriptions() {
  runDatabaseScript(
    "import os,psycopg; c=psycopg.connect(os.environ['NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL']); d=c.execute('SELECT current_database()').fetchone()[0]; v=int(c.execute('SHOW server_version_num').fetchone()[0]); assert d == 'noticepilot_test' and 170000 <= v < 180000; c.execute('TRUNCATE noticepilot.published_notice_feed_registration, noticepilot.subscription_feed, noticepilot.subscription_profile_head, noticepilot.subscription_profile_revision CASCADE'); c.commit(); c.close()",
  )
}

function resetCalendar() {
  runDatabaseScript(
    "import os,psycopg; c=psycopg.connect(os.environ['NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL']); d=c.execute('SELECT current_database()').fetchone()[0]; v=int(c.execute('SHOW server_version_num').fetchone()[0]); assert d == 'noticepilot_test' and 170000 <= v < 180000; c.execute('TRUNCATE noticepilot.published_notice_collection_checkpoint, noticepilot.published_notice_calendar_entry'); c.commit(); c.close()",
  )
}

function prepareDurableFixtures() {
  const packageRoot = new URL(
    '../../../packages/noticepilot-knu-crawler/',
    import.meta.url,
  )
  const source = `
import os
from datetime import date, timedelta
import psycopg
from noticepilot_published_notice_calendar import validate_notice_listing
from persistence.postgres_published_notice_calendar_store import PostgresPublishedNoticeCalendarStore
database_url = os.environ['NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL']
connection = psycopg.connect(database_url)
database = connection.execute('SELECT current_database()').fetchone()[0]
version = int(connection.execute('SHOW server_version_num').fetchone()[0])
assert database == 'noticepilot_test' and 170000 <= version < 180000
connection.execute('TRUNCATE noticepilot.published_notice_collection_checkpoint, noticepilot.published_notice_calendar_entry')
connection.commit()
connection.close()
store = PostgresPublishedNoticeCalendarStore(database_url)
for board_id, count, base_notice_id in (('720', 27, 9000), ('721', 22, 8000)):
    listings = []
    for offset in range(count):
        notice_id = str(base_notice_id + offset)
        published_date = (date(2026, 8, 1) + timedelta(days=offset)).isoformat()
        listings.append(validate_notice_listing({
            'schemaVersion': 'noticepilot.noticeListing.v0.2',
            'institutionId': 'kangwon.ac.kr',
            'boardId': board_id,
            'noticeId': notice_id,
            'title': f'S90 deterministic notice {board_id}-{notice_id}',
            'publishedDate': published_date,
            'detailUrl': f'https://www.kangwon.ac.kr/ko/bbs/{board_id}/detail.do?pstSn={notice_id}',
            'observedAt': '2026-08-17T00:00:00Z',
            'campusLabel': '춘천',
        }))
    store.apply_observations(
        institution_id='kangwon.ac.kr',
        board_id=board_id,
        listings=tuple(listings),
        checkpoint_update=None,
    )
`
  const result = spawnSync(PYTHON, ['-B', '-c', source], {
    env: {
      ...process.env,
      PYTHONDONTWRITEBYTECODE: '1',
      PYTHONPATH: fileURLToPath(packageRoot),
    },
    encoding: 'utf8',
  })
  assert.equal(result.status, 0, result.stderr)
}

function putChuncheonCampusPreference(feedId) {
  const packageRoot = new URL(
    '../../../packages/noticepilot-knu-crawler/',
    import.meta.url,
  )
  const source = `
import os
import json
import psycopg
from noticepilot_published_notice_campus import (
    CAMPUS_PREFERENCE_SCHEMA_VERSION,
    PublishedNoticeCampusPreference,
)
preference = PublishedNoticeCampusPreference(
    schema_version=CAMPUS_PREFERENCE_SCHEMA_VERSION,
    selected_campuses=('chuncheon',),
    include_all=True,
    include_unknown=True,
)
payload = {
    'schemaVersion': preference.schema_version,
    'selectedCampuses': list(preference.selected_campuses),
    'includeAll': preference.include_all,
    'includeUnknown': preference.include_unknown,
}
with psycopg.connect(os.environ['NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL']) as connection:
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(
            '''
            INSERT INTO noticepilot.published_notice_feed_campus_preference_revision (
              feed_id, preference_revision, revision_schema_version,
              preference_schema_version, selected_campuses, include_all,
              include_unknown, preference_payload,
              payload_fingerprint_sha256, created_at
            ) VALUES (%s, 1, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s, %s)
            ''',
            (
                os.environ['NOTICEPILOT_TEST_FEED_ID'],
                'noticepilot.publishedNoticeCampusPreferenceRevision.v0.1',
                preference.schema_version,
                json.dumps(list(preference.selected_campuses)),
                preference.include_all,
                preference.include_unknown,
                json.dumps(payload),
                '0' * 64,
                '2026-08-17T00:00:00Z',
            ),
        )
        cursor.execute(
            '''
            INSERT INTO noticepilot.published_notice_feed_campus_preference_head (
              feed_id, current_revision, updated_at
            ) VALUES (%s, 1, %s)
            ''',
            (
                os.environ['NOTICEPILOT_TEST_FEED_ID'],
                '2026-08-17T00:00:00Z',
            ),
        )
`
  const result = spawnSync(PYTHON, ['-B', '-c', source], {
    env: {
      ...process.env,
      NOTICEPILOT_TEST_FEED_ID: feedId,
      PYTHONDONTWRITEBYTECODE: '1',
      PYTHONPATH: fileURLToPath(packageRoot),
    },
    encoding: 'utf8',
  })
  assert.equal(result.status, 0, result.stderr)
}

function durableCounts() {
  return runDatabaseScript(
    "import json,os,psycopg; c=psycopg.connect(os.environ['NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL']); rows=c.execute(\"SELECT board_id,count(*) FROM noticepilot.published_notice_calendar_entry GROUP BY board_id ORDER BY board_id\").fetchall(); print(json.dumps(rows)); c.close()",
  )
}

function applyDurableRefresh() {
  const packageRoot = new URL(
    '../../../packages/noticepilot-knu-crawler/',
    import.meta.url,
  )
  const source = `
import json
import os
from noticepilot_published_notice_calendar import validate_notice_listing
from persistence.postgres_published_notice_calendar_store import PostgresPublishedNoticeCalendarStore
database_url = os.environ['NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL']
store = PostgresPublishedNoticeCalendarStore(database_url)
listings = (
    validate_notice_listing({
        'schemaVersion': 'noticepilot.noticeListing.v0.2',
        'institutionId': 'kangwon.ac.kr',
        'boardId': '720',
        'noticeId': '9000',
        'title': 'S92 corrected notice 720-9000',
        'publishedDate': '2026-08-30',
        'detailUrl': 'https://kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9000',
        'observedAt': '2026-08-18T00:00:00Z',
        'campusLabel': '춘천',
    }),
    validate_notice_listing({
        'schemaVersion': 'noticepilot.noticeListing.v0.2',
        'institutionId': 'kangwon.ac.kr',
        'boardId': '720',
        'noticeId': '9999',
        'title': 'S92 new notice 720-9999',
        'publishedDate': '2026-08-31',
        'detailUrl': 'https://www.kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9999',
        'observedAt': '2026-08-18T00:00:00Z',
        'campusLabel': '춘천',
    }),
)
result = store.apply_observations(
    institution_id='kangwon.ac.kr',
    board_id='720',
    listings=listings,
    checkpoint_update=None,
)
print(json.dumps({
    'inserted': result.inserted,
    'updated': result.updated,
    'unchanged': result.unchanged,
    'stale': result.stale,
    'conflicts': result.conflicts,
    'preserved': result.preserved,
    'checkpointAdvanced': result.checkpoint_advanced,
}, sort_keys=True, separators=(',', ':')))
`
  const result = spawnSync(PYTHON, ['-B', '-c', source], {
    env: {
      ...process.env,
      PYTHONDONTWRITEBYTECODE: '1',
      PYTHONPATH: fileURLToPath(packageRoot),
    },
    encoding: 'utf8',
  })
  assert.equal(result.status, 0, result.stderr)
  return JSON.parse(result.stdout)
}

function subscriptionPersistenceSnapshot() {
  return JSON.parse(runDatabaseScript(`
import json
import os
import psycopg
connection = psycopg.connect(os.environ['NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL'])
database = connection.execute('SELECT current_database()').fetchone()[0]
version = int(connection.execute('SHOW server_version_num').fetchone()[0])
assert database == 'noticepilot_test' and 170000 <= version < 180000
snapshot = connection.execute("""
SELECT jsonb_build_object(
  'profileRevisions', COALESCE((
    SELECT jsonb_agg(to_jsonb(revision) ORDER BY revision.profile_id, revision.profile_revision)
    FROM noticepilot.subscription_profile_revision AS revision
    WHERE revision.payload->>'schemaVersion' = 'noticepilot.publishedNoticeSubscriptionProfile.v0.1'
  ), '[]'::jsonb),
  'profileHeads', COALESCE((
    SELECT jsonb_agg(to_jsonb(head) ORDER BY head.profile_id)
    FROM noticepilot.subscription_profile_head AS head
    JOIN noticepilot.published_notice_feed_registration AS registration
      ON registration.profile_id = head.profile_id
  ), '[]'::jsonb),
  'feeds', COALESCE((
    SELECT jsonb_agg(to_jsonb(feed) ORDER BY feed.feed_id)
    FROM noticepilot.subscription_feed AS feed
    JOIN noticepilot.published_notice_feed_registration AS registration
      ON registration.feed_id = feed.feed_id
  ), '[]'::jsonb),
  'registrations', COALESCE((
    SELECT jsonb_agg(to_jsonb(registration) ORDER BY registration.feed_id)
    FROM noticepilot.published_notice_feed_registration AS registration
  ), '[]'::jsonb)
)
""").fetchone()[0]
print(json.dumps(snapshot, sort_keys=True, separators=(',', ':')))
connection.close()
`))
}

async function reserveLoopbackPort() {
  const server = createServer()
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const address = server.address()
  assert(address && typeof address !== 'string')
  await new Promise((resolve, reject) => {
    server.close((error) => (error ? reject(error) : resolve()))
  })
  return address.port
}

async function startServerProcess(port) {
  const child = spawn(process.execPath, [SERVER_ENTRY], {
    cwd: fileURLToPath(new URL('../../../', import.meta.url)),
    env: {
      ...process.env,
      HOST: '127.0.0.1',
      PORT: String(port),
      NOTICEPILOT_ENABLE_PUBLISHED_NOTICE_SUBSCRIPTION: 'true',
      NOTICEPILOT_PUBLISHED_NOTICE_ADMIN_KEY: ADMIN_KEY,
      NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL: DATABASE_URL,
      NOTICEPILOT_PYTHON: PYTHON,
      PYTHONDONTWRITEBYTECODE: '1',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  let stdout = ''
  let stderr = ''
  child.stdout.setEncoding('utf8')
  child.stderr.setEncoding('utf8')
  child.stdout.on('data', (chunk) => { stdout += chunk })
  child.stderr.on('data', (chunk) => { stderr += chunk })
  const baseUrl = `http://127.0.0.1:${port}`

  for (let attempt = 0; attempt < 100; attempt += 1) {
    if (child.exitCode !== null) break
    try {
      const response = await fetch(`${baseUrl}/api/health`)
      if (response.status === 200) {
        return {
          baseUrl,
          logs: () => stdout + stderr,
          async close() {
            if (child.exitCode !== null) return
            const exited = once(child, 'exit')
            child.kill('SIGTERM')
            const outcome = await Promise.race([
              exited.then(() => 'exited'),
              delay(5_000, 'timeout'),
            ])
            if (outcome === 'timeout') {
              child.kill('SIGKILL')
              await once(child, 'exit')
              throw new Error('published-notice test server did not stop cleanly')
            }
          },
        }
      }
    } catch {
      // The loopback process may not have bound its port yet.
    }
    await delay(50)
  }
  if (child.exitCode === null) child.kill('SIGKILL')
  throw new Error('published-notice test server did not become ready')
}

async function restartPostgres17Container() {
  assert.equal(RESTART_ENABLED, true)
  const result = spawnSync('docker', ['restart', RESTART_CONTAINER], {
    encoding: 'utf8',
  })
  assert.equal(result.status, 0, 'approved PostgreSQL 17 test container restart failed')
  assert.equal(result.stdout.trim(), RESTART_CONTAINER)

  for (let attempt = 0; attempt < 100; attempt += 1) {
    const ready = spawnSync(
      PYTHON,
      ['-B', '-c', "import os,psycopg; c=psycopg.connect(os.environ['NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL'], connect_timeout=1); assert c.execute('SELECT current_database()').fetchone()[0] == 'noticepilot_test'; assert 170000 <= int(c.execute('SHOW server_version_num').fetchone()[0]) < 180000; c.close()"],
      { env: process.env, encoding: 'utf8' },
    )
    if (ready.status === 0) return
    await delay(100)
  }
  throw new Error('PostgreSQL 17 test container did not become ready after restart')
}

async function start() {
  const app = createApp({
    publishedNoticeSubscriptionEnabled: true,
    publishedNoticeSubscriptionHost: '127.0.0.1',
    publishedNoticeSubscriptionAdminKey: ADMIN_KEY,
    publishedNoticeSubscriptionDatabaseUrl: DATABASE_URL,
  })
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
      await new Promise((resolve, reject) => {
        server.close((error) => (error ? reject(error) : resolve()))
      })
      await app.locals.closeApplication()
    },
  }
}

function eventCount(body) {
  return (body.match(/BEGIN:VEVENT\r\n/g) || []).length
}

function eventBlocks(body) {
  const lines = body.replace(/\r\n[ \t]/g, '').split('\r\n')
  const blocks = []
  let current = null
  for (const line of lines) {
    if (line === 'BEGIN:VEVENT') {
      current = [line]
    } else if (current !== null) {
      current.push(line)
      if (line === 'END:VEVENT') {
        blocks.push(current)
        current = null
      }
    }
  }
  return blocks
}

function eventForNotice(body, noticeId) {
  const suffix = `?pstSn=${noticeId}`
  const block = eventBlocks(body).find((candidate) =>
    candidate.some((line) => line.startsWith('URL:') && line.endsWith(suffix)),
  )
  assert(block, `missing ICS event for notice ${noticeId}`)
  return block
}

function eventValue(block, name) {
  const prefix = `${name}:`
  const line = block.find((candidate) => candidate.startsWith(prefix))
  assert(line, `missing ICS ${name}`)
  return line.slice(prefix.length)
}

test('PN-SUB-E2E-01 six-board profile replacement preserves capability identity before rotation', { skip: !ENABLED, concurrency: false }, async (t) => {
  prepareDurableFixtures()
  assert.equal(durableCounts(), '[["720", 27], ["721", 22]]')
  resetSubscriptions()
  const runtime = await start()
  t.after(async () => {
    await runtime.close()
    resetSubscriptions()
    resetCalendar()
  })
  const adminHeaders = {
    authorization: `Bearer ${ADMIN_KEY}`,
    'content-type': 'application/json',
  }

  let response = await fetch(`${runtime.baseUrl}/api/subscription-feeds/published`, {
    method: 'POST',
    headers: adminHeaders,
    body: JSON.stringify({
      schemaVersion: 'noticepilot.publishedNoticeFeedCreateRequest.v0.1',
      calendarName: '강원대학교 공지',
      selection: { boardIds: ['720', '721'] },
    }),
  })
  assert.equal(response.status, 201)
  const issued = await response.json()
  putChuncheonCampusPreference(issued.feedId)
  assert.match(issued.subscriptionPath, /^\/calendar\/published\/[A-Za-z0-9_-]{32,256}\.ics$/)
  const firstPath = issued.subscriptionPath

  response = await fetch(`${runtime.baseUrl}${firstPath}`)
  assert.equal(response.status, 200)
  let body = await response.text()
  assert.equal(eventCount(body), 49)
  assert.equal((body.match(/\r\nURL:https:\/\/www\.kangwon\.ac\.kr\/ko\/bbs\/720\//g) || []).length, 27)
  assert.equal((body.match(/\r\nURL:https:\/\/www\.kangwon\.ac\.kr\/ko\/bbs\/721\//g) || []).length, 22)

  response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${issued.profileId}/profile`,
    {
      method: 'PUT',
      headers: adminHeaders,
      body: JSON.stringify({
        schemaVersion: 'noticepilot.publishedNoticeProfileReplaceRequest.v0.1',
        expectedProfileRevision: 1,
        calendarName: '강원대학교 학생 공지',
        selection: { boardIds: ['504', '715', '717', '719', '720', '721'] },
      }),
    },
  )
  assert.equal(response.status, 200)
  const replaced = await response.json()
  assert.equal(replaced.profileRevision, 2)
  assert.equal(replaced.feedId, issued.feedId)
  assert.equal(replaced.tokenFingerprint, issued.tokenFingerprint)
  assert.equal(replaced.calendarName, '강원대학교 학생 공지')
  assert.deepEqual(replaced.selection.boardIds, ['504', '715', '717', '719', '720', '721'])
  assert.equal(Object.hasOwn(replaced, 'subscriptionPath'), false)

  response = await fetch(`${runtime.baseUrl}${firstPath}`)
  assert.equal(response.status, 200)
  body = await response.text()
  assert.equal(eventCount(body), 49)
  assert.equal((body.match(/\r\nURL:https:\/\/www\.kangwon\.ac\.kr\/ko\/bbs\/720\//g) || []).length, 27)
  assert.equal((body.match(/\r\nURL:https:\/\/www\.kangwon\.ac\.kr\/ko\/bbs\/721\//g) || []).length, 22)

  response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${issued.profileId}/rotate`,
    { method: 'POST', headers: adminHeaders, body: '{}' },
  )
  assert.equal(response.status, 200)
  const rotated = await response.json()
  assert.equal(rotated.profileId, issued.profileId)
  assert.equal(rotated.feedId, issued.feedId)
  assert.notEqual(rotated.subscriptionPath, firstPath)
  assert.equal((await fetch(`${runtime.baseUrl}${firstPath}`)).status, 404)
  assert.equal((await fetch(`${runtime.baseUrl}${rotated.subscriptionPath}`)).status, 200)

  response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${issued.profileId}`,
    { method: 'DELETE', headers: { authorization: `Bearer ${ADMIN_KEY}` } },
  )
  assert.equal(response.status, 204)
  assert.equal((await fetch(`${runtime.baseUrl}${rotated.subscriptionPath}`)).status, 404)
})

test('PN-SUB-E2E-02 one capability survives real server and PostgreSQL 17 restarts without raw-token persistence or logs', { skip: !RESTART_ENABLED, concurrency: false }, async (t) => {
  prepareDurableFixtures()
  resetSubscriptions()
  const processes = new Set()
  t.after(async () => {
    for (const process of processes) await process.close()
    resetSubscriptions()
    resetCalendar()
  })

  const port = await reserveLoopbackPort()
  const first = await startServerProcess(port)
  processes.add(first)
  const adminHeaders = {
    authorization: `Bearer ${ADMIN_KEY}`,
    'content-type': 'application/json',
  }

  let response = await fetch(`${first.baseUrl}/api/subscription-feeds/published`, {
    method: 'POST',
    headers: adminHeaders,
    body: JSON.stringify({
      schemaVersion: 'noticepilot.publishedNoticeFeedCreateRequest.v0.1',
      calendarName: '강원대학교 공지 재시작 검증',
      selection: { boardIds: ['720', '721'] },
    }),
  })
  assert.equal(response.status, 201)
  const issued = await response.json()
  putChuncheonCampusPreference(issued.feedId)
  const tokenMatch = /^\/calendar\/published\/([A-Za-z0-9_-]{32,256})\.ics$/.exec(
    issued.subscriptionPath,
  )
  assert(tokenMatch)
  const rawToken = tokenMatch[1]

  response = await fetch(`${first.baseUrl}${issued.subscriptionPath}`)
  assert.equal(response.status, 200)
  const initialBody = Buffer.from(await response.arrayBuffer())
  assert.equal(eventCount(initialBody.toString('utf8')), 49)

  response = await fetch(
    `${first.baseUrl}/api/subscription-feeds/published/${issued.profileId}`,
    { headers: { authorization: `Bearer ${ADMIN_KEY}` } },
  )
  assert.equal(response.status, 200)
  const initialStatus = await response.json()
  const initialPersistence = subscriptionPersistenceSnapshot()
  assert.equal(initialPersistence.profileRevisions.length, 1)
  assert.equal(initialPersistence.profileHeads.length, 1)
  assert.equal(initialPersistence.feeds.length, 1)
  assert.equal(initialPersistence.registrations.length, 1)
  assert.equal(initialPersistence.profileHeads[0].profile_id, issued.profileId)
  assert.equal(initialPersistence.feeds[0].feed_id, issued.feedId)
  assert.equal(
    initialPersistence.feeds[0].token_hash_sha256,
    createHash('sha256').update(rawToken, 'utf8').digest('hex'),
  )
  assert.equal(initialPersistence.feeds[0].token_prefix, null)
  assert.equal(JSON.stringify(initialPersistence).includes(rawToken), false)

  await first.close()
  processes.delete(first)
  await restartPostgres17Container()

  const restarted = await startServerProcess(port)
  processes.add(restarted)
  response = await fetch(`${restarted.baseUrl}${issued.subscriptionPath}`)
  assert.equal(response.status, 200)
  assert.deepEqual(Buffer.from(await response.arrayBuffer()), initialBody)

  const restoredHead = await fetch(`${restarted.baseUrl}${issued.subscriptionPath}`, {
    method: 'HEAD',
  })
  assert.equal(restoredHead.status, 200)
  assert.equal(restoredHead.headers.get('content-length'), String(initialBody.length))
  assert.equal((await restoredHead.arrayBuffer()).byteLength, 0)

  response = await fetch(
    `${restarted.baseUrl}/api/subscription-feeds/published/${issued.profileId}`,
    { headers: { authorization: `Bearer ${ADMIN_KEY}` } },
  )
  assert.equal(response.status, 200)
  assert.deepEqual(await response.json(), initialStatus)
  assert.deepEqual(subscriptionPersistenceSnapshot(), initialPersistence)

  await restarted.close()
  processes.delete(restarted)
  const combinedLogs = first.logs() + restarted.logs()
  assert.equal(combinedLogs.includes(rawToken), false)
  assert.equal(combinedLogs.includes(issued.subscriptionPath), false)
})

test('PN-SUB-E2E-03 one capability URL reflects a later durable refresh with stable identity and monotonic sequence', { skip: !ENABLED, concurrency: false }, async (t) => {
  prepareDurableFixtures()
  resetSubscriptions()
  const runtime = await start()
  t.after(async () => {
    await runtime.close()
    resetSubscriptions()
    resetCalendar()
  })
  const adminHeaders = {
    authorization: `Bearer ${ADMIN_KEY}`,
    'content-type': 'application/json',
  }

  let response = await fetch(`${runtime.baseUrl}/api/subscription-feeds/published`, {
    method: 'POST',
    headers: adminHeaders,
    body: JSON.stringify({
      schemaVersion: 'noticepilot.publishedNoticeFeedCreateRequest.v0.1',
      calendarName: '강원대학교 학사 공지 지속 갱신 검증',
      selection: { boardIds: ['720'] },
    }),
  })
  assert.equal(response.status, 201)
  const issued = await response.json()
  putChuncheonCampusPreference(issued.feedId)

  response = await fetch(`${runtime.baseUrl}${issued.subscriptionPath}`)
  assert.equal(response.status, 200)
  const initialBody = await response.text()
  assert.equal(eventCount(initialBody), 27)
  assert.equal(initialBody.includes('/bbs/721/'), false)
  const initialCorrected = eventForNotice(initialBody, '9000')
  const initialUnchanged = eventForNotice(initialBody, '9001')
  assert.equal(eventValue(initialCorrected, 'SEQUENCE'), '0')

  response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${issued.profileId}`,
    { headers: { authorization: `Bearer ${ADMIN_KEY}` } },
  )
  assert.equal(response.status, 200)
  const initialStatus = await response.json()
  const initialSubscription = subscriptionPersistenceSnapshot()

  assert.deepEqual(applyDurableRefresh(), {
    checkpointAdvanced: false,
    conflicts: 0,
    inserted: 1,
    preserved: 26,
    stale: 0,
    unchanged: 0,
    updated: 1,
  })
  assert.equal(durableCounts(), '[["720", 28], ["721", 22]]')

  response = await fetch(`${runtime.baseUrl}${issued.subscriptionPath}`)
  assert.equal(response.status, 200)
  assert.equal(response.headers.get('cache-control'), 'no-store')
  const refreshedBody = await response.text()
  assert.notEqual(refreshedBody, initialBody)
  assert.equal(eventCount(refreshedBody), 28)
  assert.equal(refreshedBody.includes('/bbs/721/'), false)

  const refreshedCorrected = eventForNotice(refreshedBody, '9000')
  const refreshedNew = eventForNotice(refreshedBody, '9999')
  assert.equal(
    eventValue(refreshedCorrected, 'UID'),
    eventValue(initialCorrected, 'UID'),
  )
  assert.equal(eventValue(refreshedCorrected, 'SEQUENCE'), '1')
  assert.equal(eventValue(refreshedCorrected, 'DTSTART;VALUE=DATE'), '20260830')
  assert.equal(eventValue(refreshedCorrected, 'DTEND;VALUE=DATE'), '20260831')
  assert.equal(
    eventValue(refreshedCorrected, 'SUMMARY'),
    '[춘천] S92 corrected notice 720-9000',
  )
  assert.equal(
    eventValue(refreshedCorrected, 'URL'),
    'https://kangwon.ac.kr/ko/bbs/720/detail.do?pstSn=9000',
  )
  assert.equal(eventValue(refreshedNew, 'SEQUENCE'), '0')
  assert.deepEqual(eventForNotice(refreshedBody, '9001'), initialUnchanged)

  response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${issued.profileId}`,
    { headers: { authorization: `Bearer ${ADMIN_KEY}` } },
  )
  assert.equal(response.status, 200)
  assert.deepEqual(await response.json(), initialStatus)
  assert.deepEqual(subscriptionPersistenceSnapshot(), initialSubscription)
})
