import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import {
  AcademicSubscriptionProfileError,
  createAcademicSubscriptionProfile,
  normalizeAcademicSubscriptionBundles,
} from './academicSubscriptionProfile.js'

const fixedDate = new Date('2026-07-28T00:00:00.000Z')
const fixedRandom = (buffer) => {
  buffer.set(Array.from({ length: 16 }, (_value, index) => index))
  return buffer
}
const profileInput = {
  selectedCampuses: ['dogye', 'chuncheon'],
  calendarName: 'NoticePilot academic calendar',
  displayName: 'NoticePilot student calendar',
  now: () => fixedDate,
  getRandomValues: fixedRandom,
}

function expectProfileError(callback, type) {
  assert.throws(callback, (error) => error instanceof AcademicSubscriptionProfileError && error.type === type)
}

test('academic profile builder creates the exact deterministic temporary profile', () => {
  let nowCalls = 0
  const profile = createAcademicSubscriptionProfile({ ...profileInput, now: () => { nowCalls += 1; return fixedDate } })
  assert.equal(nowCalls, 1)
  assert.equal(profile.profileId, 'subprof_000102030405060708090a0b0c0d0e0f')
  assert.equal(profile.createdAt, '2026-07-28T00:00:00.000Z')
  assert.equal(profile.updatedAt, profile.createdAt)
  assert.deepEqual(profile.campusSelection.selectedCampuses, ['chuncheon', 'dogye'])
  assert.deepEqual(Object.keys(profile).sort(), ['audienceFilter', 'calendarName', 'campusSelection', 'createdAt', 'displayName', 'eventSelection', 'institutionId', 'profileId', 'profileRevision', 'schemaVersion', 'sourceSelection', 'status', 'timezone', 'updatedAt'])
  assert.equal(profile.eventSelection.includeReviewRequiredEvents, false)
})

test('academic profile builder accepts both academic campus scopes and rejects invalid selections', () => {
  expectProfileError(() => createAcademicSubscriptionProfile({ ...profileInput, getRandomValues: null }), 'secure_random_unavailable')
  expectProfileError(() => createAcademicSubscriptionProfile({ ...profileInput, selectedCampuses: [] }), 'invalid_campus_selection')
  expectProfileError(() => createAcademicSubscriptionProfile({ ...profileInput, selectedCampuses: ['chuncheon', 'chuncheon'] }), 'invalid_campus_selection')
  expectProfileError(() => createAcademicSubscriptionProfile({ ...profileInput, selectedCampuses: ['unknown'] }), 'invalid_campus_selection')
  assert.deepEqual(
    createAcademicSubscriptionProfile({ ...profileInput, selectedCampuses: ['gangneung_wonju', 'dogye', 'chuncheon'] }).campusSelection.selectedCampuses,
    ['chuncheon', 'dogye', 'gangneung_wonju'],
  )
})

test('academic subscription bundles accept only canonical semester choices', () => {
  assert.deepEqual(normalizeAcademicSubscriptionBundles(['fall_winter', 'spring_summer']), ['spring_summer', 'fall_winter'])
  for (const values of [[], ['both'], ['spring_summer', 'spring_summer'], ['spring_summer', 'unknown'], 'spring_summer']) {
    expectProfileError(() => normalizeAcademicSubscriptionBundles(values), 'invalid_subscription_bundles')
  }
})

test('academic profile fixed policy matches the authoritative student profile fixture', async () => {
  const authority = JSON.parse(await readFile('packages/noticepilot-knu-crawler/configs/noticepilot_default_subscription_profiles.v0.1.json', 'utf8')).profiles[0]
  const profile = createAcademicSubscriptionProfile(profileInput)
  for (const key of ['institutionId', 'timezone', 'status', 'sourceSelection', 'eventSelection', 'audienceFilter']) assert.deepEqual(profile[key], authority[key])
})
