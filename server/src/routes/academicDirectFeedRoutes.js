import { calendarRequestDiagnostics } from './calendarRequestDiagnostics.js'
import { Router } from 'express'
import { ReferenceFeedGatewayError } from '../services/referenceFeedGateway.js'

const TOKEN_FILE_PATTERN = /^([A-Za-z0-9_-]{32,256})\.ics$/
export const ACADEMIC_DIRECT_FEED_NOT_FOUND_BODY = Buffer.from('not found', 'utf8')
export const ACADEMIC_DIRECT_FEED_UNAVAILABLE_BODY = Buffer.from(
  'temporarily unavailable',
  'utf8',
)

export function sendAcademicDirectFeedPublicBody(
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

function sendNotFound(request, response) {
  sendAcademicDirectFeedPublicBody(request, response, {
    statusCode: 404,
    body: ACADEMIC_DIRECT_FEED_NOT_FOUND_BODY,
  })
}

function sendUnavailable(request, response) {
  sendAcademicDirectFeedPublicBody(request, response, {
    statusCode: 503,
    body: ACADEMIC_DIRECT_FEED_UNAVAILABLE_BODY,
    retryAfter: 300,
  })
}

function sendSuccess(request, response, body) {
  response.set({
    'Content-Type': 'text/calendar; charset=utf-8',
    'Content-Disposition': 'inline; filename="noticepilot-academic.ics"',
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

export function createAcademicDirectFeedRouter({ enabled, gateway, diagnose } = {}) {
  const router = Router({ caseSensitive: true, strict: true })
  router.use(calendarRequestDiagnostics('academic', diagnose))

  router.all('/:tokenFile', async (request, response) => {
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      sendNotFound(request, response)
      return
    }
    const tokenMatch = TOKEN_FILE_PATTERN.exec(request.params.tokenFile)
    if (!enabled || !gateway || tokenMatch === null) {
      sendNotFound(request, response)
      return
    }
    try {
      const result = await gateway.renderAcademicDirectFeed({ token: tokenMatch[1] })
      if (
        !result ||
        !Buffer.isBuffer(result.body) ||
        !Number.isInteger(result.eventCount) ||
        result.eventCount < 0
      ) {
        sendUnavailable(request, response)
        return
      }
      sendSuccess(request, response, result.body)
    } catch (error) {
      response.locals.calendarDiagnosticReason = error instanceof ReferenceFeedGatewayError && error.code === 'timeout'
        ? 'timeout' : 'unavailable'
      if (
        error instanceof ReferenceFeedGatewayError &&
        (error.code === 'not_found' || error.code === 'invalid_request')
      ) {
        response.locals.calendarDiagnosticReason = 'not_found'
        sendNotFound(request, response)
        return
      }
      sendUnavailable(request, response)
    }
  })

  router.use((request, response) => {
    sendNotFound(request, response)
  })
  return router
}
