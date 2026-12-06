import assert from 'node:assert/strict'
import { test } from 'node:test'
import { ReferenceFeedGatewayError } from '../services/referenceFeedGateway.js'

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
const SEVEN_STATUS = {
  ...STATUS,
  profileRevision: 2,
  calendarName: '강원대학교 학생 공지',
  selection: { boardIds: SEVEN_BOARD_IDS },
  updatedAt: '2026-08-17T01:00:00Z',
}

test('PN-SUB-GW-01 gateway sends exact bridge operations and returns strict DTOs and bytes', async () => {
  const { PythonPublishedNoticeSubscriptionGateway } = await import(
    '../services/publishedNoticeSubscriptionGateway.js'
  )
  const body = Buffer.from('BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n', 'utf8')
  const gateway = new PythonPublishedNoticeSubscriptionGateway({
    databaseUrl: 'postgresql://unused_test',
  })
  gateway._request = async (method, params) => {
    if (method === 'create_published_notice_subscription') {
      assert.deepEqual(params, { calendarName: '내 공지 일정', boardIds: ['720', '721'] })
      return PROVISION
    }
    if (method === 'get_published_notice_subscription_status') {
      assert.deepEqual(params, { profileId: PROFILE_ID })
      return STATUS
    }
    if (method === 'replace_published_notice_subscription_profile') {
      assert.deepEqual(params, {
        profileId: PROFILE_ID,
        expectedProfileRevision: 1,
        calendarName: '장학 공지',
        boardIds: ['721'],
      })
      return { ...STATUS, profileRevision: 2, calendarName: '장학 공지', selection: { boardIds: ['721'] }, updatedAt: '2026-08-17T01:00:00Z' }
    }
    if (method === 'rotate_published_notice_subscription_capability') {
      assert.deepEqual(params, { profileId: PROFILE_ID })
      return PROVISION
    }
    if (method === 'revoke_published_notice_subscription') {
      assert.deepEqual(params, { profileId: PROFILE_ID })
      return { ...STATUS, status: 'revoked', updatedAt: '2026-08-17T01:00:00Z' }
    }
    if (method === 'render_published_notice_feed') {
      assert.deepEqual(params, { token: TOKEN })
      return {
        schemaVersion: 'noticepilot.publishedNoticeFeedRender.v0.1',
        eventCount: 49,
        bodyBase64: body.toString('base64'),
      }
    }
    throw new Error('unexpected bridge operation')
  }

  assert.deepEqual(
    await gateway.createPublishedNoticeSubscription({
      calendarName: '내 공지 일정',
      boardIds: ['720', '721'],
    }),
    PROVISION,
  )
  assert.deepEqual(
    await gateway.getPublishedNoticeSubscriptionStatus({ profileId: PROFILE_ID }),
    STATUS,
  )
  assert.equal((await gateway.replacePublishedNoticeSubscriptionProfile({
    profileId: PROFILE_ID,
    expectedProfileRevision: 1,
    calendarName: '장학 공지',
    boardIds: ['721'],
  })).profileRevision, 2)
  assert.deepEqual(
    await gateway.rotatePublishedNoticeSubscriptionCapability({ profileId: PROFILE_ID }),
    PROVISION,
  )
  assert.equal((await gateway.revokePublishedNoticeSubscription({ profileId: PROFILE_ID })).status, 'revoked')
  assert.deepEqual(
    await gateway.renderPublishedNoticeFeed({ token: TOKEN }),
    { body, eventCount: 49 },
  )
})

test('PN-SUB-GW-02 malformed bridge DTOs and noncanonical base64 fail closed', async () => {
  const { PythonPublishedNoticeSubscriptionGateway } = await import(
    '../services/publishedNoticeSubscriptionGateway.js'
  )
  assert.throws(
    () => new PythonPublishedNoticeSubscriptionGateway({ databaseUrl: '' }),
    TypeError,
  )
  const gateway = new PythonPublishedNoticeSubscriptionGateway({
    databaseUrl: 'postgresql://unused_test',
  })

  for (const invalid of [
    { ...PROVISION, rawToken: TOKEN },
    { ...PROVISION, selection: { boardIds: ['721', '720'] } },
    { ...PROVISION, selection: { boardIds: ['720'], extra: true } },
    { ...PROVISION, subscriptionPath: `/calendar/published/${TOKEN}.ics?token=${TOKEN}` },
  ]) {
    gateway._request = async () => invalid
    await assert.rejects(
      gateway.createPublishedNoticeSubscription({ calendarName: '내 공지 일정', boardIds: ['720'] }),
      ReferenceFeedGatewayError,
    )
  }

  gateway._request = async () => ({
    schemaVersion: 'noticepilot.publishedNoticeFeedRender.v0.1',
    eventCount: 1,
    bodyBase64: 'AAA',
  })
  await assert.rejects(
    gateway.renderPublishedNoticeFeed({ token: TOKEN }),
    ReferenceFeedGatewayError,
  )
})

test('PN-SUB-GW-03 validates seven-source requests and responses before crossing boundaries', async () => {
  const { PythonPublishedNoticeSubscriptionGateway } = await import(
    '../services/publishedNoticeSubscriptionGateway.js'
  )
  const gateway = new PythonPublishedNoticeSubscriptionGateway({
    databaseUrl: 'postgresql://unused_test',
  })
  const calls = []
  gateway._request = async (method, params) => {
    calls.push([method, params])
    return method === 'replace_published_notice_subscription_profile'
      ? SEVEN_STATUS
      : SEVEN_PROVISION
  }

  const result = await gateway.createPublishedNoticeSubscription({
    calendarName: '강원대학교 학생 공지',
    boardIds: SEVEN_BOARD_IDS,
  })
  assert.deepEqual(result, SEVEN_PROVISION)
  assert.deepEqual(
    await gateway.replacePublishedNoticeSubscriptionProfile({
      profileId: PROFILE_ID,
      expectedProfileRevision: 1,
      calendarName: '강원대학교 학생 공지',
      boardIds: SEVEN_BOARD_IDS,
    }),
    SEVEN_STATUS,
  )
  assert.equal(calls.length, 2)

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
    await assert.rejects(
      gateway.createPublishedNoticeSubscription({
        calendarName: '강원대학교 학생 공지',
        boardIds,
      }),
      TypeError,
    )
    await assert.rejects(
      gateway.replacePublishedNoticeSubscriptionProfile({
        profileId: PROFILE_ID,
        expectedProfileRevision: 1,
        calendarName: '강원대학교 학생 공지',
        boardIds,
      }),
      TypeError,
    )
  }
  await assert.rejects(
    gateway.createPublishedNoticeSubscription({
      calendarName: '강원대학교 학생 공지',
      boardIds: SEVEN_BOARD_IDS,
      extra: true,
    }),
    TypeError,
  )
  await assert.rejects(
    gateway.replacePublishedNoticeSubscriptionProfile({
      profileId: PROFILE_ID,
      expectedProfileRevision: 1,
      calendarName: '강원대학교 학생 공지',
      boardIds: SEVEN_BOARD_IDS,
      extra: true,
    }),
    TypeError,
  )
  assert.equal(calls.length, 2)
})
