import assert from 'node:assert/strict'
import express from 'express'
import { request as httpRequest } from 'node:http'
import { test } from 'node:test'
import { createAcademicDirectFeedProvisionRouter } from '../routes/academicDirectFeedProvisionRoutes.js'
import { createGlobalFixedWindowLimiter } from '../services/publicAcademicProvisionLimiter.js'
import { ReferenceFeedGatewayError } from '../services/referenceFeedGateway.js'
import { createApp } from '../index.js'

const RESULT = { schemaVersion: 'noticepilot.academicDirectFeedProvisionResult.v0.1', profileId: `subprof_${'f'.repeat(32)}`, profileRevision: 1, calendarName: '강원대학교 학사일정', status: 'active', tokenFingerprint: '012345abcdef', subscriptionPath: `/calendar/postgres/${'T'.repeat(43)}.ics`, subscribedAt: '2026-07-28T00:00:00Z', persistsAcrossRestart: true }
const REQUEST = { schemaVersion: 'noticepilot.academicDirectFeedProvisionRequest.v0.1', subscriptionProfile: { profileId: RESULT.profileId }, subscriptionBundles: ['spring_summer'] }
function requestWithCampuses(selectedCampuses) { return { ...REQUEST, subscriptionProfile: { ...REQUEST.subscriptionProfile, campusSelection: { selectedCampuses } } } }
async function start(gateway, { enabled = true, publicBetaEnabled, provisioningLimiter = createGlobalFixedWindowLimiter({ now: () => 0 }) } = {}) { const app = express(); app.use('/api/subscription-feeds', createAcademicDirectFeedProvisionRouter({ enabled, gateway, publicBetaEnabled, provisioningLimiter })); const server = await new Promise((resolve, reject) => { const x = app.listen(0, '127.0.0.1'); x.once('error', reject); x.once('listening', () => resolve(x)) }); const a = server.address(); return { baseUrl: `http://127.0.0.1:${a.port}`, close: () => new Promise((resolve, reject) => server.close((e) => e ? reject(e) : resolve())) } }
async function startRouter(router) { const app = express(); app.use('/api/subscription-feeds', router); const server = await new Promise((resolve, reject) => { const x = app.listen(0, '127.0.0.1'); x.once('error', reject); x.once('listening', () => resolve(x)) }); const a = server.address(); return { baseUrl: `http://127.0.0.1:${a.port}`, close: () => new Promise((resolve, reject) => server.close((e) => e ? reject(e) : resolve())) } }
async function startApp(gateway, options = {}) { const app = createApp({ academicDirectFeedEnabled: true, academicDirectFeedProvisioningEnabled: true, academicDirectFeedHost: '127.0.0.1', academicRuntimeDatabaseUrl: 'postgresql://unused_test', academicRuntimeGateway: gateway, academicProvisioningLimiter: createGlobalFixedWindowLimiter({ now: () => 0 }), ...options }); const server = await new Promise((resolve, reject) => { const x = app.listen(0, '127.0.0.1'); x.once('error', reject); x.once('listening', () => resolve(x)) }); const a = server.address(); return { baseUrl: `http://127.0.0.1:${a.port}`, async close() { await new Promise((resolve, reject) => server.close((e) => e ? reject(e) : resolve())); await app.locals.closeApplication() } } }
function headers() { return { 'content-type': 'application/json', host: 'localhost' } }
async function rawRequest(baseUrl, host, body, contentType = 'application/json') { const target = new URL(baseUrl); return new Promise((resolve, reject) => { const request = httpRequest({ hostname: target.hostname, port: target.port, path: '/api/subscription-feeds/academic', method: 'POST', headers: { host, 'content-type': contentType, 'content-length': String(Buffer.byteLength(body)) } }, async (response) => resolve({ status: response.statusCode, headers: response.headers, body: await new Response(response).text() })); request.once('error', reject); request.end(body) }) }
function assertExplicitJson(response, status, value) { const body = JSON.stringify(value); assert.equal(response.status, status); assert.equal(response.body, body); assert.equal(response.headers['content-length'], String(Buffer.byteLength(body))); assert.equal(response.headers.etag, undefined); assert.equal(response.headers['last-modified'], undefined); assert.equal(response.headers['x-noticepilot-snapshot-id'], undefined); assert.equal(response.headers['cache-control'], 'no-store') }
test('AR-DF-PROV-RT-01 loopback POST returns an explicit strict 201 DTO', async (t) => { const runtime = await start({ async provisionAcademicDirectFeed() { return RESULT } }); t.after(() => runtime.close()); const response = await fetch(`${runtime.baseUrl}/api/subscription-feeds/academic`, { method: 'POST', headers: headers(), body: JSON.stringify(REQUEST) }); assert.equal(response.status, 201); assert.deepEqual(await response.json(), RESULT); assert.equal(response.headers.get('cache-control'), 'no-store'); assert.equal(response.headers.has('etag'), false); assert.equal(response.headers.get('content-length'), String(Buffer.byteLength(JSON.stringify(RESULT)))) })
test('AR-DF-PROV-RT-02 raw Host guard accepts loopback forms and rejects every hostile form before parsing', async (t) => { let calls = 0; const runtime = await start({ async provisionAcademicDirectFeed() { calls += 1; return RESULT } }); t.after(() => runtime.close()); const port = new URL(runtime.baseUrl).port; for (const host of [`localhost:${port}`, `LOCALHOST:${port}`, `127.0.0.1:${port}`, `127.8.9.10:${port}`, `[::1]:${port}`]) assert.equal((await rawRequest(runtime.baseUrl, host, JSON.stringify(REQUEST))).status, 201); for (const host of [`evil.example:${port}`, '127.0.0.1.evil.example', `localhost.`, `user@localhost:${port}`, 'malformed host', '127.999.999.999']) { const response = await rawRequest(runtime.baseUrl, host, '{bad'); assert.equal(response.status, 404); assert.equal(response.body, 'not found') } assert.equal(calls, 5) })
test('AR-DF-PROV-RT-03 provisioning startup requires rendering', () => { assert.throws(() => createApp({ academicDirectFeedProvisioningEnabled: true, academicRuntimeDatabaseUrl: 'postgresql://unused_test' }), (error) => error.code === 'ACADEMIC_DIRECT_FEED_PROVISIONING_REQUIRES_RENDERING') })
test('AR-DF-PROV-RT-04 createApp preserves Task 8 parser boundaries and explicit error serialization', async (t) => { const runtime = await startApp({ async provisionAcademicDirectFeed() { return RESULT }, async close() {} }); t.after(() => runtime.close()); const malformed = await rawRequest(runtime.baseUrl, 'localhost', '{bad'); assertExplicitJson(malformed, 400, { error: { type: 'invalid_request', message: 'Request body has an invalid academic direct-feed provisioning shape.' } }); const oversized = await rawRequest(runtime.baseUrl, 'localhost', JSON.stringify({ payload: 'a'.repeat(17 * 1024) })); assertExplicitJson(oversized, 413, { error: { type: 'request_too_large', message: 'Request body exceeds the allowed size limit.' } }) })
test('AR-DF-PROV-RT-05 request and gateway failures have Task 8 responses without retries', async (t) => { let calls = 0; const runtime = await start({ async provisionAcademicDirectFeed() { calls += 1; throw new ReferenceFeedGatewayError('conflict') } }); t.after(() => runtime.close()); const wrongType = await rawRequest(runtime.baseUrl, 'localhost', JSON.stringify(REQUEST), 'text/plain'); assertExplicitJson(wrongType, 400, { error: { type: 'invalid_request', message: 'Request body has an invalid academic direct-feed provisioning shape.' } }); const conflict = await rawRequest(runtime.baseUrl, 'localhost', JSON.stringify(REQUEST)); assertExplicitJson(conflict, 409, { error: { type: 'academic_direct_feed_conflict', message: 'The academic direct feed conflicts with existing profile state.' } }); assert.equal(calls, 1); const unavailable = await start({ async provisionAcademicDirectFeed() { throw new ReferenceFeedGatewayError('unavailable') } }); t.after(() => unavailable.close()); const response = await rawRequest(unavailable.baseUrl, 'localhost', JSON.stringify(REQUEST)); assertExplicitJson(response, 503, { error: { type: 'academic_direct_feed_unavailable', message: 'The academic direct feed is unavailable.' } }); assert.equal(response.headers['retry-after'], '300') })
test('AR-DF-PROV-RT-06 public beta preserves supported payloads and rejects every unsupported selection', async (t) => {
  const gatewayPayloads = []
  const runtime = await start({
    async provisionAcademicDirectFeed(value) {
      gatewayPayloads.push(value)
      return RESULT
    },
  }, { publicBetaEnabled: true })
  t.after(() => runtime.close())

  const supportedRequest = requestWithCampuses(['dogye', 'chuncheon'])
  const supported = await rawRequest(
    runtime.baseUrl,
    'localhost',
    JSON.stringify(supportedRequest),
  )
  assert.equal(supported.status, 201)
  assert.deepEqual(gatewayPayloads, [{
    subscriptionProfile: supportedRequest.subscriptionProfile,
    subscriptionBundles: supportedRequest.subscriptionBundles,
  }])

  const unsupportedRequests = [
    requestWithCampuses([]),
    requestWithCampuses(['chuncheon', 'chuncheon']),
    requestWithCampuses(['unknown']),
    requestWithCampuses(['gangneung_wonju']),
    requestWithCampuses('chuncheon'),
    REQUEST,
  ]
  for (const request of unsupportedRequests) {
    const response = await rawRequest(
      runtime.baseUrl,
      'localhost',
      JSON.stringify(request),
    )
    assertExplicitJson(response, 400, {
      error: {
        type: 'unsupported_campus_selection',
        message: 'The public academic beta supports Chuncheon, Samcheok, and Dogye only.',
      },
    })
  }
  assert.equal(gatewayPayloads.length, 1)

  let disabledGatewayCalls = 0
  const disabledRuntime = await start({
    async provisionAcademicDirectFeed() {
      disabledGatewayCalls += 1
      return RESULT
    },
  }, { publicBetaEnabled: false })
  t.after(() => disabledRuntime.close())
  const disabledResponse = await rawRequest(
    disabledRuntime.baseUrl,
    'localhost',
    JSON.stringify(requestWithCampuses(['gangneung_wonju'])),
  )
  assert.equal(disabledResponse.status, 201)
  assert.equal(disabledGatewayCalls, 1)
})
test('AR-DF-PROV-RT-07 Host and eligibility validation precede mutation quota charging', async (t) => {
  let limiterCalls = 0
  let gatewayCalls = 0
  const runtime = await start({
    async provisionAcademicDirectFeed() {
      gatewayCalls += 1
      return RESULT
    },
  }, {
    provisioningLimiter: {
      consume() {
        limiterCalls += 1
        return { allowed: false, remaining: 0, retryAfterSeconds: 17 }
      },
    },
  })
  t.after(() => runtime.close())

  const hostile = await rawRequest(runtime.baseUrl, 'evil.example', '{bad')
  assert.equal(hostile.status, 404)
  assert.equal(hostile.body, 'not found')
  assert.equal(limiterCalls, 0)

  const malformed = await rawRequest(runtime.baseUrl, 'localhost', '{bad')
  assertExplicitJson(malformed, 400, {
    error: {
      type: 'invalid_request',
      message: 'Request body has an invalid academic direct-feed provisioning shape.',
    },
  })
  assert.equal(limiterCalls, 0)

  const limited = await rawRequest(
    runtime.baseUrl,
    'localhost',
    JSON.stringify(REQUEST),
  )
  assertExplicitJson(limited, 429, {
    error: {
      type: 'academic_provisioning_rate_limited',
      message: 'Academic subscription provisioning is temporarily rate limited.',
    },
  })
  assert.equal(limited.headers['retry-after'], '17')
  assert.equal(limiterCalls, 1)
  assert.equal(gatewayCalls, 0)
})
test('AR-DF-PROV-RT-08 createApp forwards public beta policy and limiter only to provisioning', async (t) => {
  let limiterCalls = 0
  let gatewayCalls = 0
  const runtime = await startApp({
    async provisionAcademicDirectFeed() {
      gatewayCalls += 1
      return RESULT
    },
    async close() {},
  }, {
    academicPublicBetaEnabled: true,
    academicProvisioningLimiter: {
      consume() {
        limiterCalls += 1
        return { allowed: true, remaining: 29, retryAfterSeconds: 0 }
      },
    },
  })
  t.after(() => runtime.close())

  const response = await rawRequest(
    runtime.baseUrl,
    'localhost',
    JSON.stringify(requestWithCampuses(['gangneung_wonju'])),
  )
  assertExplicitJson(response, 400, {
    error: {
      type: 'unsupported_campus_selection',
      message: 'The public academic beta supports Chuncheon, Samcheok, and Dogye only.',
    },
  })
  assert.equal(limiterCalls, 0)
  assert.equal(gatewayCalls, 0)
})
test('AR-DF-PROV-RT-09 thirty invalid requests cannot poison the valid mutation quota', async (t) => {
  let gatewayCalls = 0
  const runtime = await start({
    async provisionAcademicDirectFeed() {
      gatewayCalls += 1
      return RESULT
    },
  }, {
    publicBetaEnabled: true,
    provisioningLimiter: createGlobalFixedWindowLimiter({ now: () => 0 }),
  })
  t.after(() => runtime.close())

  const supportedRequest = requestWithCampuses(['chuncheon'])
  for (let requestNumber = 1; requestNumber <= 30; requestNumber += 1) {
    const response = requestNumber % 2 === 0
      ? await rawRequest(runtime.baseUrl, 'localhost', '{bad')
      : await rawRequest(
        runtime.baseUrl,
        'localhost',
        JSON.stringify(requestWithCampuses(['gangneung_wonju'])),
      )
    assert.equal(response.status, 400)
  }

  for (let requestNumber = 1; requestNumber <= 30; requestNumber += 1) {
    const response = await rawRequest(
      runtime.baseUrl,
      'localhost',
      JSON.stringify(supportedRequest),
    )
    assert.equal(response.status, 201)
  }

  const limited = await rawRequest(
    runtime.baseUrl,
    'localhost',
    JSON.stringify(supportedRequest),
  )
  assertExplicitJson(limited, 429, {
    error: {
      type: 'academic_provisioning_rate_limited',
      message: 'Academic subscription provisioning is temporarily rate limited.',
    },
  })
  assert.match(limited.headers['retry-after'], /^[1-9]\d*$/)

  const malformed = await rawRequest(runtime.baseUrl, 'localhost', '{bad')
  assert.equal(malformed.status, 400)
  const unsupportedCampus = await rawRequest(
    runtime.baseUrl,
    'localhost',
    JSON.stringify(requestWithCampuses(['gangneung_wonju'])),
  )
  assert.equal(unsupportedCampus.status, 400)
  assert.equal(gatewayCalls, 30)
})
test('AR-DF-PROV-RT-10 omitted, undefined, and null limiter injections each resolve through a fresh production singleton', async () => {
  const injectionCases = [
    { label: 'omitted', includeValue: false },
    { label: 'undefined', includeValue: true, value: undefined },
    { label: 'null', includeValue: true, value: null },
  ]

  for (const injectionCase of injectionCases) {
    const routeModuleUrl = new URL(
      '../routes/academicDirectFeedProvisionRoutes.js',
      import.meta.url,
    )
    routeModuleUrl.searchParams.set('default-limiter-case', injectionCase.label)
    const { createAcademicDirectFeedProvisionRouter: createFreshRouter } =
      await import(routeModuleUrl.href)
    let gatewayCalls = 0
    const routerOptions = {
      enabled: true,
      gateway: {
        async provisionAcademicDirectFeed() {
          gatewayCalls += 1
          return RESULT
        },
      },
    }
    if (injectionCase.includeValue) {
      routerOptions.provisioningLimiter = injectionCase.value
    }
    const runtime = await startRouter(createFreshRouter(routerOptions))

    try {
      for (let requestNumber = 1; requestNumber <= 30; requestNumber += 1) {
        const response = await rawRequest(
          runtime.baseUrl,
          'localhost',
          JSON.stringify(REQUEST),
        )
        assert.equal(
          response.status,
          201,
          `${injectionCase.label} request ${requestNumber}`,
        )
      }

      const limited = await rawRequest(
        runtime.baseUrl,
        'localhost',
        JSON.stringify(REQUEST),
      )
      assertExplicitJson(limited, 429, {
        error: {
          type: 'academic_provisioning_rate_limited',
          message: 'Academic subscription provisioning is temporarily rate limited.',
        },
      })
      assert.match(limited.headers['retry-after'], /^[1-9]\d*$/)
      assert.equal(gatewayCalls, 30)
    } finally {
      await runtime.close()
    }
  }
})
