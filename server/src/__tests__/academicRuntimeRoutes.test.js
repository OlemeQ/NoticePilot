import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createApp } from '../index.js'
import { ReferenceFeedGatewayError } from '../services/referenceFeedGateway.js'

const ADMIN_KEY = 'academic-runtime-admin-key-with-at-least-32-bytes'
const EVENT_ID = `evt_${'a'.repeat(32)}`
const REVISION_ID = `evrev_${'b'.repeat(32)}`
const DECISION = {
  schemaVersion: 'noticepilot.academicFeedEligibilityDecision.v0.1',
  eligible: true,
  reason: 'eligible_active_revision_confirmed',
}

function activation(status = 'created') {
  return {
    schemaVersion: 'noticepilot.academicActivationResult.v0.1',
    status,
    calendarEventId: EVENT_ID,
    activeRevisionId: REVISION_ID,
    headGeneration: 1,
    eligibilityDecision: DECISION,
  }
}

function status() {
  return {
    calendarEventId: EVENT_ID,
    activeRevisionId: REVISION_ID,
    headGeneration: 1,
    eligibilityDecision: DECISION,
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

function options(gateway) {
  return {
    academicRuntimeEnabled: true,
    academicRuntimeAdminKey: ADMIN_KEY,
    academicRuntimeDatabaseUrl: 'postgresql://noticepilot_test',
    academicRuntimeGateway: gateway,
  }
}

function headers(extra = {}) {
  return { authorization: `Bearer ${ADMIN_KEY}`, ...extra }
}

test('AR-RT-01 readiness is detail-free and disabled runtime returns 503', async (t) => {
  const disabled = await start(createApp())
  t.after(() => disabled.close())
  let response = await fetch(`${disabled.baseUrl}/api/internal/academic-events/readiness`)
  assert.equal(response.status, 503)
  assert.deepEqual(await response.json(), { status: 'unavailable' })

  const enabled = await start(createApp(options({
    async getAcademicRuntimeReadiness() { return { status: 'ready' } },
  })))
  t.after(() => enabled.close())
  response = await fetch(`${enabled.baseUrl}/api/internal/academic-events/readiness`)
  assert.equal(response.status, 200)
  assert.deepEqual(await response.json(), { status: 'ready' })
})

test('AR-RT-02 administrator guard precedes JSON parsing and enforces request bounds', async (t) => {
  const gateway = {
    async getAcademicRuntimeReadiness() { return { status: 'ready' } },
    async activateAcademicRevision() { return activation() },
    async getAcademicEventStatus() { return status() },
  }
  const runtime = await start(createApp(options(gateway)))
  t.after(() => runtime.close())

  let response = await fetch(`${runtime.baseUrl}/api/internal/academic-events/activate`, {
    method: 'POST',
    body: '{bad json',
  })
  assert.equal(response.status, 401)

  response = await fetch(`${runtime.baseUrl}/api/internal/academic-events/activate`, {
    method: 'POST',
    headers: headers({ 'content-type': 'text/plain' }),
    body: '{}',
  })
  assert.equal(response.status, 400)

  response = await fetch(`${runtime.baseUrl}/api/internal/academic-events/activate`, {
    method: 'POST',
    headers: headers({ 'content-type': 'application/json' }),
    body: JSON.stringify({ x: 'a'.repeat(129 * 1024) }),
  })
  assert.equal(response.status, 413)
  assert.equal(response.headers.get('cache-control'), 'no-store')
})

test('AR-RT-03 activation and status expose strict operator DTOs only', async (t) => {
  const gateway = {
    async getAcademicRuntimeReadiness() { return { status: 'ready' } },
    async activateAcademicRevision() { return activation('created') },
    async getAcademicEventStatus() { return status() },
  }
  const runtime = await start(createApp(options(gateway)))
  t.after(() => runtime.close())
  const body = {
    calendarEvent: {},
    revision: {},
    authority: {},
    expectedActiveRevisionId: null,
    expectedHeadGeneration: null,
  }
  let response = await fetch(`${runtime.baseUrl}/api/internal/academic-events/activate`, {
    method: 'POST',
    headers: headers({ 'content-type': 'application/json' }),
    body: JSON.stringify(body),
  })
  assert.equal(response.status, 201)
  assert.deepEqual(await response.json(), activation())

  response = await fetch(`${runtime.baseUrl}/api/internal/academic-events/${EVENT_ID}`, {
    headers: headers(),
  })
  assert.equal(response.status, 200)
  const returned = await response.json()
  assert.deepEqual(returned, status())
  assert.equal('authority' in returned, false)
  assert.equal('representativeSourceLinkId' in returned, false)
})

test('AR-RT-04 conflict and absent event map without database details', async (t) => {
  const gateway = {
    async getAcademicRuntimeReadiness() { return { status: 'ready' } },
    async activateAcademicRevision() { throw new ReferenceFeedGatewayError('conflict') },
    async getAcademicEventStatus() { throw new ReferenceFeedGatewayError('not_found') },
  }
  const runtime = await start(createApp(options(gateway)))
  t.after(() => runtime.close())
  const body = {
    calendarEvent: {}, revision: {}, authority: {},
    expectedActiveRevisionId: null, expectedHeadGeneration: null,
  }
  let response = await fetch(`${runtime.baseUrl}/api/internal/academic-events/activate`, {
    method: 'POST', headers: headers({ 'content-type': 'application/json' }), body: JSON.stringify(body),
  })
  assert.equal(response.status, 409)
  assert.deepEqual(Object.keys((await response.json()).error).sort(), ['message', 'type'])
  response = await fetch(`${runtime.baseUrl}/api/internal/academic-events/${EVENT_ID}`, { headers: headers() })
  assert.equal(response.status, 404)
})
