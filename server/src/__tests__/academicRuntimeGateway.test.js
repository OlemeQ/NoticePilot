import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  isAcademicActivationResultDto,
  isAcademicEligibilityDecisionDto,
  isAcademicEventStatusDto,
  isAcademicDirectFeedRenderDto,
  isAcademicDirectFeedProvisionResultDto,
  isAcademicRuntimeReadinessDto,
  PythonAcademicRuntimeGateway,
} from '../services/academicRuntimeGateway.js'
import { ReferenceFeedGatewayError } from '../services/referenceFeedGateway.js'

const EVENT_ID = `evt_${'a'.repeat(32)}`
const REVISION_ID = `evrev_${'b'.repeat(32)}`
const DECISION = {
  schemaVersion: 'noticepilot.academicFeedEligibilityDecision.v0.1',
  eligible: true,
  reason: 'eligible_active_revision_confirmed',
}
const ACTIVATION = {
  schemaVersion: 'noticepilot.academicActivationResult.v0.1',
  status: 'created',
  calendarEventId: EVENT_ID,
  activeRevisionId: REVISION_ID,
  headGeneration: 1,
  eligibilityDecision: DECISION,
}
const DIRECT_FEED_RENDER = {
  schemaVersion: 'noticepilot.academicDirectFeedRender.v0.1',
  eventCount: 0,
  bodyBase64: 'QkVHSU46VkNBTEVOREFSDQpFTkQ6VkNBTEVOREFSDQo=',
}
const DIRECT_FEED_PROVISION = {
  schemaVersion: 'noticepilot.academicDirectFeedProvisionResult.v0.1',
  profileId: `subprof_${'f'.repeat(32)}`, profileRevision: 1,
  calendarName: '강원대학교 학사일정', status: 'active', tokenFingerprint: '012345abcdef',
  subscriptionPath: `/calendar/postgres/${'T'.repeat(43)}.ics`,
  subscribedAt: '2026-07-28T00:00:00Z', persistsAcrossRestart: true,
}

test('AR-GW-01 academic runtime DTO validators reject unknown and inconsistent values', () => {
  assert.equal(isAcademicEligibilityDecisionDto(DECISION), true)
  assert.equal(isAcademicActivationResultDto(ACTIVATION), true)
  assert.equal(
    isAcademicEventStatusDto({
      calendarEventId: EVENT_ID,
      activeRevisionId: REVISION_ID,
      headGeneration: 1,
      eligibilityDecision: DECISION,
    }),
    true,
  )
  assert.equal(isAcademicRuntimeReadinessDto({ status: 'ready' }), true)
  assert.equal(isAcademicRuntimeReadinessDto({ status: 'ready', extra: true }), false)
  assert.equal(isAcademicActivationResultDto({ ...ACTIVATION, extra: true }), false)
  assert.equal(
    isAcademicEligibilityDecisionDto({
      ...DECISION,
      eligible: true,
      reason: 'review_state_unknown',
    }),
    false,
  )
})

test('AR-GW-02 gateway passes strict activation request and normalizes invalid bridge DTO', async () => {
  class StubGateway extends PythonAcademicRuntimeGateway {
    constructor(result) {
      super({ databaseUrl: 'postgresql://unused_test' })
      this.result = result
      this.calls = []
    }

    async _request(method, params) {
      this.calls.push({ method, params })
      return this.result
    }
  }

  const gateway = new StubGateway(ACTIVATION)
  const result = await gateway.activateAcademicRevision({
    calendarEvent: { one: 1 },
    revision: { two: 2 },
    authority: { three: 3 },
    expectedActiveRevisionId: null,
    expectedHeadGeneration: null,
  })
  assert.deepEqual(result, ACTIVATION)
  assert.deepEqual(gateway.calls, [{
    method: 'activate_academic_revision',
    params: {
      calendarEvent: { one: 1 },
      revision: { two: 2 },
      authority: { three: 3 },
      expectedActiveRevisionId: null,
      expectedHeadGeneration: null,
    },
  }])

  const invalid = new StubGateway({ ...ACTIVATION, eligibilityDecision: { ...DECISION, extra: true } })
  await assert.rejects(
    () => invalid.activateAcademicRevision({}),
    (error) => error instanceof ReferenceFeedGatewayError && error.code === 'unavailable',
  )
})

test('AR-DF-GW-01 direct-feed DTO validator accepts only canonical exact base64 records', () => {
  assert.equal(isAcademicDirectFeedRenderDto(DIRECT_FEED_RENDER), true)
  assert.equal(isAcademicDirectFeedRenderDto({ ...DIRECT_FEED_RENDER, extra: true }), false)
  assert.equal(isAcademicDirectFeedRenderDto({ ...DIRECT_FEED_RENDER, eventCount: -1 }), false)
  assert.equal(isAcademicDirectFeedRenderDto({ ...DIRECT_FEED_RENDER, eventCount: 1.5 }), false)
  assert.equal(isAcademicDirectFeedRenderDto({ ...DIRECT_FEED_RENDER, bodyBase64: 'abc' }), false)
  assert.equal(isAcademicDirectFeedRenderDto({ ...DIRECT_FEED_RENDER, bodyBase64: 'YWJj=' }), false)
})

test('AR-DF-GW-02 gateway requests one direct-feed render and returns only bytes plus count', async () => {
  class StubGateway extends PythonAcademicRuntimeGateway {
    constructor() {
      super({ databaseUrl: 'postgresql://unused_test' })
      this.calls = []
    }

    async _request(method, params) {
      this.calls.push({ method, params })
      return DIRECT_FEED_RENDER
    }
  }

  const gateway = new StubGateway()
  const result = await gateway.renderAcademicDirectFeed({ token: 'T'.repeat(43) })
  assert.deepEqual(result, {
    body: Buffer.from(DIRECT_FEED_RENDER.bodyBase64, 'base64'), eventCount: 0,
  })
  assert.deepEqual(gateway.calls, [{
    method: 'render_academic_direct_feed', params: { token: 'T'.repeat(43) },
  }])
})

test('AR-DF-PROV-GW-01 provisioning DTO is strict and gateway sends exact profile plus bundles', async () => {
  assert.equal(isAcademicDirectFeedProvisionResultDto(DIRECT_FEED_PROVISION), true)
  assert.equal(isAcademicDirectFeedProvisionResultDto({ ...DIRECT_FEED_PROVISION, feedId: 'feed_x' }), false)
  assert.equal(isAcademicDirectFeedProvisionResultDto({ ...DIRECT_FEED_PROVISION, subscriptionPath: `/calendar/${'T'.repeat(43)}.ics` }), false)
  assert.equal(isAcademicDirectFeedProvisionResultDto({ ...DIRECT_FEED_PROVISION, subscribedAt: '2026-07-28T00:00:00' }), false)
  class StubGateway extends PythonAcademicRuntimeGateway {
    constructor() { super({ databaseUrl: 'postgresql://unused_test' }); this.calls = [] }
    async _request(method, params) { this.calls.push({ method, params }); return DIRECT_FEED_PROVISION }
  }
  const gateway = new StubGateway()
  const profile = { complete: 'profile' }
  assert.deepEqual(await gateway.provisionAcademicDirectFeed({ subscriptionProfile: profile, subscriptionBundles: ['spring_summer'] }), DIRECT_FEED_PROVISION)
  assert.deepEqual(gateway.calls, [{ method: 'provision_academic_direct_feed', params: { subscriptionProfile: profile, subscriptionBundles: ['spring_summer'] } }])
})
