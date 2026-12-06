import { fileURLToPath } from 'node:url'
import {
  PythonReferenceFeedGateway,
  ReferenceFeedGatewayError,
} from './referenceFeedGateway.js'

const DEFAULT_BRIDGE_PATH = fileURLToPath(
  new URL('../../python/academic_postgres_bridge.py', import.meta.url),
)

const ACTIVATION_KEYS = new Set([
  'schemaVersion',
  'status',
  'calendarEventId',
  'activeRevisionId',
  'headGeneration',
  'eligibilityDecision',
])
const STATUS_KEYS = new Set([
  'calendarEventId',
  'activeRevisionId',
  'headGeneration',
  'eligibilityDecision',
])
const READINESS_KEYS = new Set(['status'])
const DIRECT_FEED_RENDER_KEYS = new Set([
  'schemaVersion',
  'eventCount',
  'bodyBase64',
])
const DIRECT_FEED_PROVISION_KEYS = new Set(['schemaVersion', 'profileId', 'profileRevision', 'calendarName', 'status', 'tokenFingerprint', 'subscriptionPath', 'subscribedAt', 'persistsAcrossRestart'])
const OFFSET_DATETIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/
const DECISION_KEYS = new Set(['schemaVersion', 'eligible', 'reason'])
const ACADEMIC_REASONS = new Set([
  'review_state_requires_review',
  'review_state_unknown',
  'invalid_normalized_date',
  'missing_authoritative_operational_date',
  'representative_source_withheld',
  'eligible_active_revision_confirmed',
])
const STANDARD_BASE64 = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/

function isRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function hasExactKeys(value, keys) {
  return (
    isRecord(value) &&
    Object.keys(value).length === keys.size &&
    Object.keys(value).every((key) => keys.has(key))
  )
}

function decodeCanonicalBase64(value) {
  if (
    typeof value !== 'string' ||
    value.length === 0 ||
    value.length % 4 !== 0 ||
    !STANDARD_BASE64.test(value)
  ) {
    return null
  }
  const body = Buffer.from(value, 'base64')
  return body.toString('base64') === value ? body : null
}

export function isAcademicDirectFeedRenderDto(value) {
  return (
    hasExactKeys(value, DIRECT_FEED_RENDER_KEYS) &&
    value.schemaVersion === 'noticepilot.academicDirectFeedRender.v0.1' &&
    Number.isInteger(value.eventCount) &&
    value.eventCount >= 0 &&
    decodeCanonicalBase64(value.bodyBase64) !== null
  )
}

export function isAcademicDirectFeedProvisionResultDto(value) {
  return hasExactKeys(value, DIRECT_FEED_PROVISION_KEYS) &&
    value.schemaVersion === 'noticepilot.academicDirectFeedProvisionResult.v0.1' &&
    /^subprof_[0-9a-f]{32}$/.test(value.profileId) && Number.isInteger(value.profileRevision) && value.profileRevision >= 1 &&
    typeof value.calendarName === 'string' && value.calendarName.length > 0 && value.calendarName.length <= 120 &&
    value.status === 'active' && /^[0-9a-f]{12}$/.test(value.tokenFingerprint) &&
    /^\/calendar\/postgres\/[A-Za-z0-9_-]{32,256}\.ics$/.test(value.subscriptionPath) &&
    typeof value.subscribedAt === 'string' && OFFSET_DATETIME.test(value.subscribedAt) && Number.isFinite(Date.parse(value.subscribedAt)) &&
    value.persistsAcrossRestart === true
}

export function isAcademicEligibilityDecisionDto(value) {
  return (
    hasExactKeys(value, DECISION_KEYS) &&
    value.schemaVersion === 'noticepilot.academicFeedEligibilityDecision.v0.1' &&
    typeof value.eligible === 'boolean' &&
    typeof value.reason === 'string' &&
    ACADEMIC_REASONS.has(value.reason) &&
    (value.eligible
      ? value.reason === 'eligible_active_revision_confirmed'
      : value.reason !== 'eligible_active_revision_confirmed')
  )
}

function hasAcademicIdentity(value) {
  return (
    /^evt_[0-9a-f]{32}$/.test(value.calendarEventId) &&
    /^evrev_[0-9a-f]{32}$/.test(value.activeRevisionId) &&
    Number.isInteger(value.headGeneration) &&
    value.headGeneration >= 1 &&
    isAcademicEligibilityDecisionDto(value.eligibilityDecision)
  )
}

export function isAcademicActivationResultDto(value) {
  return (
    hasExactKeys(value, ACTIVATION_KEYS) &&
    value.schemaVersion === 'noticepilot.academicActivationResult.v0.1' &&
    ['created', 'activated', 'already_active'].includes(value.status) &&
    hasAcademicIdentity(value)
  )
}

export function isAcademicEventStatusDto(value) {
  return hasExactKeys(value, STATUS_KEYS) && hasAcademicIdentity(value)
}

export function isAcademicRuntimeReadinessDto(value) {
  return hasExactKeys(value, READINESS_KEYS) && value.status === 'ready'
}

function requireDto(value, validator) {
  if (!validator(value)) {
    throw new ReferenceFeedGatewayError()
  }
  return value
}

export class PythonAcademicRuntimeGateway extends PythonReferenceFeedGateway {
  constructor({ databaseUrl, bridgePath = DEFAULT_BRIDGE_PATH, ...options } = {}) {
    if (typeof databaseUrl !== 'string' || databaseUrl.length === 0) {
      throw new TypeError('Academic PostgreSQL database URL is required.')
    }
    // The bridge reads this value only from its inherited process environment;
    // it is intentionally never passed as a command-line argument.
    super({
      ...options,
      bridgePath,
      bridgeEnvironment: {
        NOTICEPILOT_ACADEMIC_DATABASE_URL: databaseUrl,
      },
    })
  }

  async getAcademicRuntimeReadiness() {
    return requireDto(
      await this._request('get_readiness', {}),
      isAcademicRuntimeReadinessDto,
    )
  }

  async activateAcademicRevision({
    calendarEvent,
    revision,
    authority,
    expectedActiveRevisionId,
    expectedHeadGeneration,
  }) {
    return requireDto(
      await this._request('activate_academic_revision', {
        calendarEvent,
        revision,
        authority,
        expectedActiveRevisionId,
        expectedHeadGeneration,
      }),
      isAcademicActivationResultDto,
    )
  }

  async getAcademicEventStatus({ calendarEventId }) {
    return requireDto(
      await this._request('get_academic_event_status', { calendarEventId }),
      isAcademicEventStatusDto,
    )
  }

  async renderAcademicDirectFeed({ token }) {
    const result = requireDto(
      await this._request('render_academic_direct_feed', { token }),
      isAcademicDirectFeedRenderDto,
    )
    return {
      body: decodeCanonicalBase64(result.bodyBase64),
      eventCount: result.eventCount,
    }
  }

  async provisionAcademicDirectFeed({ subscriptionProfile, subscriptionBundles }) {
    return requireDto(
      await this._request('provision_academic_direct_feed', { subscriptionProfile, subscriptionBundles }),
      isAcademicDirectFeedProvisionResultDto,
    )
  }
}

export function createPythonAcademicRuntimeGateway(options) {
  return new PythonAcademicRuntimeGateway(options)
}
