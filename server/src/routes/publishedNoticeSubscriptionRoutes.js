import { calendarRequestDiagnostics } from './calendarRequestDiagnostics.js'
import { createHash, timingSafeEqual } from 'node:crypto'
import express, { Router } from 'express'
import { isCanonicalPublishedNoticeBoardIds } from '../config/publishedNoticePersonalCalendarConfig.js'
import { ReferenceFeedGatewayError } from '../services/referenceFeedGateway.js'

const CREATE_KEYS = new Set(['schemaVersion', 'calendarName', 'selection'])
const REPLACE_KEYS = new Set([
  'schemaVersion',
  'expectedProfileRevision',
  'calendarName',
  'selection',
])
const SELECTION_KEYS = new Set(['boardIds'])
const PROVISION_KEYS = new Set([
  'schemaVersion',
  'profileId',
  'profileRevision',
  'feedId',
  'calendarName',
  'selection',
  'status',
  'tokenFingerprint',
  'subscriptionPath',
  'issuedAt',
  'persistsAcrossRestart',
])
const PROFILE_ID = /^subprof_[0-9a-f]{32}$/
const FEED_ID = /^feed_[0-9a-f]{32}$/
const TOKEN_PATH = /^\/calendar\/published\/[A-Za-z0-9_-]{32,256}\.ics$/
const OFFSET_DATETIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/
const TOKEN_FILE_PATTERN = /^([A-Za-z0-9_-]{32,256})\.ics$/
const PUBLIC_NOT_FOUND = Buffer.from('not found', 'utf8')
const PUBLIC_UNAVAILABLE = Buffer.from('temporarily unavailable', 'utf8')
const STATUS_KEYS = new Set([
  'schemaVersion',
  'profileId',
  'profileRevision',
  'feedId',
  'calendarName',
  'selection',
  'status',
  'tokenFingerprint',
  'createdAt',
  'updatedAt',
  'tokenRotatedAt',
  'persistsAcrossRestart',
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

function isBoardSelection(value) {
  return (
    hasExactKeys(value, SELECTION_KEYS) &&
    isCanonicalPublishedNoticeBoardIds(value.boardIds)
  )
}

function isCanonicalBoardSelection(value) {
  return isBoardSelection(value)
}

function isTimestamp(value) {
  return (
    typeof value === 'string' &&
    OFFSET_DATETIME.test(value) &&
    Number.isFinite(Date.parse(value))
  )
}

export function isPublishedNoticeProvisionDto(value) {
  return (
    hasExactKeys(value, PROVISION_KEYS) &&
    value.schemaVersion === 'noticepilot.publishedNoticeFeedProvisionResult.v0.1' &&
    PROFILE_ID.test(value.profileId) &&
    Number.isInteger(value.profileRevision) &&
    value.profileRevision >= 1 &&
    FEED_ID.test(value.feedId) &&
    isCalendarName(value.calendarName) &&
    isCanonicalBoardSelection(value.selection) &&
    value.status === 'active' &&
    /^[0-9a-f]{12}$/.test(value.tokenFingerprint) &&
    TOKEN_PATH.test(value.subscriptionPath) &&
    isTimestamp(value.issuedAt) &&
    value.persistsAcrossRestart === true
  )
}

export function isPublishedNoticeStatusDto(value) {
  if (
    !hasExactKeys(value, STATUS_KEYS) ||
    value.schemaVersion !== 'noticepilot.publishedNoticeFeedStatus.v0.1' ||
    !PROFILE_ID.test(value.profileId) ||
    !Number.isInteger(value.profileRevision) ||
    value.profileRevision < 1 ||
    !FEED_ID.test(value.feedId) ||
    !isCalendarName(value.calendarName) ||
    !isCanonicalBoardSelection(value.selection) ||
    !['active', 'revoked'].includes(value.status) ||
    !/^[0-9a-f]{12}$/.test(value.tokenFingerprint) ||
    !isTimestamp(value.createdAt) ||
    !isTimestamp(value.updatedAt) ||
    !isTimestamp(value.tokenRotatedAt) ||
    value.persistsAcrossRestart !== true
  ) {
    return false
  }
  const created = Date.parse(value.createdAt)
  const updated = Date.parse(value.updatedAt)
  const rotated = Date.parse(value.tokenRotatedAt)
  return created <= rotated && rotated <= updated
}

function isCreateRequest(value) {
  return (
    hasExactKeys(value, CREATE_KEYS) &&
    value.schemaVersion === 'noticepilot.publishedNoticeFeedCreateRequest.v0.1' &&
    isCalendarName(value.calendarName) &&
    isBoardSelection(value.selection)
  )
}

function isReplaceRequest(value) {
  return (
    hasExactKeys(value, REPLACE_KEYS) &&
    value.schemaVersion === 'noticepilot.publishedNoticeProfileReplaceRequest.v0.1' &&
    Number.isInteger(value.expectedProfileRevision) &&
    value.expectedProfileRevision >= 1 &&
    isCalendarName(value.calendarName) &&
    isBoardSelection(value.selection)
  )
}

function isExactEmptyObject(value) {
  return hasExactKeys(value, new Set())
}

function digest(value) {
  return createHash('sha256').update(value, 'utf8').digest()
}

function isLoopbackHost(value) {
  if (typeof value !== 'string') return false
  if (/^localhost(?::\d+)?$/i.test(value) || /^\[::1\](?::\d+)?$/i.test(value) || /^::1$/i.test(value)) return true
  const match = /^((?:\d+\.){3}\d+)(?::\d+)?$/.exec(value)
  if (!match) return false
  const octets = match[1].split('.').map(Number)
  return octets[0] === 127 && octets.every((octet) => Number.isInteger(octet) && octet >= 0 && octet <= 255)
}

function sendJson(response, statusCode, value, { retryAfter = null } = {}) {
  const body = Buffer.from(JSON.stringify(value), 'utf8')
  response
    .set({
      'Content-Type': 'application/json; charset=utf-8',
      'Content-Length': String(body.length),
      'Cache-Control': 'no-store',
      'Content-Security-Policy': "default-src 'none'",
      'Referrer-Policy': 'no-referrer',
      'X-Content-Type-Options': 'nosniff',
    })
  if (retryAfter !== null) {
    response.set('Retry-After', String(retryAfter))
  }
  response.status(statusCode).end(body)
}

function sendError(response, statusCode, type, message, options) {
  sendJson(response, statusCode, { error: { type, message } }, options)
}

function sendUnavailable(response) {
  sendError(
    response,
    503,
    'published_notice_subscription_unavailable',
    'The published-notice subscription runtime is unavailable.',
    { retryAfter: 300 },
  )
}

function gatewayStatus(error) {
  if (!(error instanceof ReferenceFeedGatewayError)) return 503
  if (error.code === 'invalid_request') return 400
  if (error.code === 'not_found') return 404
  if (error.code === 'conflict') return 409
  return 503
}

function sendGatewayError(response, error) {
  const status = gatewayStatus(error)
  if (status === 400) {
    sendError(response, 400, 'invalid_request', 'The published-notice subscription request is invalid.')
    return
  }
  if (status === 404) {
    sendError(response, 404, 'published_notice_subscription_not_found', 'The published-notice subscription does not exist.')
    return
  }
  if (status === 409) {
    sendError(response, 409, 'published_notice_subscription_conflict', 'The published-notice subscription changed concurrently.')
    return
  }
  sendUnavailable(response)
}

function createHostGuard() {
  return (request, response, next) => {
    if (!isLoopbackHost(request.get('host'))) {
      response
        .set({
          'Content-Type': 'text/plain; charset=utf-8',
          'Content-Length': '9',
          'Cache-Control': 'no-store',
          'Content-Security-Policy': "default-src 'none'",
          'Referrer-Policy': 'no-referrer',
          'X-Content-Type-Options': 'nosniff',
        })
        .status(404)
        .end('not found')
      return
    }
    next()
  }
}

function createAdminGuard({ enabled, adminKey }) {
  const expectedDigest = enabled && typeof adminKey === 'string' ? digest(adminKey) : null
  return (request, response, next) => {
    if (!enabled || expectedDigest === null) {
      sendUnavailable(response)
      return
    }
    const match = /^Bearer ([^\s]+)$/.exec(request.get('authorization') || '')
    const presentedDigest = digest(match?.[1] || '')
    if (!match || !timingSafeEqual(expectedDigest, presentedDigest)) {
      response.set('WWW-Authenticate', 'Bearer')
      sendError(
        response,
        401,
        'unauthorized',
        'A valid published-notice administrator credential is required.',
      )
      return
    }
    next()
  }
}

export function createPublishedNoticeSubscriptionApiRouter({
  enabled,
  adminKey,
  gateway,
} = {}) {
  const router = Router({ caseSensitive: true, strict: true })
  const hostGuard = createHostGuard()
  const adminGuard = createAdminGuard({ enabled, adminKey })
  const parser = express.json({ limit: '16kb', strict: true })

  router.post('/published', hostGuard, adminGuard, parser, async (request, response) => {
    if (!request.is('application/json') || !isCreateRequest(request.body)) {
      sendError(response, 400, 'invalid_request', 'Request body has an invalid published-notice subscription shape.')
      return
    }
    if (!gateway) {
      sendUnavailable(response)
      return
    }
    try {
      const result = await gateway.createPublishedNoticeSubscription({
        calendarName: request.body.calendarName,
        boardIds: request.body.selection.boardIds,
      })
      if (!isPublishedNoticeProvisionDto(result)) {
        throw new Error('invalid published-notice provision DTO')
      }
      sendJson(response, 201, result)
    } catch (error) {
      sendGatewayError(response, error)
    }
  })

  router.get('/published/:profileId', hostGuard, adminGuard, async (request, response) => {
    if (!PROFILE_ID.test(request.params.profileId)) {
      sendError(response, 404, 'published_notice_subscription_not_found', 'The published-notice subscription does not exist.')
      return
    }
    if (!gateway) {
      sendUnavailable(response)
      return
    }
    try {
      const result = await gateway.getPublishedNoticeSubscriptionStatus({
        profileId: request.params.profileId,
      })
      if (!isPublishedNoticeStatusDto(result)) {
        throw new Error('invalid published-notice status DTO')
      }
      sendJson(response, 200, result)
    } catch (error) {
      sendGatewayError(response, error)
    }
  })

  router.put('/published/:profileId/profile', hostGuard, adminGuard, parser, async (request, response) => {
    if (!PROFILE_ID.test(request.params.profileId)) {
      sendError(response, 404, 'published_notice_subscription_not_found', 'The published-notice subscription does not exist.')
      return
    }
    if (!request.is('application/json') || !isReplaceRequest(request.body)) {
      sendError(response, 400, 'invalid_request', 'Request body has an invalid published-notice profile shape.')
      return
    }
    if (!gateway) {
      sendUnavailable(response)
      return
    }
    try {
      const result = await gateway.replacePublishedNoticeSubscriptionProfile({
        profileId: request.params.profileId,
        expectedProfileRevision: request.body.expectedProfileRevision,
        calendarName: request.body.calendarName,
        boardIds: request.body.selection.boardIds,
      })
      if (!isPublishedNoticeStatusDto(result)) {
        throw new Error('invalid published-notice status DTO')
      }
      sendJson(response, 200, result)
    } catch (error) {
      sendGatewayError(response, error)
    }
  })

  router.post('/published/:profileId/rotate', hostGuard, adminGuard, parser, async (request, response) => {
    if (!PROFILE_ID.test(request.params.profileId)) {
      sendError(response, 404, 'published_notice_subscription_not_found', 'The published-notice subscription does not exist.')
      return
    }
    if (!request.is('application/json') || !isExactEmptyObject(request.body)) {
      sendError(response, 400, 'invalid_request', 'Request body must be exactly {}.')
      return
    }
    if (!gateway) {
      sendUnavailable(response)
      return
    }
    try {
      const result = await gateway.rotatePublishedNoticeSubscriptionCapability({
        profileId: request.params.profileId,
      })
      if (!isPublishedNoticeProvisionDto(result)) {
        throw new Error('invalid published-notice provision DTO')
      }
      sendJson(response, 200, result)
    } catch (error) {
      sendGatewayError(response, error)
    }
  })

  router.delete('/published/:profileId', hostGuard, adminGuard, async (request, response) => {
    if (!PROFILE_ID.test(request.params.profileId)) {
      sendError(response, 404, 'published_notice_subscription_not_found', 'The published-notice subscription does not exist.')
      return
    }
    const contentLength = request.get('content-length')
    if (
      request.get('transfer-encoding') !== undefined ||
      (contentLength !== undefined && contentLength !== '0')
    ) {
      sendError(response, 400, 'invalid_request', 'DELETE must not include a request body.')
      return
    }
    if (!gateway) {
      sendUnavailable(response)
      return
    }
    try {
      const result = await gateway.revokePublishedNoticeSubscription({
        profileId: request.params.profileId,
      })
      if (!isPublishedNoticeStatusDto(result) || result.status !== 'revoked') {
        throw new Error('invalid published-notice status DTO')
      }
      response.set('Cache-Control', 'no-store').status(204).end()
    } catch (error) {
      if (gatewayStatus(error) === 404) {
        response.set('Cache-Control', 'no-store').status(204).end()
        return
      }
      sendUnavailable(response)
    }
  })

  router.use('/published', hostGuard, adminGuard, (_request, response) => {
    sendError(
      response,
      404,
      'published_notice_subscription_not_found',
      'The published-notice subscription does not exist.',
    )
  })

  router.use((error, _request, response, next) => {
    if (error?.type === 'entity.parse.failed') {
      sendError(response, 400, 'invalid_request', 'Request body has an invalid published-notice subscription shape.')
      return
    }
    if (error?.type === 'entity.too.large') {
      sendError(response, 413, 'request_too_large', 'Request body exceeds the allowed size limit.')
      return
    }
    next(error)
  })

  return router
}

export function sendPublishedNoticePublicBody(
  request,
  response,
  { statusCode, body, retryAfter = null },
) {
  response.set({
    'Content-Type': 'text/plain; charset=utf-8',
    'Content-Length': String(body.length),
    'Cache-Control': 'no-store',
    'Content-Security-Policy': "default-src 'none'",
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
  })
  if (retryAfter !== null) {
    response.set('Retry-After', String(retryAfter))
  }
  response.status(statusCode)
  if (request.method === 'HEAD') {
    response.end()
    return
  }
  response.end(body)
}

function sendPublicNotFound(request, response) {
  sendPublishedNoticePublicBody(request, response, {
    statusCode: 404,
    body: PUBLIC_NOT_FOUND,
  })
}

function sendPublicUnavailable(request, response) {
  sendPublishedNoticePublicBody(request, response, {
    statusCode: 503,
    body: PUBLIC_UNAVAILABLE,
    retryAfter: 300,
  })
}

function sendPublicSuccess(request, response, body) {
  response.set({
    'Content-Type': 'text/calendar; charset=utf-8',
    'Content-Disposition': 'inline; filename="noticepilot-published.ics"',
    'Content-Length': String(body.length),
    'Cache-Control': 'no-store',
    'Content-Security-Policy': "default-src 'none'",
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
  })
  response.status(200)
  if (request.method === 'HEAD') {
    response.end()
    return
  }
  response.end(body)
}

export function createPublishedNoticeFeedRouter({ enabled, gateway, diagnose } = {}) {
  const router = Router({ caseSensitive: true, strict: true })
  router.use(calendarRequestDiagnostics('published', diagnose))

  router.all('/:tokenFile', async (request, response) => {
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      sendPublicNotFound(request, response)
      return
    }
    if (request.originalUrl.includes('?') || request.originalUrl.includes('%')) {
      sendPublicNotFound(request, response)
      return
    }
    const match = TOKEN_FILE_PATTERN.exec(request.params.tokenFile)
    if (!enabled || !gateway || match === null) {
      sendPublicNotFound(request, response)
      return
    }
    try {
      const result = await gateway.renderPublishedNoticeFeed({ token: match[1] })
      if (
        !result ||
        !Buffer.isBuffer(result.body) ||
        !Number.isInteger(result.eventCount) ||
        result.eventCount < 0
      ) {
        sendPublicUnavailable(request, response)
        return
      }
      sendPublicSuccess(request, response, result.body)
    } catch (error) {
      response.locals.calendarDiagnosticReason = error instanceof ReferenceFeedGatewayError && error.code === 'timeout'
        ? 'timeout' : 'unavailable'
      if (
        error instanceof ReferenceFeedGatewayError &&
        (error.code === 'not_found' || error.code === 'invalid_request')
      ) {
        response.locals.calendarDiagnosticReason = 'not_found'
        sendPublicNotFound(request, response)
        return
      }
      sendPublicUnavailable(request, response)
    }
  })

  router.use((request, response) => {
    sendPublicNotFound(request, response)
  })
  return router
}
