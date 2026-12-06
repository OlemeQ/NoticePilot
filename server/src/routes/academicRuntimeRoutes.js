import { createHash, timingSafeEqual } from 'node:crypto'
import express, { Router } from 'express'
import { ReferenceFeedGatewayError } from '../services/referenceFeedGateway.js'
import {
  isAcademicActivationResultDto,
  isAcademicEventStatusDto,
  isAcademicRuntimeReadinessDto,
} from '../services/academicRuntimeGateway.js'

const ACTIVATION_KEYS = new Set([
  'calendarEvent',
  'revision',
  'authority',
  'expectedActiveRevisionId',
  'expectedHeadGeneration',
])
const EVENT_ID = /^evt_[0-9a-f]{32}$/

function digest(value) {
  return createHash('sha256').update(value, 'utf8').digest()
}

function isExactRecord(value, keys) {
  return (
    value !== null &&
    typeof value === 'object' &&
    !Array.isArray(value) &&
    Object.keys(value).length === keys.size &&
    Object.keys(value).every((key) => keys.has(key))
  )
}

function sendError(response, statusCode, type, message) {
  response.set('Cache-Control', 'no-store').status(statusCode).json({
    error: { type, message },
  })
}

function sendUnavailable(response) {
  sendError(
    response,
    503,
    'academic_runtime_unavailable',
    'The academic runtime is unavailable.',
  )
}

function createAdminGuard({ enabled, adminKey }) {
  const expectedDigest = enabled ? digest(adminKey) : null
  return (request, response, next) => {
    if (!enabled || expectedDigest === null) {
      sendUnavailable(response)
      return
    }
    const authorization = request.get('authorization') || ''
    const match = /^Bearer ([^\s]+)$/.exec(authorization)
    const presentedDigest = digest(match?.[1] || '')
    if (!match || !timingSafeEqual(expectedDigest, presentedDigest)) {
      response.set('WWW-Authenticate', 'Bearer')
      sendError(
        response,
        401,
        'unauthorized',
        'A valid academic runtime administrator credential is required.',
      )
      return
    }
    next()
  }
}

function gatewayStatus(error) {
  if (!(error instanceof ReferenceFeedGatewayError)) {
    return 503
  }
  if (error.code === 'not_found') {
    return 404
  }
  if (error.code === 'conflict') {
    return 409
  }
  if (error.code === 'integrity_error') {
    return 503
  }
  return 503
}

function sendGatewayError(response, error) {
  const status = gatewayStatus(error)
  if (status === 404) {
    sendError(response, 404, 'academic_event_not_found', 'The academic event does not exist.')
    return
  }
  if (status === 409) {
    sendError(response, 409, 'academic_activation_conflict', 'The academic event head changed.')
    return
  }
  sendUnavailable(response)
}

function requireActivationJson(request, response, next) {
  if (!request.is('application/json') || !isExactRecord(request.body, ACTIVATION_KEYS)) {
    sendError(response, 400, 'invalid_request', 'Request body has an invalid academic activation shape.')
    return
  }
  next()
}

export function createAcademicRuntimeRouter({ enabled, adminKey, gateway } = {}) {
  const router = Router({ caseSensitive: true, strict: true })
  const adminGuard = createAdminGuard({ enabled, adminKey })
  const jsonParser = express.json({ limit: '128kb', strict: true })

  router.get('/readiness', async (_request, response) => {
    response.set('Cache-Control', 'no-store')
    if (!enabled || !gateway) {
      response.status(503).json({ status: 'unavailable' })
      return
    }
    try {
      const result = await gateway.getAcademicRuntimeReadiness()
      if (!isAcademicRuntimeReadinessDto(result)) {
        response.status(503).json({ status: 'unavailable' })
        return
      }
      response.status(200).json({ status: 'ready' })
    } catch {
      response.status(503).json({ status: 'unavailable' })
    }
  })

  router.post('/activate', adminGuard, jsonParser, requireActivationJson, async (request, response) => {
    response.set('Cache-Control', 'no-store')
    try {
      const result = await gateway.activateAcademicRevision(request.body)
      if (!isAcademicActivationResultDto(result)) {
        sendUnavailable(response)
        return
      }
      response.status(result.status === 'created' ? 201 : 200).json(result)
    } catch (error) {
      sendGatewayError(response, error)
    }
  })

  router.get('/:calendarEventId', adminGuard, async (request, response) => {
    response.set('Cache-Control', 'no-store')
    if (!EVENT_ID.test(request.params.calendarEventId)) {
      sendError(response, 404, 'academic_event_not_found', 'The academic event does not exist.')
      return
    }
    try {
      const result = await gateway.getAcademicEventStatus({
        calendarEventId: request.params.calendarEventId,
      })
      if (!isAcademicEventStatusDto(result)) {
        sendUnavailable(response)
        return
      }
      response.status(200).json(result)
    } catch (error) {
      sendGatewayError(response, error)
    }
  })

  return router
}
