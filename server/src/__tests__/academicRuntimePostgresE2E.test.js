import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { createApp } from '../index.js'
import { PythonAcademicRuntimeGateway } from '../services/academicRuntimeGateway.js'

const DATABASE_URL = process.env.NOTICEPILOT_ACADEMIC_DATABASE_URL
const ENABLED = process.env.NOTICEPILOT_TEST_POSTGRES === 'true' && Boolean(DATABASE_URL)
const ADMIN_KEY = 'academic-runtime-e2e-admin-key-with-at-least-32-bytes'
const EVENT_ID = `evt_${'0123456789abcdef'.repeat(2)}`
const REVISION_ID = `evrev_${'fedcba9876543210'.repeat(2)}`
const PYTHON = process.env.NOTICEPILOT_PYTHON || 'python3'
const PROFILE_PATH = new URL(
  '../../../packages/noticepilot-knu-crawler/configs/noticepilot_default_subscription_profiles.v0.1.json',
  import.meta.url,
)

function resetAcademicRuntime() {
  const result = spawnSync(
    PYTHON,
    [
      '-B',
      '-c',
      "import os,sys,psycopg; connection=psycopg.connect(os.environ['NOTICEPILOT_ACADEMIC_DATABASE_URL']); database=connection.execute('SELECT current_database()').fetchone()[0]; assert database == 'noticepilot_test' or database.endswith('_test'); connection.execute('TRUNCATE noticepilot.academic_authority_activation_receipt, noticepilot.academic_authority_source_link, noticepilot.academic_authority_event_identity, noticepilot.academic_calendar_event_head, noticepilot.academic_calendar_event_activation'); connection.commit(); connection.close()",
    ],
    { env: process.env, encoding: 'utf8' },
  )
  assert.equal(result.status, 0, 'academic PostgreSQL test cleanup failed')
}

function resetAcademicDirectFeed() {
  const result = spawnSync(
    PYTHON,
    [
      '-B',
      '-c',
      "import os,psycopg; connection=psycopg.connect(os.environ['NOTICEPILOT_ACADEMIC_DATABASE_URL']); database=connection.execute('SELECT current_database()').fetchone()[0]; assert database == 'noticepilot_test' or database.endswith('_test'); connection.execute('TRUNCATE noticepilot.academic_direct_feed_registration, noticepilot.subscription_feed, noticepilot.academic_subscription_preference, noticepilot.subscription_profile_head, noticepilot.subscription_profile_revision CASCADE'); connection.commit(); connection.close()",
    ],
    { env: process.env, encoding: 'utf8' },
  )
  assert.equal(result.status, 0, 'academic direct-feed PostgreSQL test cleanup failed')
}

function subscriptionProfile() {
  const document = JSON.parse(readFileSync(PROFILE_PATH, 'utf8'))
  const profile = document.profiles[0]
  return {
    ...profile,
    profileId: `subprof_${'a'.repeat(32)}`,
    calendarName: 'NoticePilot academic subscription E2E',
    campusSelection: {
      ...profile.campusSelection,
      selectedCampuses: ['chuncheon'],
      includeAllCampusEvents: false,
      includeUnknownCampusEvents: false,
    },
  }
}

function createDirectFeedApp() {
  const gateway = new PythonAcademicRuntimeGateway({ databaseUrl: DATABASE_URL })
  return createApp({
    academicDirectFeedEnabled: true,
    academicDirectFeedProvisioningEnabled: true,
    academicDirectFeedHost: '127.0.0.1',
    academicRuntimeDatabaseUrl: DATABASE_URL,
    academicRuntimeGateway: gateway,
  })
}

function activationBody() {
  return {
    calendarEvent: {
      schemaVersion: 'noticepilot.calendarEventRegistryEvent.v0.1',
      calendarEventId: EVENT_ID,
      idStrategy: 'registry_assigned_opaque_v0',
      registryId: 'academic-node-e2e',
      canonicalCandidateId: 'cand_academic_node_e2e',
      canonicalSourceNoticeId: 'knu-714-2',
      sourceCandidateIds: ['cand_academic_node_e2e'],
      sourceNoticeIds: ['knu-714-2'],
      relationBasis: 'singleton',
      projection: { title: 'Academic Node E2E' },
      status: 'published',
      revisionNumber: 1,
      sequence: 0,
      activeRevisionId: REVISION_ID,
      version: 1,
      createdAt: '2026-07-22T00:00:00+00:00',
      updatedAt: '2026-07-22T00:00:00+00:00',
      icsUidMigrationPerformed: false,
    },
    revision: {
      schemaVersion: 'noticepilot.calendarEventRevision.v0.1',
      revisionId: REVISION_ID,
      calendarEventId: EVENT_ID,
      revisionNumber: 1,
      sequence: 0,
      kind: 'created',
      sourceCandidateId: 'cand_academic_node_e2e',
      previousRevisionId: null,
      projection: { title: 'Academic Node E2E' },
      active: true,
      recordedAt: '2026-07-22T00:00:00+00:00',
      evidencePairIds: [],
    },
    authority: {
      schemaVersion: 'noticepilot.academicCalendarRevisionAuthority.v0.1',
      calendarEventId: EVENT_ID,
      academicCalendarScopeId: 'chuncheon_samcheok',
      calendarEventRevisionId: REVISION_ID,
      reconciliationDomain: 'official_academic_calendar',
      reviewState: 'auto_confirmed',
      hasValidNormalizedDate: true,
      hasAuthoritativeOperationalDate: true,
      representativeSourceLinkId: `evsrc_${'c'.repeat(32)}`,
      representativeSourcePublicationStatus: 'published_official_url',
    },
    expectedActiveRevisionId: null,
    expectedHeadGeneration: null,
  }
}

