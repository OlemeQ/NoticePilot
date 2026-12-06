import { createCalendarDiagnosticWriter } from '../../shared/calendarDiagnostics.js'
import express from 'express'
import {
  isFeedLoopbackHost,
  validateRuntimeConfiguration,
} from './config/runtimeModeValidation.js'
import { createAnalyzeRouter } from './routes/analyzeRoutes.js'
import { createReferenceFeedRouters } from './routes/referenceFeedRoutes.js'
import { createSliteFeedRouters } from './routes/sliteFeedRoutes.js'
import { createAcademicRuntimeRouter } from './routes/academicRuntimeRoutes.js'
import {
  ACADEMIC_DIRECT_FEED_UNAVAILABLE_BODY,
  createAcademicDirectFeedRouter,
  sendAcademicDirectFeedPublicBody,
} from './routes/academicDirectFeedRoutes.js'
import { createAcademicDirectFeedProvisionRouter, sendAcademicProvisionError } from './routes/academicDirectFeedProvisionRoutes.js'
import { createPythonReferenceFeedGateway } from './services/referenceFeedGateway.js'
import { createPythonSliteFeedGateway } from './services/sliteFeedGateway.js'
import { createPythonAcademicRuntimeGateway } from './services/academicRuntimeGateway.js'
import {
  createPublishedNoticeFeedRouter,
  createPublishedNoticeSubscriptionApiRouter,
} from './routes/publishedNoticeSubscriptionRoutes.js'
import { createPythonPublishedNoticeSubscriptionGateway } from './services/publishedNoticeSubscriptionGateway.js'

export { isFeedLoopbackHost }
export const isReferenceFeedLoopbackHost = isFeedLoopbackHost

