import { resolveAcademicSubscriptionUrl } from './academicSubscriptionApi.js'

export class AcademicCalendarOriginError extends Error {
  constructor(type) {
    super('Academic calendar delivery origin is invalid.')
    this.name = 'AcademicCalendarOriginError'
    this.type = type
  }
}

export function isAcademicCalendarOriginConfigurationError(errorType) {
  return errorType === 'invalid_calendar_origin'
}

function isLoopbackHostname(hostname) {
  const normalized = hostname
    .toLowerCase()
    .replace(/^\[|\]$/g, '')

  if (normalized === 'localhost' || normalized === '::1') {
    return true
  }

  const ipv4Octets = normalized.match(/^127\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/)
  return Boolean(
    ipv4Octets &&
      ipv4Octets.slice(1).every((octet) => Number(octet) <= 255),
  )
}

function canonicalOrigin(value) {
  if (typeof value !== 'string' || value.trim() === '') {
    throw new AcademicCalendarOriginError('invalid_calendar_origin')
  }

  try {
    const url = new URL(value)
    if (
      !['http:', 'https:'].includes(url.protocol) ||
      (url.protocol === 'http:' && !isLoopbackHostname(url.hostname)) ||
      url.username ||
      url.password ||
      url.pathname !== '/' ||
      url.search ||
      url.hash ||
      url.origin === 'null'
    ) {
      throw new TypeError('invalid academic calendar origin')
    }
    return url.origin
  } catch {
    throw new AcademicCalendarOriginError('invalid_calendar_origin')
  }
}

export function resolveAcademicCalendarOrigin({ configuredOrigin, browserOrigin }) {
  return canonicalOrigin(
    typeof configuredOrigin === 'string' && configuredOrigin.trim() !== ''
      ? configuredOrigin
      : browserOrigin,
  )
}

export function resolveAcademicCalendarDeliveryUrl({
  subscriptionPath,
  configuredOrigin,
  browserOrigin,
}) {
  const origin = resolveAcademicCalendarOrigin({ configuredOrigin, browserOrigin })
  return resolveAcademicSubscriptionUrl(subscriptionPath, origin)
}

export async function provisionAcademicCalendarSubscription({
  configuredOrigin,
  browserOrigin,
  createSubscriptionBundles,
  createProfile,
  onProvisioningStarted,
  provision,
}) {
  const calendarOrigin = resolveAcademicCalendarOrigin({
    configuredOrigin,
    browserOrigin,
  })
  const subscriptionBundles = createSubscriptionBundles()
  const subscriptionProfile = createProfile()
  onProvisioningStarted()
  const result = await provision({ subscriptionProfile, subscriptionBundles })
  return {
    result,
    subscriptionUrl: resolveAcademicSubscriptionUrl(
      result.subscriptionPath,
      calendarOrigin,
    ),
  }
}
