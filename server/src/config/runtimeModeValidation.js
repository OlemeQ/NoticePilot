import { statSync } from 'node:fs'
import { isIP } from 'node:net'
import { isAbsolute } from 'node:path'

function fail(code, message) {
  const error = new Error(message)
  error.code = code
  throw error
}

export function isFeedLoopbackHost(host) {
  if (typeof host !== 'string') {
    return false
  }

  const normalized = host.trim().toLowerCase()
  const address =
    normalized.startsWith('[') && normalized.endsWith(']')
      ? normalized.slice(1, -1)
      : normalized

  if (isIP(address) === 4) {
    return address.startsWith('127.')
  }
  if (isIP(address) === 6) {
    return address === '::1' || address === '0:0:0:0:0:0:0:1'
  }
  return false
}

export function validateRuntimeConfiguration({
  referenceFeed,
  sliteFeed,
  academic,
  publishedNotice,
}) {
  if (referenceFeed.enabled && sliteFeed.enabled) {
    fail(
      'FEED_MODES_MUTUALLY_EXCLUSIVE',
      'Reference feed mode and S-Lite feed mode are mutually exclusive.',
    )
  }
  if (referenceFeed.enabled && !isFeedLoopbackHost(referenceFeed.host)) {
    fail(
      'REFERENCE_FEED_LOOPBACK_REQUIRED',
      'Reference feed mode requires a loopback-only server host.',
    )
  }
  if (sliteFeed.enabled) {
    if (!isFeedLoopbackHost(sliteFeed.host)) {
      fail(
        'SLITE_FEED_LOOPBACK_REQUIRED',
        'S-Lite feed mode requires a loopback-only server host.',
      )
    }
    if (
      typeof sliteFeed.adminKey !== 'string' ||
      !/^[A-Za-z0-9_-]{32,256}$/.test(sliteFeed.adminKey)
    ) {
      fail(
        'SLITE_ADMIN_KEY_REQUIRED',
        'S-Lite feed mode requires a 32-256 character base64url administrator key.',
      )
    }
    if (
      typeof sliteFeed.databasePath !== 'string' ||
      !isAbsolute(sliteFeed.databasePath)
    ) {
      fail(
        'SLITE_DATABASE_PATH_REQUIRED',
        'S-Lite feed mode requires an absolute SQLite database path.',
      )
    }
    if (sliteFeed.foundationRoot !== undefined) {
      let validFoundationRoot = false
      if (
        typeof sliteFeed.foundationRoot === 'string' &&
        isAbsolute(sliteFeed.foundationRoot)
      ) {
        try {
          validFoundationRoot = statSync(sliteFeed.foundationRoot).isDirectory()
        } catch {
          validFoundationRoot = false
        }
      }
      if (!validFoundationRoot) {
        fail(
          'SLITE_FOUNDATION_ROOT_REQUIRED',
          'S-Lite Foundation root must be an absolute existing directory.',
        )
      }
    }
  }
  if (academic.runtimeEnabled) {
    if (!isFeedLoopbackHost(academic.runtimeHost)) {
      fail(
        'ACADEMIC_RUNTIME_LOOPBACK_REQUIRED',
        'Academic runtime requires a loopback-only server host.',
      )
    }
    if (
      typeof academic.runtimeAdminKey !== 'string' ||
      !/^[A-Za-z0-9_-]{32,256}$/.test(academic.runtimeAdminKey)
    ) {
      fail(
        'ACADEMIC_RUNTIME_ADMIN_KEY_REQUIRED',
        'Academic runtime requires a 32-256 character base64url administrator key.',
      )
    }
  }
  if (
    academic.directFeedEnabled &&
    !isFeedLoopbackHost(academic.directFeedHost)
  ) {
    fail(
      'ACADEMIC_DIRECT_FEED_LOOPBACK_REQUIRED',
      'Academic direct feed requires a loopback-only server host.',
    )
  }
  if (
    academic.directFeedProvisioningEnabled &&
    !isFeedLoopbackHost(academic.directFeedHost)
  ) {
    fail(
      'ACADEMIC_DIRECT_FEED_PROVISIONING_LOOPBACK_REQUIRED',
      'Academic direct-feed provisioning requires a loopback-only server host.',
    )
  }
  if (
    academic.directFeedProvisioningEnabled &&
    !academic.directFeedEnabled
  ) {
    fail(
      'ACADEMIC_DIRECT_FEED_PROVISIONING_REQUIRES_RENDERING',
      'Academic direct-feed provisioning requires academic direct-feed rendering.',
    )
  }

  const academicGatewayRequired =
    academic.runtimeEnabled ||
    academic.directFeedEnabled ||
    academic.directFeedProvisioningEnabled

  if (
    academicGatewayRequired &&
    (typeof academic.databaseUrl !== 'string' ||
      academic.databaseUrl.length === 0)
  ) {
    fail(
      'ACADEMIC_RUNTIME_DATABASE_URL_REQUIRED',
      'Academic runtime requires a PostgreSQL database URL.',
    )
  }
  if (
    publishedNotice.enabled &&
    !isFeedLoopbackHost(publishedNotice.host)
  ) {
    fail(
      'PUBLISHED_NOTICE_SUBSCRIPTION_LOOPBACK_REQUIRED',
      'Published-notice subscription runtime requires a loopback-only server host.',
    )
  }
  if (
    publishedNotice.enabled &&
    (typeof publishedNotice.adminKey !== 'string' ||
      !/^[A-Za-z0-9_-]{32,256}$/.test(publishedNotice.adminKey))
  ) {
    fail(
      'PUBLISHED_NOTICE_SUBSCRIPTION_ADMIN_KEY_REQUIRED',
      'Published-notice subscription runtime requires a 32-256 character base64url administrator key.',
    )
  }
  if (
    publishedNotice.enabled &&
    (typeof publishedNotice.databaseUrl !== 'string' ||
      publishedNotice.databaseUrl.length === 0)
  ) {
    fail(
      'PUBLISHED_NOTICE_SUBSCRIPTION_DATABASE_URL_REQUIRED',
      'Published-notice subscription runtime requires a PostgreSQL database URL.',
    )
  }

  return { academicGatewayRequired }
}
