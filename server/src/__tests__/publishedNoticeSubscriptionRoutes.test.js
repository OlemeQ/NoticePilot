import assert from 'node:assert/strict'
import { request as httpRequest } from 'node:http'
import { test } from 'node:test'
import { createApp } from '../index.js'
import { ReferenceFeedGatewayError } from '../services/referenceFeedGateway.js'

const ADMIN_KEY = 'published-notice-admin-key-with-at-least-32-bytes'
const PROFILE_ID = `subprof_${'a'.repeat(32)}`
const FEED_ID = `feed_${'b'.repeat(32)}`
const TOKEN = 'T'.repeat(43)
const SEVEN_BOARD_IDS = [
  '504', '715', '717', '719', '720', '721', 'biz-community-notice',
]
const PROVISION = {
  schemaVersion: 'noticepilot.publishedNoticeFeedProvisionResult.v0.1',
  profileId: PROFILE_ID,
  profileRevision: 1,
  feedId: FEED_ID,
  calendarName: '내 공지 일정',
  selection: { boardIds: ['720', '721'] },
  status: 'active',
  tokenFingerprint: '012345abcdef',
  subscriptionPath: `/calendar/published/${TOKEN}.ics`,
  issuedAt: '2026-08-17T00:00:00Z',
  persistsAcrossRestart: true,
}
const STATUS = {
  schemaVersion: 'noticepilot.publishedNoticeFeedStatus.v0.1',
  profileId: PROFILE_ID,
  profileRevision: 1,
  feedId: FEED_ID,
  calendarName: '내 공지 일정',
  selection: { boardIds: ['720', '721'] },
  status: 'active',
  tokenFingerprint: '012345abcdef',
  createdAt: '2026-08-17T00:00:00Z',
  updatedAt: '2026-08-17T00:00:00Z',
  tokenRotatedAt: '2026-08-17T00:00:00Z',
  persistsAcrossRestart: true,
}
const SEVEN_PROVISION = {
  ...PROVISION,
  profileRevision: 2,
  calendarName: '강원대학교 학생 공지',
  selection: { boardIds: SEVEN_BOARD_IDS },
}

