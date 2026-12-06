import assert from 'node:assert/strict'
import express from 'express'
import { test } from 'node:test'
import { createAcademicDirectFeedRouter } from '../routes/academicDirectFeedRoutes.js'
import { ReferenceFeedGatewayError } from '../services/referenceFeedGateway.js'
import { createApp } from '../index.js'

const TOKEN = 'T'.repeat(43)
const BODY = Buffer.from('BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n', 'utf8')

async function start(gateway, enabled = true, diagnose) {
  const app = express()
  app.use('/calendar/postgres', createAcademicDirectFeedRouter({ enabled, gateway, diagnose }))
  const server = await new Promise((resolve, reject) => {
    const candidate = app.listen(0, '127.0.0.1')
    candidate.once('error', reject)
    candidate.once('listening', () => resolve(candidate))
  })
  const address = server.address()
  assert(address && typeof address !== 'string')
  return {
    baseUrl: `http://127.0.0.1:${address.port}`,
    close: () => new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve())),
  }
}

test('academic diagnostics distinguish HEAD success, missing feed, and timeout without error text', async (t) => {
  const records = []
  let result = 'success'
  const runtime = await start({
    async renderAcademicDirectFeed() {
      if (result !== 'success') throw new ReferenceFeedGatewayError(result)
      return { body: BODY, eventCount: 0 }
    },
  }, true, (record) => records.push(record))
  t.after(() => runtime.close())
  for (const [outcome, status] of [['success', 200], ['not_found', 404], ['timeout', 503]]) {
    result = outcome
    const response = await fetch(`${runtime.baseUrl}/calendar/postgres/${TOKEN}.ics`, { method: 'HEAD' })
    assert.equal(response.status, status)
    assert.equal((await response.text()).length, 0)
  }
  assert.deepEqual(records.map((r) => [r.route, r.method, r.status, r.reason]), [
    ['academic', 'HEAD', 200, 'success'], ['academic', 'HEAD', 404, 'not_found'], ['academic', 'HEAD', 503, 'timeout'],
  ])
  assert.doesNotMatch(JSON.stringify(records), new RegExp(TOKEN))
})

function assertPublicHeaders(response, { type, length, retryAfter = null }) {
  assert.equal(response.headers.get('content-type'), type)
  assert.equal(response.headers.get('content-length'), String(length))
  assert.equal(response.headers.get('cache-control'), 'no-store')
  assert.equal(response.headers.get('content-security-policy'), "default-src 'none'")
  assert.equal(response.headers.get('referrer-policy'), 'no-referrer')
  assert.equal(response.headers.get('x-content-type-options'), 'nosniff')
  assert.equal(response.headers.has('etag'), false)
  assert.equal(response.headers.has('last-modified'), false)
  assert.equal(response.headers.has('x-noticepilot-snapshot-id'), false)
  assert.equal(response.headers.get('retry-after'), retryAfter)
}

test('AR-DF-RT-01 GET and HEAD preserve direct ICS bytes without representation metadata', async (t) => {
  const runtime = await start({
    async renderAcademicDirectFeed() { return { body: BODY, eventCount: 0 } },
  })
  t.after(() => runtime.close())

  const get = await fetch(`${runtime.baseUrl}/calendar/postgres/${TOKEN}.ics`)
  assert.equal(get.status, 200)
  assert.deepEqual(Buffer.from(await get.arrayBuffer()), BODY)
  assertPublicHeaders(get, { type: 'text/calendar; charset=utf-8', length: BODY.length })
  assert.equal(get.headers.get('content-disposition'), 'inline; filename="noticepilot-academic.ics"')

  const head = await fetch(`${runtime.baseUrl}/calendar/postgres/${TOKEN}.ics`, { method: 'HEAD' })
  assert.equal(head.status, 200)
  assert.equal((await head.arrayBuffer()).byteLength, 0)
  assertPublicHeaders(head, { type: 'text/calendar; charset=utf-8', length: BODY.length })
})

