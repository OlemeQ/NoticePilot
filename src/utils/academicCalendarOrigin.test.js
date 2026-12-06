import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  AcademicSubscriptionApiError,
  provisionAcademicSubscription,
} from './academicSubscriptionApi.js'
import {
  AcademicCalendarOriginError,
  isAcademicCalendarOriginConfigurationError,
  provisionAcademicCalendarSubscription,
  resolveAcademicCalendarDeliveryUrl,
  resolveAcademicCalendarOrigin,
} from './academicCalendarOrigin.js'

const token = 'T'.repeat(43)
const subscriptionPath = `/calendar/postgres/${token}.ics`
const provisionResult = {
  schemaVersion: 'noticepilot.academicDirectFeedProvisionResult.v0.1',
  profileId: `subprof_${'a'.repeat(32)}`,
  profileRevision: 1,
  calendarName: 'Academic calendar',
  status: 'active',
  tokenFingerprint: '012345abcdef',
  subscriptionPath,
  subscribedAt: '2026-07-28T00:00:00Z',
  persistsAcrossRestart: true,
}

function expectOriginError(callback) {
  assert.throws(
    callback,
    (error) =>
      error instanceof AcademicCalendarOriginError &&
      error.type === 'invalid_calendar_origin',
  )
}

test('calendar origin resolver canonicalizes browser origin when configuration is absent or empty', () => {
  assert.equal(
    resolveAcademicCalendarOrigin({
      configuredOrigin: undefined,
      browserOrigin: 'HTTP://LOCALHOST:5173',
    }),
    'http://localhost:5173',
  )
  assert.equal(
    resolveAcademicCalendarOrigin({
      configuredOrigin: '',
      browserOrigin: 'https://calendar.example.edu',
    }),
    'https://calendar.example.edu',
  )
})

test('calendar origin configuration errors are distinguished from campus and bundle fixes', () => {
  assert.equal(
    isAcademicCalendarOriginConfigurationError('invalid_calendar_origin'),
    true,
  )
  assert.equal(
    isAcademicCalendarOriginConfigurationError('invalid_subscription_bundles'),
    false,
  )
  assert.equal(
    isAcademicCalendarOriginConfigurationError('unsupported_campus'), false)
})

test('calendar origin resolver accepts LAN and public HTTPS plus explicit loopback HTTP development origins', () => {
  assert.equal(
    resolveAcademicCalendarOrigin({
      configuredOrigin: 'https://192.0.2.25:8443',
      browserOrigin: 'http://localhost:5173',
    }),
    'https://192.0.2.25:8443',
  )
  assert.equal(
    resolveAcademicCalendarOrigin({
      configuredOrigin: 'https://calendar.example.edu',
      browserOrigin: 'http://localhost:5173',
    }),
    'https://calendar.example.edu',
  )
  assert.equal(
    resolveAcademicCalendarOrigin({
      configuredOrigin: 'http://127.0.0.1:5173',
      browserOrigin: 'https://calendar.example.edu',
    }),
    'http://127.0.0.1:5173',
  )
  assert.equal(
    resolveAcademicCalendarOrigin({
      configuredOrigin: 'http://127.10.20.30:5173',
      browserOrigin: 'https://calendar.example.edu',
    }),
    'http://127.10.20.30:5173',
  )
  assert.equal(
    resolveAcademicCalendarOrigin({
      configuredOrigin: 'http://[::1]:5173',
      browserOrigin: 'https://calendar.example.edu',
    }),
    'http://[::1]:5173',
  )
})

test('calendar origin resolver rejects non-loopback HTTP origins before a capability can be delivered over cleartext', () => {
  for (const configuredOrigin of [
    'http://192.0.2.66:8443',
    'http://calendar.example.edu',
  ]) {
    expectOriginError(() =>
      resolveAcademicCalendarOrigin({
        configuredOrigin,
        browserOrigin: 'http://localhost:5173',
      }),
    )
  }
})

test('calendar origin resolver rejects credentials, paths, query, fragments, schemes, and malformed origins', () => {
  for (const configuredOrigin of [
    'https://user:pass@calendar.example.edu',
    'https://calendar.example.edu/path',
    'https://calendar.example.edu/?query=1',
    'https://calendar.example.edu/#fragment',
    'ftp://calendar.example.edu',
    'file:///tmp/calendar',
    'javascript:alert(1)',
    'data:text/plain,calendar',
    '/calendar',
    '//calendar.example.edu',
    'https://calendar.example.edu:99999',
    'https://[::1',
  ]) {
    expectOriginError(() =>
      resolveAcademicCalendarOrigin({
        configuredOrigin,
        browserOrigin: 'http://localhost:5173',
      }),
    )
  }
})