async function start(gateway, options = {}) {
  const app = createApp({
    publishedNoticeSubscriptionEnabled: true,
    publishedNoticeSubscriptionHost: '127.0.0.1',
    publishedNoticeSubscriptionAdminKey: ADMIN_KEY,
    publishedNoticeSubscriptionDatabaseUrl: 'postgresql://unused_test',
    publishedNoticeSubscriptionGateway: gateway,
    ...options,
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

async function rawRequest(baseUrl, { path, method = 'POST', host = 'localhost', body = '', headers = {} }) {
  const target = new URL(baseUrl)
  return new Promise((resolve, reject) => {
    const request = httpRequest({
      hostname: target.hostname,
      port: target.port,
      path,
      method,
      headers: {
        host,
        'content-length': String(Buffer.byteLength(body)),
        ...headers,
      },
    }, async (response) => {
      resolve({
        status: response.statusCode,
        headers: response.headers,
        body: await new Response(response).text(),
      })
    })
    request.once('error', reject)
    request.end(body)
  })
}

test('calendar diagnostics record timeout and successful retry without capabilities or changing HTTP contracts', async (t) => {
  const records = []
  let fail = true
  const service = await start({
    async renderPublishedNoticeFeed() {
      if (fail) throw new ReferenceFeedGatewayError('timeout')
      return { body: Buffer.from('BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n'), eventCount: 0 }
    },
  }, { calendarDiagnostics: (record) => records.push(record) })
  t.after(() => service.close())
  const request = { path: `/calendar/published/${TOKEN}.ics`, method: 'GET',
    headers: { Authorization: 'SECRET', Cookie: 'SECRET', Referer: 'https://secret.example/' } }
  const failed = await rawRequest(service.baseUrl, request)
  assert.equal(failed.status, 503)
  assert.equal(failed.headers['retry-after'], '300')
  fail = false
  const success = await rawRequest(service.baseUrl, request)
  assert.equal(success.status, 200)
  assert.deepEqual(records.map((r) => [r.event, r.status, r.reason]), [
    ['request_finished', 503, 'timeout'], ['request_finished', 200, 'success'],
  ])
  assert.ok(records.every((r) => Number.isFinite(r.durationMs) && r.durationMs >= 0))
  assert.doesNotMatch(JSON.stringify(records), new RegExp(`${TOKEN}|SECRET|secret.example|BEGIN:VCALENDAR`))
})

test('a failing diagnostic sink cannot turn a successful feed into an HTTP error', async (t) => {
  const runtime = await start({ async renderPublishedNoticeFeed() {
    return { body: Buffer.from('BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n'), eventCount: 0 }
  } }, { calendarDiagnostics() { throw new Error('disk unavailable') } })
  t.after(() => runtime.close())
  const response = await rawRequest(runtime.baseUrl, { path: `/calendar/published/${TOKEN}.ics`, method: 'GET' })
  assert.equal(response.status, 200)
  assert.equal(response.body, 'BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n')
})

test('disconnected calendar client records one abort even if the pending feed later completes', async (t) => {
  let entered, release, diagnosed
  const gatewayEntered = new Promise((resolve) => { entered = resolve })
  const pending = new Promise((resolve) => { release = resolve })
  const aborted = new Promise((resolve) => { diagnosed = resolve })
  const records = []
  const runtime = await start({ async renderPublishedNoticeFeed() {
    entered()
    await pending
    return { body: Buffer.from('BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n'), eventCount: 0 }
  } }, { calendarDiagnostics(record) { records.push(record); diagnosed() } })
  t.after(() => { release(); return runtime.close() })
  const request = httpRequest(`${runtime.baseUrl}/calendar/published/${TOKEN}.ics`)
  request.on('error', () => {})
  request.end()
  await gatewayEntered
  request.destroy()
  await aborted
  release()
  await new Promise((resolve) => setImmediate(resolve))
  assert.equal(records.length, 1)
  assert.equal(records[0].event, 'request_aborted')
  assert.equal(records[0].reason, 'client_closed')
  assert.equal(records[0].status, 0)
})

test('PN-SUB-RT-01 authenticated create returns the strict one-time provision DTO', async (t) => {
  let received = null
  const gateway = {
    async createPublishedNoticeSubscription(value) {
      received = value
      return SEVEN_PROVISION
    },
  }
  const runtime = await start(gateway)
  t.after(() => runtime.close())

  const response = await fetch(`${runtime.baseUrl}/api/subscription-feeds/published`, {
    method: 'POST',
    headers: {
      authorization: `Bearer ${ADMIN_KEY}`,
      'content-type': 'application/json',
    },
    body: JSON.stringify({
      schemaVersion: 'noticepilot.publishedNoticeFeedCreateRequest.v0.1',
      calendarName: '강원대학교 학생 공지',
      selection: { boardIds: SEVEN_BOARD_IDS },
    }),
  })

  assert.equal(response.status, 201)
  assert.deepEqual(await response.json(), SEVEN_PROVISION)
  assert.deepEqual(received, {
    calendarName: '강원대학교 학생 공지',
    boardIds: SEVEN_BOARD_IDS,
  })
  assert.equal(response.headers.get('cache-control'), 'no-store')
  assert.equal(response.headers.has('etag'), false)
})

test('PN-SUB-RT-09 invalid board sets and order fail before gateway work', async (t) => {
  let calls = 0
  const runtime = await start({
    async createPublishedNoticeSubscription() {
      calls += 1
      return PROVISION
    },
  })
  t.after(() => runtime.close())

  for (const boardIds of [
    [],
    ['721', '720'],
    ['720', '720'],
    ['716'],
    ['718'],
    ['999'],
    [720],
    [...SEVEN_BOARD_IDS, '722'],
  ]) {
    const response = await fetch(`${runtime.baseUrl}/api/subscription-feeds/published`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${ADMIN_KEY}`,
        'content-type': 'application/json',
      },
      body: JSON.stringify({
        schemaVersion: 'noticepilot.publishedNoticeFeedCreateRequest.v0.1',
        calendarName: '강원대학교 학생 공지',
        selection: { boardIds },
      }),
    })
    assert.equal(response.status, 400)

    const replacement = await fetch(
      `${runtime.baseUrl}/api/subscription-feeds/published/${PROFILE_ID}/profile`,
      {
        method: 'PUT',
        headers: {
          authorization: `Bearer ${ADMIN_KEY}`,
          'content-type': 'application/json',
        },
        body: JSON.stringify({
          schemaVersion: 'noticepilot.publishedNoticeProfileReplaceRequest.v0.1',
          expectedProfileRevision: 1,
          calendarName: '강원대학교 학생 공지',
          selection: { boardIds },
        }),
      },
    )
    assert.equal(replacement.status, 400)
  }
  const extraSelectionKey = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published`,
    {
      method: 'POST',
      headers: {
        authorization: `Bearer ${ADMIN_KEY}`,
        'content-type': 'application/json',
      },
      body: JSON.stringify({
        schemaVersion: 'noticepilot.publishedNoticeFeedCreateRequest.v0.1',
        calendarName: '강원대학교 학생 공지',
        selection: { boardIds: SEVEN_BOARD_IDS, extra: true },
      }),
    },
  )
  assert.equal(extraSelectionKey.status, 400)
  assert.equal(calls, 0)
})

test('PN-SUB-RT-02 status, profile replacement, rotation, and revocation keep one profile and feed', async (t) => {
  const replaced = {
    ...STATUS,
    profileRevision: 2,
    calendarName: '강원대학교 학생 공지',
    selection: { boardIds: SEVEN_BOARD_IDS },
    updatedAt: '2026-08-17T01:00:00Z',
  }
  const rotated = {
    ...PROVISION,
    profileRevision: 2,
    calendarName: replaced.calendarName,
    selection: replaced.selection,
    tokenFingerprint: 'fedcba987654',
    subscriptionPath: `/calendar/published/${'R'.repeat(43)}.ics`,
    issuedAt: '2026-08-17T02:00:00Z',
  }
  let replaceRequest = null
  const gateway = {
    async getPublishedNoticeSubscriptionStatus() {
      return STATUS
    },
    async replacePublishedNoticeSubscriptionProfile(request) {
      replaceRequest = request
      return replaced
    },
    async rotatePublishedNoticeSubscriptionCapability() {
      return rotated
    },
    async revokePublishedNoticeSubscription() {
      return { ...replaced, status: 'revoked', updatedAt: '2026-08-17T03:00:00Z' }
    },
  }
  const runtime = await start(gateway)
  t.after(() => runtime.close())
  const authorization = { authorization: `Bearer ${ADMIN_KEY}` }

  let response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${PROFILE_ID}`,
    { headers: authorization },
  )
  assert.equal(response.status, 200)
  assert.deepEqual(await response.json(), STATUS)
  assert.equal(response.headers.get('cache-control'), 'no-store')

  response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${PROFILE_ID}/profile`,
    {
      method: 'PUT',
      headers: { ...authorization, 'content-type': 'application/json' },
      body: JSON.stringify({
        schemaVersion: 'noticepilot.publishedNoticeProfileReplaceRequest.v0.1',
        expectedProfileRevision: 1,
        calendarName: '강원대학교 학생 공지',
        selection: { boardIds: SEVEN_BOARD_IDS },
      }),
    },
  )
  assert.equal(response.status, 200)
  assert.deepEqual(await response.json(), replaced)
  assert.deepEqual(replaceRequest, {
    profileId: PROFILE_ID,
    expectedProfileRevision: 1,
    calendarName: '강원대학교 학생 공지',
    boardIds: SEVEN_BOARD_IDS,
  })

  response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${PROFILE_ID}/rotate`,
    {
      method: 'POST',
      headers: { ...authorization, 'content-type': 'application/json' },
      body: '{}',
    },
  )
  assert.equal(response.status, 200)
  assert.deepEqual(await response.json(), rotated)

  response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${PROFILE_ID}`,
    { method: 'DELETE', headers: authorization },
  )
  assert.equal(response.status, 204)
  assert.equal((await response.arrayBuffer()).byteLength, 0)
})

test('PN-SUB-RT-03 startup and request guards fail closed before parsing or gateway work', async (t) => {
  assert.throws(
    () => createApp({
      publishedNoticeSubscriptionEnabled: true,
      publishedNoticeSubscriptionHost: '0.0.0.0',
      publishedNoticeSubscriptionAdminKey: ADMIN_KEY,
      publishedNoticeSubscriptionDatabaseUrl: 'postgresql://unused_test',
    }),
    (error) => error.code === 'PUBLISHED_NOTICE_SUBSCRIPTION_LOOPBACK_REQUIRED',
  )
  assert.throws(
    () => createApp({
      publishedNoticeSubscriptionEnabled: true,
      publishedNoticeSubscriptionHost: '127.0.0.1',
      publishedNoticeSubscriptionAdminKey: 'short',
      publishedNoticeSubscriptionDatabaseUrl: 'postgresql://unused_test',
    }),
    (error) => error.code === 'PUBLISHED_NOTICE_SUBSCRIPTION_ADMIN_KEY_REQUIRED',
  )
  assert.throws(
    () => createApp({
      publishedNoticeSubscriptionEnabled: true,
      publishedNoticeSubscriptionHost: '127.0.0.1',
      publishedNoticeSubscriptionAdminKey: ADMIN_KEY,
      publishedNoticeSubscriptionDatabaseUrl: null,
    }),
    (error) => error.code === 'PUBLISHED_NOTICE_SUBSCRIPTION_DATABASE_URL_REQUIRED',
  )

  let calls = 0
  const runtime = await start({
    async createPublishedNoticeSubscription() {
      calls += 1
      return PROVISION
    },
  })
  t.after(() => runtime.close())
  const path = '/api/subscription-feeds/published'

  let response = await rawRequest(runtime.baseUrl, {
    path,
    host: 'evil.example',
    body: '{bad',
    headers: { 'content-type': 'application/json' },
  })
  assert.equal(response.status, 404)
  assert.equal(response.body, 'not found')

  response = await rawRequest(runtime.baseUrl, {
    path,
    body: '{bad',
    headers: { 'content-type': 'application/json' },
  })
  assert.equal(response.status, 401)
  assert.equal(response.headers['www-authenticate'], 'Bearer')

  response = await rawRequest(runtime.baseUrl, {
    path,
    body: JSON.stringify({ unexpected: true }),
    headers: {
      authorization: `Bearer ${ADMIN_KEY}`,
      'content-type': 'application/json',
    },
  })
  assert.equal(response.status, 400)

  response = await rawRequest(runtime.baseUrl, {
    path,
    body: JSON.stringify({ value: 'a'.repeat(17 * 1024) }),
    headers: {
      authorization: `Bearer ${ADMIN_KEY}`,
      'content-type': 'application/json',
    },
  })
  assert.equal(response.status, 413)
  assert.equal(response.headers['cache-control'], 'no-store')
  assert.equal(calls, 0)
})

test('PN-SUB-RT-04 gateway errors are stable and redacted, while revoke remains idempotent', async (t) => {
  const gateway = {
    async getPublishedNoticeSubscriptionStatus() {
      throw new ReferenceFeedGatewayError('not_found')
    },
    async replacePublishedNoticeSubscriptionProfile() {
      throw new ReferenceFeedGatewayError('conflict')
    },
    async rotatePublishedNoticeSubscriptionCapability() {
      throw new ReferenceFeedGatewayError('unavailable')
    },
    async revokePublishedNoticeSubscription() {
      throw new ReferenceFeedGatewayError('not_found')
    },
  }
  const runtime = await start(gateway)
  t.after(() => runtime.close())
  const authorization = { authorization: `Bearer ${ADMIN_KEY}` }

  let response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${PROFILE_ID}`,
    { headers: authorization },
  )
  assert.equal(response.status, 404)
  assert.deepEqual(await response.json(), {
    error: {
      type: 'published_notice_subscription_not_found',
      message: 'The published-notice subscription does not exist.',
    },
  })

  response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${PROFILE_ID}/profile`,
    {
      method: 'PUT',
      headers: { ...authorization, 'content-type': 'application/json' },
      body: JSON.stringify({
        schemaVersion: 'noticepilot.publishedNoticeProfileReplaceRequest.v0.1',
        expectedProfileRevision: 1,
        calendarName: '충돌',
        selection: { boardIds: ['720'] },
      }),
    },
  )
  assert.equal(response.status, 409)
  assert.equal((await response.json()).error.type, 'published_notice_subscription_conflict')

  response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${PROFILE_ID}/rotate`,
    {
      method: 'POST',
      headers: { ...authorization, 'content-type': 'application/json' },
      body: '{}',
    },
  )
  assert.equal(response.status, 503)
  assert.equal(response.headers.get('retry-after'), '300')
  assert.doesNotMatch(await response.text(), /password|postgresql|SQL|token/i)

  response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${PROFILE_ID}`,
    { method: 'DELETE', headers: authorization },
  )
  assert.equal(response.status, 204)
})

