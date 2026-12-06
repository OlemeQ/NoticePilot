import express, { Router } from 'express'
import { createGlobalFixedWindowLimiter } from '../services/publicAcademicProvisionLimiter.js'
import { ReferenceFeedGatewayError } from '../services/referenceFeedGateway.js'
import { requirePublicAcademicBetaCampusSelection } from '../../../shared/publicAcademicBetaPolicy.js'

const REQUEST_KEYS = new Set(['schemaVersion', 'subscriptionProfile', 'subscriptionBundles'])
const NOT_FOUND = Buffer.from('not found', 'utf8')
const DEFAULT_PROVISIONING_LIMITER = createGlobalFixedWindowLimiter()
export function sendAcademicProvisionJson(response, statusCode, value, { retryAfter = null } = {}) {
  const body = Buffer.from(JSON.stringify(value), 'utf8')
  response.set({ 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': String(body.length), 'Cache-Control': 'no-store', 'Content-Security-Policy': "default-src 'none'", 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff' })
  if (retryAfter !== null) response.set('Retry-After', String(retryAfter))
  response.status(statusCode).end(body)
}
export function sendAcademicProvisionError(response, statusCode, type, message, options) { sendAcademicProvisionJson(response, statusCode, { error: { type, message } }, options) }
function isLoopbackHost(value) {
  if (typeof value !== 'string') return false
  if (/^localhost(?::\d+)?$/i.test(value) || /^\[::1\](?::\d+)?$/i.test(value) || /^::1$/i.test(value)) return true
  const match = /^((?:\d+\.){3}\d+)(?::\d+)?$/.exec(value)
  if (!match) return false
  const octets = match[1].split('.').map(Number)
  return octets[0] === 127 && octets.every((octet) => Number.isInteger(octet) && octet >= 0 && octet <= 255)
}
function validRequest(value) { return value && typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === 3 && Object.keys(value).every((k) => REQUEST_KEYS.has(k)) && value.schemaVersion === 'noticepilot.academicDirectFeedProvisionRequest.v0.1' && value.subscriptionProfile && typeof value.subscriptionProfile === 'object' && !Array.isArray(value.subscriptionProfile) && Array.isArray(value.subscriptionBundles) }
export function createAcademicDirectFeedProvisionRouter({ enabled, gateway, publicBetaEnabled = false, provisioningLimiter = DEFAULT_PROVISIONING_LIMITER } = {}) {
  const resolvedProvisioningLimiter = provisioningLimiter ?? DEFAULT_PROVISIONING_LIMITER
  const router = Router({ caseSensitive: true, strict: true }); const parser = express.json({ limit: '16kb', strict: true })
  router.use((request, response, next) => { if (!isLoopbackHost(request.get('host'))) { response.set({ 'Content-Type': 'text/plain; charset=utf-8', 'Content-Length': String(NOT_FOUND.length), 'Cache-Control': 'no-store', 'Content-Security-Policy': "default-src 'none'", 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff' }).status(404).end(NOT_FOUND); return } next() })
  router.post('/academic', parser, async (request, response) => {
    if (!request.is('application/json') || !validRequest(request.body)) { sendAcademicProvisionError(response, 400, 'invalid_request', 'Request body has an invalid academic direct-feed provisioning shape.'); return }
    if (publicBetaEnabled) {
      try {
        requirePublicAcademicBetaCampusSelection(
          request.body.subscriptionProfile?.campusSelection?.selectedCampuses,
        )
      } catch (error) {
        if (error?.type !== 'unsupported_campus_selection') throw error
        sendAcademicProvisionError(response, 400, 'unsupported_campus_selection', 'The public academic beta supports Chuncheon, Samcheok, and Dogye only.')
        return
      }
    }
    if (!enabled || !gateway) { sendAcademicProvisionError(response, 503, 'academic_direct_feed_unavailable', 'The academic direct feed is unavailable.', { retryAfter: 300 }); return }
    const limitResult = resolvedProvisioningLimiter.consume()
    if (limitResult?.allowed !== true) {
      const retryAfter = Number.isFinite(limitResult?.retryAfterSeconds)
        ? Math.max(1, Math.ceil(limitResult.retryAfterSeconds))
        : 1
      sendAcademicProvisionError(response, 429, 'academic_provisioning_rate_limited', 'Academic subscription provisioning is temporarily rate limited.', { retryAfter })
      return
    }
    try { const result = await gateway.provisionAcademicDirectFeed({ subscriptionProfile: request.body.subscriptionProfile, subscriptionBundles: request.body.subscriptionBundles }); sendAcademicProvisionJson(response, 201, result) } catch (error) { if (error instanceof ReferenceFeedGatewayError && error.code === 'invalid_request') sendAcademicProvisionError(response, 400, 'invalid_request', 'Request body has an invalid academic direct-feed provisioning shape.'); else if (error instanceof ReferenceFeedGatewayError && error.code === 'conflict') sendAcademicProvisionError(response, 409, 'academic_direct_feed_conflict', 'The academic direct feed conflicts with existing profile state.'); else sendAcademicProvisionError(response, 503, 'academic_direct_feed_unavailable', 'The academic direct feed is unavailable.', { retryAfter: 300 }) }
  })
  router.use((error, _request, response, next) => {
    if (error?.type === 'entity.parse.failed') { sendAcademicProvisionError(response, 400, 'invalid_request', 'Request body has an invalid academic direct-feed provisioning shape.'); return }
    if (error?.type === 'entity.too.large') { sendAcademicProvisionError(response, 413, 'request_too_large', 'Request body exceeds the allowed size limit.'); return }
    next(error)
  })
  return router
}