test('AR-DF-RT-02 malformed and absent capabilities are indistinguishable while failures are sanitized', async (t) => {
  const runtime = await start({
    async renderAcademicDirectFeed({ token }) {
      if (token === 'N'.repeat(43)) throw new ReferenceFeedGatewayError('not_found')
      throw new ReferenceFeedGatewayError('integrity_error')
    },
  })
  t.after(() => runtime.close())

  for (const path of [`bad.ics`, `${'N'.repeat(43)}.ics`, `${TOKEN}.ics/more`]) {
    const response = await fetch(`${runtime.baseUrl}/calendar/postgres/${path}`)
    assert.equal(response.status, 404)
    assert.equal(await response.text(), 'not found')
    assertPublicHeaders(response, { type: 'text/plain; charset=utf-8', length: Buffer.byteLength('not found') })
  }
  const unavailable = await fetch(`${runtime.baseUrl}/calendar/postgres/${TOKEN}.ics`)
  assert.equal(unavailable.status, 503)
  assert.equal(await unavailable.text(), 'temporarily unavailable')
  assertPublicHeaders(unavailable, {
    type: 'text/plain; charset=utf-8',
    length: Buffer.byteLength('temporarily unavailable'),
    retryAfter: '300',
  })
})

test('AR-DF-RT-03 unsupported capability methods fail closed before invoking the gateway', async (t) => {
  let calls = 0
  const runtime = await start({ async renderAcademicDirectFeed() { calls += 1 } })
  t.after(() => runtime.close())
  const response = await fetch(`${runtime.baseUrl}/calendar/postgres/${TOKEN}.ics`, { method: 'POST', body: '{bad json' })
  assert.equal(response.status, 404)
  assert.equal(calls, 0)
})

test('AR-DF-RT-04 disabled and invalid gateway results use the same public capability boundary', async (t) => {
  const disabled = await start(null, false)
  t.after(() => disabled.close())
  const disabledResponse = await fetch(`${disabled.baseUrl}/calendar/postgres/${TOKEN}.ics`)
  assert.equal(disabledResponse.status, 404)
  assert.equal(await disabledResponse.text(), 'not found')

  const invalid = await start({ async renderAcademicDirectFeed() { return { body: BODY, eventCount: -1 } } })
  t.after(() => invalid.close())
  const unavailable = await fetch(`${invalid.baseUrl}/calendar/postgres/${TOKEN}.ics`)
  assert.equal(unavailable.status, 503)
  assert.equal(await unavailable.text(), 'temporarily unavailable')
})

test('AR-DF-APP-01 direct-feed startup is loopback-only and does not require the internal admin key', () => {
  assert.throws(
    () => createApp({
      academicDirectFeedEnabled: true,
      academicDirectFeedHost: '0.0.0.0',
      academicRuntimeDatabaseUrl: 'postgresql://unused_test',
    }),
    (error) => error.code === 'ACADEMIC_DIRECT_FEED_LOOPBACK_REQUIRED',
  )
  assert.throws(
    () => createApp({
      academicDirectFeedEnabled: true,
      academicDirectFeedHost: '127.0.0.1',
      academicRuntimeDatabaseUrl: null,
    }),
    (error) => error.code === 'ACADEMIC_RUNTIME_DATABASE_URL_REQUIRED',
  )
  const app = createApp({
    academicDirectFeedEnabled: true,
    academicDirectFeedHost: '127.0.0.1',
    academicRuntimeDatabaseUrl: 'postgresql://unused_test',
    academicRuntimeGateway: { async renderAcademicDirectFeed() { return { body: BODY, eventCount: 0 } } },
  })
  assert.equal(typeof app.locals.closeApplication, 'function')
})

test('AR-DF-APP-02 internal runtime and direct feed share one gateway and capability route precedes JSON parsing', async (t) => {
  let factoryCalls = 0
  let closeCalls = 0
  const gateway = {
    async renderAcademicDirectFeed() { return { body: BODY, eventCount: 0 } },
    async getAcademicRuntimeReadiness() { return { status: 'ready' } },
    async close() { closeCalls += 1 },
  }
  const app = createApp({
    academicRuntimeEnabled: true,
    academicRuntimeAdminKey: 'A'.repeat(43),
    academicDirectFeedEnabled: true,
    academicDirectFeedHost: '127.0.0.1',
    academicRuntimeDatabaseUrl: 'postgresql://unused_test',
    academicRuntimeGatewayFactory() { factoryCalls += 1; return gateway },
  })
  const runtime = await start(app)
  t.after(() => runtime.close())
  const response = await fetch(`${runtime.baseUrl}/calendar/postgres/${TOKEN}.ics`, {
    method: 'POST', body: '{bad json',
  })
  assert.equal(response.status, 404)
  assert.equal(factoryCalls, 1)
  await app.locals.closeApplication()
  assert.equal(closeCalls, 1)
})
