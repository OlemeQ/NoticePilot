import { fileURLToPath } from 'node:url'
import { isCanonicalPublishedNoticeBoardIds } from '../config/publishedNoticePersonalCalendarConfig.js'
import {
  PythonReferenceFeedGateway,
  ReferenceFeedGatewayError,
} from './referenceFeedGateway.js'

const DEFAULT_BRIDGE_PATH = fileURLToPath(
  new URL('../../python/published_notice_subscription_bridge.py', import.meta.url),
)
const PROVISION_KEYS = new Set([
  'schemaVersion', 'profileId', 'profileRevision', 'feedId', 'calendarName',
  'selection', 'status', 'tokenFingerprint', 'subscriptionPath', 'issuedAt',
  'persistsAcrossRestart',
])
const STATUS_KEYS = new Set([
  'schemaVersion', 'profileId', 'profileRevision', 'feedId', 'calendarName',
  'selection', 'status', 'tokenFingerprint', 'createdAt', 'updatedAt',
  'tokenRotatedAt', 'persistsAcrossRestart',
])
const RENDER_KEYS = new Set(['schemaVersion', 'eventCount', 'bodyBase64'])
const PROFILE_ID = /^subprof_[0-9a-f]{32}$/
const FEED_ID = /^feed_[0-9a-f]{32}$/
const TOKEN_PATH = /^\/calendar\/published\/[A-Za-z0-9_-]{32,256}\.ics$/
const OFFSET_DATETIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/
const STANDARD_BASE64 = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/
const CREATE_REQUEST_KEYS = new Set(['calendarName', 'boardIds'])
const REPLACE_REQUEST_KEYS = new Set([
  'profileId',
  'expectedProfileRevision',
  'calendarName',
  'boardIds',
])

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

function isCalendarName(value) {
  return (
    typeof value === 'string' &&
    value.length >= 1 &&
    value.length <= 120 &&
    value === value.trim() &&
    !/[\u0000-\u001f\u007f]/u.test(value)
  )
}

function isSelection(value) {
  return (
    hasExactKeys(value, new Set(['boardIds'])) &&
    isCanonicalPublishedNoticeBoardIds(value.boardIds)
  )
}

function isTimestamp(value) {
  return typeof value === 'string' && OFFSET_DATETIME.test(value) && Number.isFinite(Date.parse(value))
}

function hasSharedIdentity(value) {
  return (
    PROFILE_ID.test(value.profileId) &&
    Number.isInteger(value.profileRevision) &&
    value.profileRevision >= 1 &&
    FEED_ID.test(value.feedId) &&
    isCalendarName(value.calendarName) &&
    isSelection(value.selection) &&
    /^[0-9a-f]{12}$/.test(value.tokenFingerprint) &&
    value.persistsAcrossRestart === true
  )
}

export function isPublishedNoticeProvisionDto(value) {
  return (
    hasExactKeys(value, PROVISION_KEYS) &&
    value.schemaVersion === 'noticepilot.publishedNoticeFeedProvisionResult.v0.1' &&
    hasSharedIdentity(value) &&
    value.status === 'active' &&
    TOKEN_PATH.test(value.subscriptionPath) &&
    isTimestamp(value.issuedAt)
  )
}

export function isPublishedNoticeStatusDto(value) {
  if (
    !hasExactKeys(value, STATUS_KEYS) ||
    value.schemaVersion !== 'noticepilot.publishedNoticeFeedStatus.v0.1' ||
    !hasSharedIdentity(value) ||
    !['active', 'revoked'].includes(value.status) ||
    !isTimestamp(value.createdAt) ||
    !isTimestamp(value.updatedAt) ||
    !isTimestamp(value.tokenRotatedAt)
  ) {
    return false
  }
  const created = Date.parse(value.createdAt)
  const updated = Date.parse(value.updatedAt)
  const rotated = Date.parse(value.tokenRotatedAt)
  return created <= rotated && rotated <= updated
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

export function isPublishedNoticeRenderDto(value) {
  return (
    hasExactKeys(value, RENDER_KEYS) &&
    value.schemaVersion === 'noticepilot.publishedNoticeFeedRender.v0.1' &&
    Number.isInteger(value.eventCount) &&
    value.eventCount >= 0 &&
    decodeCanonicalBase64(value.bodyBase64) !== null
  )
}

function requireDto(value, validator) {
  if (!validator(value)) {
    throw new ReferenceFeedGatewayError()
  }
  return value
}

export class PythonPublishedNoticeSubscriptionGateway extends PythonReferenceFeedGateway {
  constructor({ databaseUrl, bridgePath = DEFAULT_BRIDGE_PATH, ...options } = {}) {
    if (typeof databaseUrl !== 'string' || databaseUrl.length === 0) {
      throw new TypeError('Published-notice PostgreSQL database URL is required.')
    }
    super({
      ...options,
      bridgePath,
      bridgeEnvironment: {
        NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL: databaseUrl,
      },
    })
  }

  async createPublishedNoticeSubscription(params) {
    if (
      !hasExactKeys(params, CREATE_REQUEST_KEYS) ||
      !isCalendarName(params.calendarName) ||
      !isCanonicalPublishedNoticeBoardIds(params.boardIds)
    ) {
      throw new TypeError('Invalid published-notice subscription request.')
    }
    const { calendarName, boardIds } = params
    return requireDto(
      await this._request('create_published_notice_subscription', {
        calendarName,
        boardIds,
      }),
      isPublishedNoticeProvisionDto,
    )
  }

  async getPublishedNoticeSubscriptionStatus({ profileId }) {
    return requireDto(
      await this._request('get_published_notice_subscription_status', { profileId }),
      isPublishedNoticeStatusDto,
    )
  }

  async replacePublishedNoticeSubscriptionProfile(params) {
    if (
      !hasExactKeys(params, REPLACE_REQUEST_KEYS) ||
      typeof params.profileId !== 'string' ||
      !PROFILE_ID.test(params.profileId) ||
      !Number.isInteger(params.expectedProfileRevision) ||
      params.expectedProfileRevision < 1 ||
      !isCalendarName(params.calendarName) ||
      !isCanonicalPublishedNoticeBoardIds(params.boardIds)
    ) {
      throw new TypeError('Invalid published-notice profile request.')
    }
    const {
      profileId,
      expectedProfileRevision,
      calendarName,
      boardIds,
    } = params
    return requireDto(
      await this._request('replace_published_notice_subscription_profile', {
        profileId,
        expectedProfileRevision,
        calendarName,
        boardIds,
      }),
      isPublishedNoticeStatusDto,
    )
  }

  async rotatePublishedNoticeSubscriptionCapability({ profileId }) {
    return requireDto(
      await this._request('rotate_published_notice_subscription_capability', {
        profileId,
      }),
      isPublishedNoticeProvisionDto,
    )
  }

  async revokePublishedNoticeSubscription({ profileId }) {
    return requireDto(
      await this._request('revoke_published_notice_subscription', { profileId }),
      isPublishedNoticeStatusDto,
    )
  }

  async renderPublishedNoticeFeed({ token }) {
    const result = requireDto(
      await this._request('render_published_notice_feed', { token }),
      isPublishedNoticeRenderDto,
    )
    return {
      body: decodeCanonicalBase64(result.bodyBase64),
      eventCount: result.eventCount,
    }
  }
}

export function createPythonPublishedNoticeSubscriptionGateway(options) {
  return new PythonPublishedNoticeSubscriptionGateway(options)
}
