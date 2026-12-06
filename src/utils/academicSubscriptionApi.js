const RESULT_KEYS = new Set(['schemaVersion', 'profileId', 'profileRevision', 'calendarName', 'status', 'tokenFingerprint', 'subscriptionPath', 'subscribedAt', 'persistsAcrossRestart'])
const OFFSET_DATETIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/
const PATH_PATTERN = /^\/calendar\/postgres\/[A-Za-z0-9_-]{32,256}\.ics$/

export class AcademicSubscriptionApiError extends Error {
  constructor(type, status = null, outcome = 'indeterminate') {
    super('Academic subscription request failed.')
    this.name = 'AcademicSubscriptionApiError'
    this.type = type
    this.status = status
    this.outcome = outcome
  }
}

function isRecord(value) { return value !== null && typeof value === 'object' && !Array.isArray(value) }

export function isAcademicProvisionResultDto(value) {
  return isRecord(value) && Object.keys(value).length === RESULT_KEYS.size && Object.keys(value).every((key) => RESULT_KEYS.has(key)) &&
    value.schemaVersion === 'noticepilot.academicDirectFeedProvisionResult.v0.1' && /^subprof_[0-9a-f]{32}$/.test(value.profileId) && Number.isInteger(value.profileRevision) && value.profileRevision >= 1 &&
    typeof value.calendarName === 'string' && value.calendarName.length > 0 && value.calendarName.length <= 120 && value.status === 'active' && /^[0-9a-f]{12}$/.test(value.tokenFingerprint) &&
    typeof value.subscriptionPath === 'string' && PATH_PATTERN.test(value.subscriptionPath) && typeof value.subscribedAt === 'string' && OFFSET_DATETIME.test(value.subscribedAt) && Number.isFinite(Date.parse(value.subscribedAt)) && value.persistsAcrossRestart === true
}

function errorTypeFromBody(value, fallback) {
  return typeof value?.error?.type === 'string' ? value.error.type : fallback
}

export async function provisionAcademicSubscription(
  { subscriptionProfile, subscriptionBundles },
  { fetchImpl = fetch, timeoutMs = 35_000, setTimeoutImpl = setTimeout, clearTimeoutImpl = clearTimeout } = {},
) {
  let body
  try {
    body = JSON.stringify({ schemaVersion: 'noticepilot.academicDirectFeedProvisionRequest.v0.1', subscriptionProfile, subscriptionBundles })
  } catch {
    throw new AcademicSubscriptionApiError('invalid_request', null, 'rejected')
  }
  const controller = new AbortController()
  const timeout = setTimeoutImpl(() => controller.abort(), timeoutMs)
  let response
  try {
    response = await fetchImpl('/api/subscription-feeds/academic', { method: 'POST', headers: { 'Content-Type': 'application/json' }, cache: 'no-store', body, signal: controller.signal })
  } catch (error) {
    clearTimeoutImpl(timeout)
    if (controller.signal.aborted || error?.name === 'AbortError') throw new AcademicSubscriptionApiError('network_timeout')
    throw new AcademicSubscriptionApiError('network_error')
  }
  let text
  try { text = await response.text() } catch (error) {
    clearTimeoutImpl(timeout)
    if (response.status === 429) throw new AcademicSubscriptionApiError('academic_provisioning_rate_limited', 429, 'blocked')
    if (controller.signal.aborted || error?.name === 'AbortError') throw new AcademicSubscriptionApiError('network_timeout')
    throw new AcademicSubscriptionApiError('invalid_response', response.status)
  }
  clearTimeoutImpl(timeout)
  let value = null
  try { value = JSON.parse(text) } catch {
    if (response.status === 400) throw new AcademicSubscriptionApiError('invalid_request', 400, 'rejected')
    if (response.status === 413) throw new AcademicSubscriptionApiError('request_too_large', 413, 'blocked')
    if (response.status === 429) throw new AcademicSubscriptionApiError('academic_provisioning_rate_limited', 429, 'blocked')
    if (response.status === 409) throw new AcademicSubscriptionApiError('academic_direct_feed_conflict', 409, 'conflict')
    if (response.status === 503) throw new AcademicSubscriptionApiError('academic_direct_feed_unavailable', 503, 'indeterminate')
    throw new AcademicSubscriptionApiError(response.status === 201 || (response.status >= 200 && response.status < 300) ? 'invalid_response' : 'server_error', response.status)
  }
  if (response.status === 201) {
    if (isAcademicProvisionResultDto(value)) return value
    throw new AcademicSubscriptionApiError('invalid_response', response.status)
  }
  if (response.status === 400) throw new AcademicSubscriptionApiError(errorTypeFromBody(value, 'invalid_request'), 400, 'rejected')
  if (response.status === 413) throw new AcademicSubscriptionApiError('request_too_large', 413, 'blocked')
  if (response.status === 429) throw new AcademicSubscriptionApiError(errorTypeFromBody(value, 'academic_provisioning_rate_limited'), 429, 'blocked')
  if (response.status === 409) throw new AcademicSubscriptionApiError('academic_direct_feed_conflict', 409, 'conflict')
  if (response.status === 503) throw new AcademicSubscriptionApiError('academic_direct_feed_unavailable', 503, 'indeterminate')
  throw new AcademicSubscriptionApiError(response.status >= 200 && response.status < 300 ? 'invalid_response' : 'server_error', response.status)
}

export function resolveAcademicSubscriptionUrl(subscriptionPath, origin = window.location.origin) {
  if (typeof subscriptionPath !== 'string' || !PATH_PATTERN.test(subscriptionPath)) throw new AcademicSubscriptionApiError('invalid_subscription_path')
  try {
    const base = new URL(origin)
    const resolved = new URL(subscriptionPath, base)
    if (!['http:', 'https:'].includes(base.protocol) || resolved.origin !== base.origin) throw new TypeError('invalid origin')
    return resolved.href
  } catch {
    throw new AcademicSubscriptionApiError('invalid_subscription_path')
  }
}