test('PN-SUB-RT-05 capability GET and HEAD preserve exact ICS bytes without cache validators', async (t) => {
  const body = Buffer.from('BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n', 'utf8')
  const runtime = await start({
    async renderPublishedNoticeFeed() {
      return { body, eventCount: 49 }
    },
  })
  t.after(() => runtime.close())
  const url = `${runtime.baseUrl}/calendar/published/${TOKEN}.ics`

  const get = await fetch(url)
  assert.equal(get.status, 200)
  assert.deepEqual(Buffer.from(await get.arrayBuffer()), body)
  assert.equal(get.headers.get('content-type'), 'text/calendar; charset=utf-8')
  assert.equal(get.headers.get('content-length'), String(body.length))
  assert.equal(get.headers.get('content-disposition'), 'inline; filename="noticepilot-published.ics"')
  assert.equal(get.headers.get('cache-control'), 'no-store')
  assert.equal(get.headers.has('etag'), false)
  assert.equal(get.headers.has('last-modified'), false)
  assert.equal(get.headers.has('x-noticepilot-snapshot-id'), false)

  const head = await fetch(url, { method: 'HEAD' })
  assert.equal(head.status, 200)
  assert.equal((await head.arrayBuffer()).byteLength, 0)
  assert.equal(head.headers.get('content-length'), String(body.length))
  assert.equal(head.headers.get('cache-control'), 'no-store')
})

