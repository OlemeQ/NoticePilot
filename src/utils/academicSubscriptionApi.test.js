import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  AcademicSubscriptionApiError,
  isAcademicProvisionResultDto,
  provisionAcademicSubscription,
  resolveAcademicSubscriptionUrl,
} from './academicSubscriptionApi.js'
import {
  academicSubscriptionInitialState,
  classifyAcademicProvisionFailure,
  reduceAcademicSubscriptionState,
} from './academicSubscriptionState.js'

const token = 'T'.repeat(43)
const result = {
  schemaVersion: 'noticepilot.academicDirectFeedProvisionResult.v0.1',
  profileId: `subprof_${'a'.repeat(32)}`,
  profileRevision: 1,
  calendarName: 'Academic calendar',
  status: 'active',
  tokenFingerprint: '012345abcdef',
  subscriptionPath: `/calendar/postgres/${token}.ics`,
  subscribedAt: '2026-07-28T00:00:00Z',
  persistsAcrossRestart: true,
}
const request = { subscriptionProfile: { profileId: result.profileId }, subscriptionBundles: ['spring_summer'] }

function response(status, value) { return new Response(JSON.stringify(value), { status, headers: { 'content-type': 'application/json' } }) }
async function expectApiError(promise, type, status, outcome) { await assert.rejects(promise, (error) => error instanceof AcademicSubscriptionApiError && error.type === type && error.status === status && error.outcome === outcome) }

test('academic API client sends exactly one Task 8 request and accepts only the exact 201 DTO', async () => {
  let calls = 0
  const received = await provisionAcademicSubscription(request, { fetchImpl: async (url, options) => { calls += 1; return response(201, (assert.equal(url, '/api/subscription-feeds/academic'), assert.equal(options.method, 'POST'), assert.equal(options.headers['Content-Type'], 'application/json'), assert.equal(options.cache, 'no-store'), assert.deepEqual(JSON.parse(options.body), { schemaVersion: 'noticepilot.academicDirectFeedProvisionRequest.v0.1', ...request }), result)) } })
  assert.equal(calls, 1)
  assert.deepEqual(received, result)
  assert.equal(isAcademicProvisionResultDto({ ...result, token: token }), false)
  const { tokenFingerprint, ...missingFingerprint } = result
  assert.equal(isAcademicProvisionResultDto(missingFingerprint), false)
  assert.equal(isAcademicProvisionResultDto({ ...result, profileRevision: '1' }), false)
  assert.equal(isAcademicProvisionResultDto({ ...result, subscribedAt: '2026-07-28T00:00:00' }), false)
})

test('academic API client maps Task 8 and transport errors without retries', async () => {
  await expectApiError(provisionAcademicSubscription(request, { fetchImpl: async () => response(400, { error: { type: 'unsupported_campus_selection' } }) }), 'unsupported_campus_selection', 400, 'rejected')
  await expectApiError(provisionAcademicSubscription(request, { fetchImpl: async () => response(413, { error: { type: 'request_too_large' } }) }), 'request_too_large', 413, 'blocked')
  await expectApiError(provisionAcademicSubscription(request, { fetchImpl: async () => response(409, { error: { type: 'academic_direct_feed_conflict' } }) }), 'academic_direct_feed_conflict', 409, 'conflict')
  await expectApiError(provisionAcademicSubscription(request, { fetchImpl: async () => response(503, { error: { type: 'academic_direct_feed_unavailable' } }) }), 'academic_direct_feed_unavailable', 503, 'indeterminate')
  await expectApiError(provisionAcademicSubscription(request, { fetchImpl: async () => new Response('{bad', { status: 400 }) }), 'invalid_request', 400, 'rejected')
  await expectApiError(provisionAcademicSubscription(request, { fetchImpl: async () => response(500, { error: { type: 'unexpected' } }) }), 'server_error', 500, 'indeterminate')
  let calls = 0
  await expectApiError(provisionAcademicSubscription(request, { fetchImpl: async () => { calls += 1; throw new TypeError('offline') } }), 'network_error', null, 'indeterminate')
  assert.equal(calls, 1)
})

