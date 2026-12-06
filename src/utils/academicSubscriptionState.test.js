import assert from 'node:assert/strict'
import { test } from 'node:test'
import { academicSubscriptionInitialState, classifyAcademicProvisionFailure, reduceAcademicSubscriptionState, runSynchronousProvisioning } from './academicSubscriptionState.js'

const result = { calendarName: 'Academic calendar' }
const submittedSelection = { campuses: ['chuncheon'], bundles: ['spring_summer'] }

test('academic subscription reducer has an exact idle initial state and canonical bundle updates', () => {
  assert.deepEqual(academicSubscriptionInitialState, { status: 'idle', selectedBundles: ['spring_summer', 'fall_winter'], submittedSelection: null, result: null, subscriptionUrl: null, errorType: null, errorProjection: null })
  assert.deepEqual(reduceAcademicSubscriptionState(academicSubscriptionInitialState, { type: 'BUNDLES_CHANGED', bundles: ['fall_winter', 'spring_summer'] }).selectedBundles, ['spring_summer', 'fall_winter'])
})

test('academic subscription reducer captures submitted selection and reaches ready only after provisioning', () => {
  const started = reduceAcademicSubscriptionState(academicSubscriptionInitialState, { type: 'SUBMIT_STARTED', submittedSelection })
  assert.equal(started.status, 'provisioning')
  assert.deepEqual(started.submittedSelection, submittedSelection)
  const ready = reduceAcademicSubscriptionState(started, { type: 'SUBMIT_SUCCEEDED', result, subscriptionUrl: 'http://localhost/calendar/postgres/token.ics' })
  assert.equal(ready.status, 'ready')
  assert.equal(ready.result, result)
  assert.equal(reduceAcademicSubscriptionState(ready, { type: 'SUBMIT_STARTED', submittedSelection }), ready)
})

test('academic subscription reducer classifies fix, blocked, conflict, and indeterminate states', () => {
  const started = reduceAcademicSubscriptionState(academicSubscriptionInitialState, { type: 'SUBMIT_STARTED', submittedSelection })
  assert.equal(reduceAcademicSubscriptionState(started, { type: 'REQUEST_REJECTED', errorType: 'invalid_request' }).status, 'fix_required')
  const blocked = reduceAcademicSubscriptionState(started, { type: 'REQUEST_BLOCKED', errorType: 'request_too_large' })
  assert.equal(blocked.status, 'blocked')
  assert.equal(reduceAcademicSubscriptionState(blocked, { type: 'RESET_NEW_PROFILE' }), blocked)
  assert.equal(reduceAcademicSubscriptionState(started, { type: 'REQUEST_CONFLICT', errorType: 'academic_direct_feed_conflict' }).status, 'conflict')
  assert.equal(reduceAcademicSubscriptionState(started, { type: 'REQUEST_INDETERMINATE', errorType: 'network_error' }).status, 'indeterminate')
})

test('academic subscription reducer moves an idle local validation failure to editable fix_required', () => {
  const state = reduceAcademicSubscriptionState(academicSubscriptionInitialState, { type: 'LOCAL_VALIDATION_FAILED', errorType: 'secure_random_unavailable' })
  assert.equal(state.status, 'fix_required')
  assert.equal(state.errorType, 'secure_random_unavailable')
})

test('academic subscription reducer reset is pure and preserves only the editable draft bundles', () => {
  const conflict = reduceAcademicSubscriptionState(reduceAcademicSubscriptionState(academicSubscriptionInitialState, { type: 'BUNDLES_CHANGED', bundles: ['fall_winter'] }), { type: 'SUBMIT_STARTED', submittedSelection })
  const reset = reduceAcademicSubscriptionState(reduceAcademicSubscriptionState(conflict, { type: 'REQUEST_CONFLICT', errorType: 'academic_direct_feed_conflict' }), { type: 'RESET_NEW_PROFILE' })
  assert.deepEqual(reset, { ...academicSubscriptionInitialState, selectedBundles: ['fall_winter'] })
})

test('synchronous provisioning guard permits only one same-tick profile and fetch operation', async () => {
  const inFlightRef = { current: false }
  let profileGenerations = 0
  let fetchCalls = 0
  const operation = async () => { profileGenerations += 1; fetchCalls += 1 }
  await Promise.all([runSynchronousProvisioning(inFlightRef, operation), runSynchronousProvisioning(inFlightRef, operation)])
  assert.equal(profileGenerations, 1)
  assert.equal(fetchCalls, 1)
})

test('provision failure classification keeps local failures distinct from post-request HTTP 400', () => {
  assert.deepEqual(classifyAcademicProvisionFailure({ type: 'secure_random_unavailable' }, false), { type: 'LOCAL_VALIDATION_FAILED', errorType: 'secure_random_unavailable', errorProjection: 'profile_validation_failed' })
  assert.deepEqual(classifyAcademicProvisionFailure({ type: 'invalid_request', outcome: 'rejected' }, true), { type: 'REQUEST_REJECTED', errorType: 'invalid_request', errorProjection: 'profile_validation_failed' })
})

test('provision failure classification projects transport failures into distinct user states', () => {
  for (const [error, requestStarted, errorProjection] of [
    [{ type: 'invalid_calendar_origin' }, false, 'unsupported_delivery_origin'],
    [{ type: 'academic_direct_feed_conflict', outcome: 'conflict' }, true, 'profile_provisioning_failed'],
    [{ type: 'server_error', outcome: 'indeterminate' }, true, 'feed_generation_failed'],
    [{ type: 'academic_direct_feed_unavailable', outcome: 'indeterminate' }, true, 'backend_unavailable'],
  ]) {
    assert.equal(
      classifyAcademicProvisionFailure(error, requestStarted).errorProjection,
      errorProjection,
    )
  }
})

test('terminal subscription states reject automatic reprovisioning', () => {
  const started = reduceAcademicSubscriptionState(
    academicSubscriptionInitialState,
    { type: 'SUBMIT_STARTED', submittedSelection },
  )
  const ready = reduceAcademicSubscriptionState(started, {
    type: 'SUBMIT_SUCCEEDED',
    result,
    subscriptionUrl: 'https://public.example/calendar/postgres/token.ics',
  })
  const indeterminate = reduceAcademicSubscriptionState(started, {
    type: 'REQUEST_INDETERMINATE',
    errorType: 'network_timeout',
  })

  assert.equal(
    reduceAcademicSubscriptionState(ready, { type: 'SUBMIT_STARTED', submittedSelection }),
    ready,
  )
  assert.equal(
    reduceAcademicSubscriptionState(indeterminate, { type: 'SUBMIT_STARTED', submittedSelection }),
    indeterminate,
  )
})