test('PN-SUB-RT-06 public failures are indistinguishable and unsupported methods fail before gateway work', async (t) => {
  let calls = 0
  const runtime = await start({
    async renderPublishedNoticeFeed({ token }) {
      calls += 1
      if (token === 'N'.repeat(43)) {
        throw new ReferenceFeedGatewayError('not_found')
      }
      throw new ReferenceFeedGatewayError('integrity_error')
    },
  })
  t.after(() => runtime.close())

  for (const path of [
    'bad.ics',
    `${'N'.repeat(43)}.ics`,
    `${TOKEN}.ics/more`,
    `${TOKEN}.ics?token=${'Q'.repeat(43)}`,
    `%54${'T'.repeat(42)}.ics`,
  ]) {
    const response = await fetch(`${runtime.baseUrl}/calendar/published/${path}`)
    assert.equal(response.status, 404)
    assert.equal(await response.text(), 'not found')
    assert.equal(response.headers.get('cache-control'), 'no-store')
  }
  assert.equal(calls, 1)

  const unavailable = await fetch(
    `${runtime.baseUrl}/calendar/published/${TOKEN}.ics`,
  )
  assert.equal(unavailable.status, 503)
  assert.equal(await unavailable.text(), 'temporarily unavailable')
  assert.equal(unavailable.headers.get('retry-after'), '300')

  const unsupported = await fetch(
    `${runtime.baseUrl}/calendar/published/${TOKEN}.ics`,
    { method: 'POST', body: '{bad json' },
  )
  assert.equal(unsupported.status, 404)
  assert.equal(await unsupported.text(), 'not found')
  assert.equal(calls, 2)
})