async function start(app) {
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

test('AR-E2E-01 Node route reaches Python bridge and PostgreSQL without exposing persistence', { skip: !ENABLED }, async (t) => {
  resetAcademicRuntime()
  t.after(resetAcademicRuntime)
  const gateway = new PythonAcademicRuntimeGateway({ databaseUrl: DATABASE_URL })
  const app = createApp({
    academicRuntimeEnabled: true,
    academicRuntimeAdminKey: ADMIN_KEY,
    academicRuntimeDatabaseUrl: DATABASE_URL,
    academicRuntimeGateway: gateway,
  })
  const runtime = await start(app)
  t.after(() => runtime.close())
  const headers = {
    authorization: `Bearer ${ADMIN_KEY}`,
    'content-type': 'application/json',
  }

  let response = await fetch(`${runtime.baseUrl}/api/internal/academic-events/readiness`)
  assert.equal(response.status, 200)
  assert.deepEqual(await response.json(), { status: 'ready' })

  response = await fetch(`${runtime.baseUrl}/api/internal/academic-events/activate`, {
    method: 'POST', headers, body: JSON.stringify(activationBody()),
  })
  assert.equal(response.status, 201)
  const created = await response.json()
  assert.deepEqual(Object.keys(created).sort(), [
    'activeRevisionId', 'calendarEventId', 'eligibilityDecision',
    'headGeneration', 'schemaVersion', 'status',
  ])
  assert.equal(created.status, 'created')
  assert.equal(created.eligibilityDecision.reason, 'eligible_active_revision_confirmed')

  response = await fetch(`${runtime.baseUrl}/api/internal/academic-events/${EVENT_ID}`, {
    headers: { authorization: `Bearer ${ADMIN_KEY}` },
  })
  assert.equal(response.status, 200)
  const current = await response.json()
  assert.deepEqual(Object.keys(current).sort(), [
    'activeRevisionId', 'calendarEventId', 'eligibilityDecision', 'headGeneration',
  ])
  assert.equal(current.activeRevisionId, REVISION_ID)
  assert.equal('authority' in current, false)
})

test('AR-E2E-02 provisioned academic capability survives application restart', { skip: !ENABLED }, async (t) => {
  resetAcademicDirectFeed()
  const runtimes = new Set()
  t.after(async () => {
    for (const runtime of runtimes) await runtime.close()
    resetAcademicDirectFeed()
  })

  const first = await start(createDirectFeedApp())
  runtimes.add(first)
  const provisioned = await fetch(`${first.baseUrl}/api/subscription-feeds/academic`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({
      schemaVersion: 'noticepilot.academicDirectFeedProvisionRequest.v0.1',
      subscriptionProfile: subscriptionProfile(),
      subscriptionBundles: ['spring_summer'],
    }),
  })
  assert.equal(provisioned.status, 201)
  assert.equal(provisioned.headers.get('cache-control'), 'no-store')
  const capability = await provisioned.json()
  assert.equal(capability.persistsAcrossRestart, true)
  assert.match(
    capability.subscriptionPath,
    /^\/calendar\/postgres\/[A-Za-z0-9_-]{32,256}\.ics$/,
  )

  const initialGet = await fetch(`${first.baseUrl}${capability.subscriptionPath}`)
  assert.equal(initialGet.status, 200)
  assert.equal(initialGet.headers.get('cache-control'), 'no-store')
  const initialBody = Buffer.from(await initialGet.arrayBuffer())
  assert.match(initialBody.toString('utf8'), /^BEGIN:VCALENDAR\r\n/)
  assert.match(initialBody.toString('utf8'), /END:VCALENDAR\r\n$/)

  const initialHead = await fetch(`${first.baseUrl}${capability.subscriptionPath}`, {
    method: 'HEAD',
  })
  assert.equal(initialHead.status, 200)
  assert.equal((await initialHead.arrayBuffer()).byteLength, 0)
  assert.equal(
    initialHead.headers.get('content-length'),
    String(initialBody.length),
  )

  await first.close()
  runtimes.delete(first)
  const restarted = await start(createDirectFeedApp())
  runtimes.add(restarted)
  const restored = await fetch(`${restarted.baseUrl}${capability.subscriptionPath}`)
  assert.equal(restored.status, 200)
  assert.deepEqual(Buffer.from(await restored.arrayBuffer()), initialBody)
})
