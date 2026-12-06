import { normalizeAcademicSubscriptionBundles } from './academicSubscriptionProfile.js'

export const academicSubscriptionInitialState = {
  status: 'idle',
  selectedBundles: ['spring_summer', 'fall_winter'],
  submittedSelection: null,
  result: null,
  subscriptionUrl: null,
  errorType: null,
  errorProjection: null,
}

const unsupportedDeliveryOriginErrors = new Set([
  'invalid_calendar_origin',
  'invalid_subscription_path',
])
const profileValidationErrors = new Set([
  'invalid_campus_selection',
  'invalid_subscription_bundles',
  'invalid_profile_name',
  'invalid_timestamp',
  'secure_random_unavailable',
  'invalid_request',
  'unsupported_campus_selection',
])
const profileProvisioningErrors = new Set([
  'request_too_large',
  'academic_provisioning_rate_limited',
  'academic_direct_feed_conflict',
])
const feedGenerationErrors = new Set(['invalid_response', 'server_error'])
const backendUnavailableErrors = new Set([
  'academic_direct_feed_unavailable',
  'network_error',
  'network_timeout',
])

export function projectAcademicSubscriptionError(errorType, status) {
  if (unsupportedDeliveryOriginErrors.has(errorType)) {
    return 'unsupported_delivery_origin'
  }
  if (profileValidationErrors.has(errorType) || status === 'fix_required') {
    return 'profile_validation_failed'
  }
  if (profileProvisioningErrors.has(errorType) || ['blocked', 'conflict'].includes(status)) {
    return 'profile_provisioning_failed'
  }
  if (feedGenerationErrors.has(errorType)) {
    return 'feed_generation_failed'
  }
  if (backendUnavailableErrors.has(errorType) || status === 'indeterminate') {
    return 'backend_unavailable'
  }
  return null
}

export async function runSynchronousProvisioning(inFlightRef, operation) {
  if (inFlightRef.current) return false
  inFlightRef.current = true
  try { await operation(); return true } finally { inFlightRef.current = false }
}

export function classifyAcademicProvisionFailure(error, requestStarted) {
  const errorType = error?.type || 'invalid_request'
  if (!requestStarted) return { type: 'LOCAL_VALIDATION_FAILED', errorType, errorProjection: projectAcademicSubscriptionError(errorType, 'fix_required') }
  if (error?.outcome === 'blocked') return { type: 'REQUEST_BLOCKED', errorType, errorProjection: projectAcademicSubscriptionError(errorType, 'blocked') }
  if (error?.outcome === 'conflict') return { type: 'REQUEST_CONFLICT', errorType, errorProjection: projectAcademicSubscriptionError(errorType, 'conflict') }
  if (error?.outcome === 'indeterminate') return { type: 'REQUEST_INDETERMINATE', errorType, errorProjection: projectAcademicSubscriptionError(errorType, 'indeterminate') }
  return { type: 'REQUEST_REJECTED', errorType, errorProjection: projectAcademicSubscriptionError(errorType, 'fix_required') }
}

function editable(state) { return state.status === 'idle' || state.status === 'fix_required' }
function finish(state, status, errorType) { return state.status === 'provisioning' ? { ...state, status, errorType, errorProjection: projectAcademicSubscriptionError(errorType, status) } : state }

export function reduceAcademicSubscriptionState(state, event) {
  if (!state || !event?.type) return state
  if (event.type === 'BUNDLES_CHANGED' && editable(state)) {
    try { return { ...state, selectedBundles: normalizeAcademicSubscriptionBundles(event.bundles) } } catch { return state }
  }
  if (event.type === 'LOCAL_VALIDATION_FAILED' && editable(state)) return { ...state, status: 'fix_required', errorType: event.errorType, errorProjection: projectAcademicSubscriptionError(event.errorType, 'fix_required'), submittedSelection: null, result: null, subscriptionUrl: null }
  if (event.type === 'SUBMIT_STARTED' && editable(state)) return { ...state, status: 'provisioning', submittedSelection: event.submittedSelection, result: null, subscriptionUrl: null, errorType: null, errorProjection: null }
  if (event.type === 'SUBMIT_SUCCEEDED' && state.status === 'provisioning') return { ...state, status: 'ready', result: event.result, subscriptionUrl: event.subscriptionUrl, errorType: null, errorProjection: null }
  if (event.type === 'REQUEST_REJECTED') return finish(state, 'fix_required', event.errorType)
  if (event.type === 'REQUEST_BLOCKED') return finish(state, 'blocked', event.errorType)
  if (event.type === 'REQUEST_CONFLICT') return finish(state, 'conflict', event.errorType)
  if (event.type === 'REQUEST_INDETERMINATE') return finish(state, 'indeterminate', event.errorType)
  if (event.type === 'RESET_NEW_PROFILE' && ['conflict', 'indeterminate'].includes(state.status)) return { ...academicSubscriptionInitialState, selectedBundles: state.selectedBundles }
  return state
}