test('PN-SUB-APP-01 createApp owns one persistent published-notice gateway', async () => {
  let factoryCalls = 0
  let closeCalls = 0
  const gateway = {
    async createPublishedNoticeSubscription() {
      return PROVISION
    },
    async close() {
      closeCalls += 1
    },
  }
  const runtime = await start(undefined, {
    publishedNoticeSubscriptionGatewayFactory() {
      factoryCalls += 1
      return gateway
    },
  })
  try {
    const response = await fetch(`${runtime.baseUrl}/api/subscription-feeds/published`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${ADMIN_KEY}`,
        'content-type': 'application/json',
      },
      body: JSON.stringify({
        schemaVersion: 'noticepilot.publishedNoticeFeedCreateRequest.v0.1',
        calendarName: '내 공지 일정',
        selection: { boardIds: ['720', '721'] },
      }),
    })
    assert.equal(response.status, 201)
    assert.equal(factoryCalls, 1)
  } finally {
    await runtime.close()
  }
  assert.equal(closeCalls, 1)
})

test('PN-SUB-RT-07 unsupported operator paths fail closed before global JSON parsing', async (t) => {
  let calls = 0
  const runtime = await start({
    async getPublishedNoticeSubscriptionStatus() {
      calls += 1
      return STATUS
    },
  })
  t.after(() => runtime.close())

  const response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${PROFILE_ID}`,
    {
      method: 'POST',
      headers: { authorization: `Bearer ${ADMIN_KEY}` },
      body: '{bad json',
    },
  )
  assert.equal(response.status, 404)
  assert.deepEqual(await response.json(), {
    error: {
      type: 'published_notice_subscription_not_found',
      message: 'The published-notice subscription does not exist.',
    },
  })
  assert.equal(response.headers.get('cache-control'), 'no-store')
  assert.equal(calls, 0)
})

test('PN-SUB-RT-08 an enabled operator surface without a gateway reports unavailable', async (t) => {
  const runtime = await start(null, {
    publishedNoticeSubscriptionGatewayFactory: () => null,
  })
  t.after(() => runtime.close())

  const response = await fetch(
    `${runtime.baseUrl}/api/subscription-feeds/published/${PROFILE_ID}`,
    { headers: { authorization: `Bearer ${ADMIN_KEY}` } },
  )
  assert.equal(response.status, 503)
  assert.equal(response.headers.get('retry-after'), '300')
  assert.equal((await response.json()).error.type, 'published_notice_subscription_unavailable')
})