export function createApp({
  calendarDiagnostics,
  analyzeNotice,
  referenceFeedEnabled =
    process.env.NOTICEPILOT_ENABLE_REFERENCE_FEED === 'true',
  referenceFeedHost = process.env.HOST || '127.0.0.1',
  referenceFeedGateway,
  referenceFeedGatewayFactory = createPythonReferenceFeedGateway,
  sliteFeedEnabled = process.env.NOTICEPILOT_ENABLE_SLITE_FEED === 'true',
  sliteFeedHost = process.env.HOST || '127.0.0.1',
  sliteFeedAdminKey = process.env.NOTICEPILOT_SLITE_ADMIN_KEY,
  sliteFeedDatabasePath = process.env.NOTICEPILOT_SLITE_DB_PATH,
  sliteFeedFoundationRoot = process.env.NOTICEPILOT_SLITE_FOUNDATION_ROOT,
  sliteFeedGateway,
  sliteFeedGatewayFactory = createPythonSliteFeedGateway,
  academicRuntimeEnabled =
    process.env.NOTICEPILOT_ENABLE_ACADEMIC_RUNTIME === 'true',
  academicDirectFeedEnabled =
    process.env.NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED === 'true',
  academicDirectFeedProvisioningEnabled =
    process.env.NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED_PROVISIONING === 'true',
  academicPublicBetaEnabled =
    process.env.NOTICEPILOT_PUBLIC_ACADEMIC_BETA === 'true',
  academicProvisioningLimiter,
  academicDirectFeedHost = process.env.HOST || '127.0.0.1',
  academicRuntimeHost = process.env.HOST || '127.0.0.1',
  academicRuntimeAdminKey = process.env.NOTICEPILOT_ACADEMIC_ADMIN_KEY,
  academicRuntimeDatabaseUrl = process.env.NOTICEPILOT_ACADEMIC_DATABASE_URL,
  academicRuntimeGateway,
  academicRuntimeGatewayFactory = createPythonAcademicRuntimeGateway,
  publishedNoticeSubscriptionEnabled =
    process.env.NOTICEPILOT_ENABLE_PUBLISHED_NOTICE_SUBSCRIPTION === 'true',
  publishedNoticeSubscriptionHost = process.env.HOST || '127.0.0.1',
  publishedNoticeSubscriptionAdminKey =
    process.env.NOTICEPILOT_PUBLISHED_NOTICE_ADMIN_KEY,
  publishedNoticeSubscriptionDatabaseUrl =
    process.env.NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL,
  publishedNoticeSubscriptionGateway,
  publishedNoticeSubscriptionGatewayFactory =
    createPythonPublishedNoticeSubscriptionGateway,
} = {}) {
  const { academicGatewayRequired } = validateRuntimeConfiguration({
    referenceFeed: {
      enabled: referenceFeedEnabled,
      host: referenceFeedHost,
    },
    sliteFeed: {
      enabled: sliteFeedEnabled,
      host: sliteFeedHost,
      adminKey: sliteFeedAdminKey,
      databasePath: sliteFeedDatabasePath,
      foundationRoot: sliteFeedFoundationRoot,
    },
    academic: {
      runtimeEnabled: academicRuntimeEnabled,
      directFeedEnabled: academicDirectFeedEnabled,
      directFeedProvisioningEnabled: academicDirectFeedProvisioningEnabled,
      runtimeHost: academicRuntimeHost,
      directFeedHost: academicDirectFeedHost,
      runtimeAdminKey: academicRuntimeAdminKey,
      databaseUrl: academicRuntimeDatabaseUrl,
    },
    publishedNotice: {
      enabled: publishedNoticeSubscriptionEnabled,
      host: publishedNoticeSubscriptionHost,
      adminKey: publishedNoticeSubscriptionAdminKey,
      databaseUrl: publishedNoticeSubscriptionDatabaseUrl,
    },
  })

  const app = express()
  const referenceGateway = referenceFeedEnabled
    ? referenceFeedGateway || referenceFeedGatewayFactory()
    : null
  const sliteGateway = sliteFeedEnabled
    ? sliteFeedGateway ||
      sliteFeedGatewayFactory({
        databasePath: sliteFeedDatabasePath,
        foundationRoot: sliteFeedFoundationRoot,
      })
    : null
  const academicGateway = academicGatewayRequired
    ? academicRuntimeGateway ||
      academicRuntimeGatewayFactory({
        databaseUrl: academicRuntimeDatabaseUrl,
      })
    : null
  const publishedNoticeGateway = publishedNoticeSubscriptionEnabled
    ? publishedNoticeSubscriptionGateway ||
      publishedNoticeSubscriptionGatewayFactory({
        databaseUrl: publishedNoticeSubscriptionDatabaseUrl,
      })
    : null
  const { apiRouter: referenceFeedApiRouter, publicRouter: referenceFeedRouter } =
    createReferenceFeedRouters({
      enabled: referenceFeedEnabled,
      gateway: referenceGateway,
    })
  const { apiRouter: sliteFeedApiRouter, publicRouter: sliteFeedRouter } =
    createSliteFeedRouters({
      enabled: sliteFeedEnabled,
      adminKey: sliteFeedAdminKey,
      gateway: sliteGateway,
    })
  const academicRuntimeRouter = createAcademicRuntimeRouter({
    enabled: academicRuntimeEnabled,
    adminKey: academicRuntimeAdminKey,
    gateway: academicGateway,
  })
  const academicDirectFeedRouter = createAcademicDirectFeedRouter({
    diagnose: calendarDiagnostics,
    enabled: academicDirectFeedEnabled,
    gateway: academicGateway,
  })
  const academicDirectFeedProvisionRouter = createAcademicDirectFeedProvisionRouter({
    enabled: academicDirectFeedProvisioningEnabled,
    gateway: academicGateway,
    publicBetaEnabled: academicPublicBetaEnabled,
    provisioningLimiter: academicProvisioningLimiter,
  })
  const publishedNoticeSubscriptionApiRouter =
    createPublishedNoticeSubscriptionApiRouter({
      enabled: publishedNoticeSubscriptionEnabled,
      adminKey: publishedNoticeSubscriptionAdminKey,
      gateway: publishedNoticeGateway,
    })
  const publishedNoticeFeedRouter = createPublishedNoticeFeedRouter({
    diagnose: calendarDiagnostics,
    enabled: publishedNoticeSubscriptionEnabled,
    gateway: publishedNoticeGateway,
  })

  // Administrator-only runtimes authenticate before parsing their bodies.
  app.use('/api/subscription-feeds', sliteFeedApiRouter)
  app.use('/api/internal/academic-events', academicRuntimeRouter)
  app.use('/api/subscription-feeds', academicDirectFeedProvisionRouter)
  app.use('/api/subscription-feeds', publishedNoticeSubscriptionApiRouter)
  app.use('/calendar/postgres', academicDirectFeedRouter)
  app.use('/calendar/published', publishedNoticeFeedRouter)
  app.use(express.json({ limit: '1mb' }))

  app.get('/api/health', (_request, response) => {
    response.json({
      status: 'ok',
      service: 'noticepilot-analyze-api',
    })
  })

  app.use('/api/analyze', createAnalyzeRouter({ analyzeNotice }))
  app.use('/api/subscription-feeds', referenceFeedApiRouter)
  app.use('/subscription-feeds', referenceFeedRouter)
  app.use('/calendar', sliteFeedRouter)

  let closed = false
  app.locals.closeApplication = async () => {
    if (closed) {
      return
    }
    closed = true
    await Promise.all([
      referenceGateway?.close?.(),
      sliteGateway?.close?.(),
      academicGateway?.close?.(),
      publishedNoticeGateway?.close?.(),
    ])
  }

  app.use((error, request, response, _next) => {
    const isReferenceProvisioningRequest =
      request.method === 'POST' &&
      request.path === '/api/subscription-feeds/reference'
    const isSliteMutationRequest =
      request.method === 'POST' &&
      (request.path === '/api/subscription-feeds/slite' ||
        request.path === '/api/subscription-feeds/slite/rotate')
    const isAcademicActivationRequest =
      request.method === 'POST' &&
      request.path === '/api/internal/academic-events/activate'
    const isAcademicDirectFeedProvisionRequest =
      request.method === 'POST' &&
      request.path === '/api/subscription-feeds/academic'
    const isSliteCapabilityRequest =
      request.originalUrl === '/calendar' ||
      request.originalUrl.startsWith('/calendar/')
    const isAcademicDirectFeedRequest =
      request.originalUrl === '/calendar/postgres' ||
      request.originalUrl.startsWith('/calendar/postgres/')

    if (isAcademicDirectFeedRequest) {
      sendAcademicDirectFeedPublicBody(request, response, {
        statusCode: 503,
        body: ACADEMIC_DIRECT_FEED_UNAVAILABLE_BODY,
        retryAfter: 300,
      })
      return
    }

    if (isSliteCapabilityRequest) {
      response
        .set({
          'Cache-Control': 'no-store',
          'Content-Security-Policy': "default-src 'none'",
          'Referrer-Policy': 'no-referrer',
          'X-Content-Type-Options': 'nosniff',
        })
        .type('text/plain')
        .status(404)
        .send('not found')
      return
    }

    if (
      (isReferenceProvisioningRequest || isSliteMutationRequest || isAcademicActivationRequest) &&
      error.status === 400 &&
      error.type === 'entity.parse.failed'
    ) {
      response.set('Cache-Control', 'no-store').status(400).json({
        error: {
          type: 'invalid_request',
          message: isAcademicActivationRequest
            ? 'Request body contains invalid JSON.'
            : 'Request body must be exactly {}.',
        },
      })
      return
    }

    if (isAcademicDirectFeedProvisionRequest && error.status === 400 && error.type === 'entity.parse.failed') {
      sendAcademicProvisionError(response, 400, 'invalid_request', 'Request body has an invalid academic direct-feed provisioning shape.')
      return
    }

    if (error.status === 400 && error.type === 'entity.parse.failed') {
      response.status(400).json({
        error: {
          type: 'invalid_json',
          message: 'Request body contains invalid JSON.',
        },
      })
      return
    }

    if (error.status === 413 && error.type === 'entity.too.large') {
      if (isAcademicDirectFeedProvisionRequest) {
        sendAcademicProvisionError(response, 413, 'request_too_large', 'Request body exceeds the allowed size limit.')
        return
      }
      if (isSliteMutationRequest || isAcademicActivationRequest) {
        response.set('Cache-Control', 'no-store').status(413).json({
          error: {
            type: 'request_too_large',
            message: 'Request body exceeds the allowed size limit.',
          },
        })
        return
      }
      response.status(413).json({
        error: {
          type: 'request_too_large',
          message: 'Request body exceeds the allowed size limit.',
        },
      })
      return
    }

    const statusCode = error.statusCode || 500

    response.status(statusCode).json({
      error: {
        type: error.type || 'server_error',
        message:
          error.publicMessage ||
          'The analysis server could not complete the request.',
      },
    })
  })

  return app
}

const isMainModule = process.argv[1]
  ? import.meta.url === new URL(process.argv[1], 'file:').href
  : false

if (isMainModule) {
  const port = Number(process.env.PORT || process.env.NOTICEPILOT_API_PORT || 3001)
  const host = process.env.HOST || '127.0.0.1'
  const app = createApp({
    calendarDiagnostics: createCalendarDiagnosticWriter({ directory: process.env.NOTICEPILOT_CALENDAR_DIAGNOSTICS_DIR, channel: 'server' }),
    referenceFeedHost: host,
    sliteFeedHost: host,
    academicRuntimeHost: host,
  })

  const server = app.listen(port, host, () => {
    console.log(`NoticePilot analyze API listening on http://${host}:${port}`)
  })

  server.once('close', () => {
    void app.locals.closeApplication()
  })

  server.on('error', (error) => {
    console.error(error)
    void app.locals.closeApplication()
    process.exitCode = 1
  })

  let shuttingDown = false
  const shutdown = () => {
    if (shuttingDown) {
      return
    }
    shuttingDown = true
    server.close()
  }
  process.once('SIGINT', shutdown)
  process.once('SIGTERM', shutdown)
}