test('calendar delivery URL combines a validated configured origin and exact academic relative path', () => {
  assert.equal(
    resolveAcademicCalendarDeliveryUrl({
      subscriptionPath,
      configuredOrigin: 'https://192.0.2.25:8443',
      browserOrigin: 'http://localhost:5173',
    }),
    `https://192.0.2.25:8443${subscriptionPath}`,
  )
})

test('calendar delivery validates the origin before attempting relative-path construction', () => {
  expectOriginError(() =>
    resolveAcademicCalendarDeliveryUrl({
      subscriptionPath: 'https://invalid.example/calendar/postgres/not-a-token.ics',
      configuredOrigin: 'https://calendar.example.edu/path',
      browserOrigin: 'http://localhost:5173',
    }),
  )
})

test('calendar delivery preserves the existing strict academic subscription-path boundary', () => {
  for (const invalidPath of [
    'https://evil.example/calendar/postgres/token.ics',
    '//evil.example/calendar/postgres/token.ics',
    '/calendar/postgres/../token.ics',
    `${subscriptionPath}?query=1`,
    `${subscriptionPath}#fragment`,
    `/calendar/${token}.ics`,
    '/calendar/postgres/not-a-valid-token.ics',
  ]) {
    assert.throws(
      () =>
        resolveAcademicCalendarDeliveryUrl({
          subscriptionPath: invalidPath,
          configuredOrigin: 'https://calendar.example.edu',
          browserOrigin: 'http://localhost:5173',
        }),
      (error) =>
        error instanceof AcademicSubscriptionApiError &&
        error.type === 'invalid_subscription_path',
    )
  }
})

test('invalid configured origin prevents profile creation, provisioning state, and POST', async () => {
  let bundleValidations = 0
  let profileGenerations = 0
  let submittedSelectionCreations = 0
  let provisioningStarts = 0
  let posts = 0

  await assert.rejects(
    provisionAcademicCalendarSubscription({
      configuredOrigin: 'http://192.0.2.66:8443',
      browserOrigin: 'http://localhost:5173',
      createSubscriptionBundles: () => {
        bundleValidations += 1
        return ['spring_summer']
      },
      createProfile: () => {
        profileGenerations += 1
        submittedSelectionCreations += 1
        return { profileId: provisionResult.profileId }
      },
      onProvisioningStarted: () => {
        provisioningStarts += 1
      },
      provision: async () => {
        posts += 1
        return provisionResult
      },
    }),
    (error) =>
      error instanceof AcademicCalendarOriginError &&
      error.type === 'invalid_calendar_origin',
  )

  assert.equal(bundleValidations, 0)
  assert.equal(profileGenerations, 0)
  assert.equal(submittedSelectionCreations, 0)
  assert.equal(provisioningStarts, 0)
  assert.equal(posts, 0)
})

test('valid configured origin keeps the Task 8 POST contract and yields the configured delivery URL', async () => {
  const calls = []
  const profile = { profileId: provisionResult.profileId }
  const outcome = await provisionAcademicCalendarSubscription({
    configuredOrigin: 'https://192.0.2.25:8443',
    browserOrigin: 'http://localhost:5173',
    createSubscriptionBundles: () => {
      calls.push('bundles')
      return ['spring_summer', 'fall_winter']
    },
    createProfile: () => {
      calls.push('profile')
      return profile
    },
    onProvisioningStarted: () => {
      calls.push('state')
    },
    provision: async (request) => {
      calls.push('post')
      assert.deepEqual(request, {
        subscriptionProfile: profile,
        subscriptionBundles: ['spring_summer', 'fall_winter'],
      })
      return provisionResult
    },
  })

  assert.deepEqual(calls, ['bundles', 'profile', 'state', 'post'])
  assert.equal(outcome.subscriptionUrl, `https://192.0.2.25:8443${subscriptionPath}`)

  await provisionAcademicSubscription(
    { subscriptionProfile: profile, subscriptionBundles: ['spring_summer'] },
    {
      fetchImpl: async (url, options) => {
        assert.equal(url, '/api/subscription-feeds/academic')
        assert.deepEqual(JSON.parse(options.body), {
          schemaVersion: 'noticepilot.academicDirectFeedProvisionRequest.v0.1',
          subscriptionProfile: profile,
          subscriptionBundles: ['spring_summer'],
        })
        return new Response(JSON.stringify(provisionResult), { status: 201 })
      },
    },
  )
})