test('academic API client classifies parsed and non-JSON HTTP 429 responses as blocked', async () => {
  await expectApiError(
    provisionAcademicSubscription(request, {
      fetchImpl: async () =>
        response(429, { error: { type: 'deployment_rate_limit' } }),
    }),
    'deployment_rate_limit',
    429,
    'blocked',
  )
  await expectApiError(
    provisionAcademicSubscription(request, {
      fetchImpl: async () => response(429, {}),
    }),
    'academic_provisioning_rate_limited',
    429,
    'blocked',
  )
  await expectApiError(
    provisionAcademicSubscription(request, {
      fetchImpl: async () => new Response('Too many requests', { status: 429 }),
    }),
    'academic_provisioning_rate_limited',
    429,
    'blocked',
  )
})

test('academic API client blocks a known HTTP 429 when its response body cannot be read', async () => {
  await expectApiError(
    provisionAcademicSubscription(request, {
      fetchImpl: async () => ({
        status: 429,
        text: async () => {
          throw new TypeError('gateway response body unavailable')
        },
      }),
    }),
    'academic_provisioning_rate_limited',
    429,
    'blocked',
  )
})

test('academic API failure outcomes retain blocked and fix-required reducer classifications', async () => {
  const provisioningState = reduceAcademicSubscriptionState(
    academicSubscriptionInitialState,
    {
      type: 'SUBMIT_STARTED',
      submittedSelection: {
        campuses: ['chuncheon'],
        bundles: ['spring_summer'],
      },
    },
  )
  const rateLimited = await provisionAcademicSubscription(request, {
    fetchImpl: async () => response(429, {}),
  }).catch((error) => error)
  const rateLimitedEvent = classifyAcademicProvisionFailure(rateLimited, true)
  assert.deepEqual(rateLimitedEvent, {
    type: 'REQUEST_BLOCKED',
    errorType: 'academic_provisioning_rate_limited',
    errorProjection: 'profile_provisioning_failed',
  })
  assert.equal(
    reduceAcademicSubscriptionState(provisioningState, rateLimitedEvent).status,
    'blocked',
  )

  const unsupportedCampus = await provisionAcademicSubscription(request, {
    fetchImpl: async () =>
      response(400, { error: { type: 'unsupported_campus_selection' } }),
  }).catch((error) => error)
  const unsupportedCampusEvent = classifyAcademicProvisionFailure(
    unsupportedCampus,
    true,
  )
  assert.deepEqual(unsupportedCampusEvent, {
    type: 'REQUEST_REJECTED',
    errorType: 'unsupported_campus_selection',
    errorProjection: 'profile_validation_failed',
  })
  assert.equal(
    reduceAcademicSubscriptionState(
      provisioningState,
      unsupportedCampusEvent,
    ).status,
    'fix_required',
  )
})

test('academic API client treats timeout and all invalid success forms as indeterminate', async () => {
  let calls = 0
  let timeoutCallback
  await expectApiError(provisionAcademicSubscription(request, {
    fetchImpl: (_url, options) => { calls += 1; return new Promise((_resolve, reject) => { options.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError'))); timeoutCallback() }) },
    setTimeoutImpl: (callback) => { timeoutCallback = callback; return 1 }, clearTimeoutImpl: () => {},
  }), 'network_timeout', null, 'indeterminate')
  assert.equal(calls, 1)
  for (const invalid of [new Response('{bad', { status: 201 }), response(201, { ...result, status: 'paused' }), response(200, result), response(202, result), new Response(null, { status: 204 })]) await expectApiError(provisionAcademicSubscription(request, { fetchImpl: async () => invalid }), 'invalid_response', invalid.status, 'indeterminate')
})

test('academic URL resolver accepts only same-origin academic capability paths', () => {
  assert.equal(resolveAcademicSubscriptionUrl(result.subscriptionPath, 'http://localhost:5173'), `http://localhost:5173${result.subscriptionPath}`)
  for (const path of ['https://evil.example/calendar/postgres/x.ics', '//evil.example/x', '/calendar/x.ics', `${result.subscriptionPath}?x=1`, `${result.subscriptionPath}#x`]) {
    assert.throws(() => resolveAcademicSubscriptionUrl(path, 'http://localhost:5173'), (error) => error instanceof AcademicSubscriptionApiError && error.type === 'invalid_subscription_path')
  }
})
