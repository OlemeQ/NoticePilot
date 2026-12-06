export const ENVIRONMENT_DEPENDENT_SCHEMA_VERSION =
  'noticepilot.environmentDependentVerification.v0.1'

export const ENVIRONMENT_DEPENDENT_STATUSES = [
  'passed',
  'failed',
  'not_run_environment_unavailable',
  'blocked_tooling_incompatible',
  'accepted_provider_observability_limit',
]

export const ENVIRONMENT_DEPENDENT_EXIT_CODES = {
  passed: 0,
  failed: 1,
  not_run_environment_unavailable: 2,
  blocked_tooling_incompatible: 3,
}

export function createEnvironmentDependentSchema() {
  return {
    schemaVersion: ENVIRONMENT_DEPENDENT_SCHEMA_VERSION,
    statuses: ENVIRONMENT_DEPENDENT_STATUSES,
    skippedSilently: false,
  }
}

export function createEnvironmentDependentResult(suite, status, reason) {
  return {
    schemaVersion: ENVIRONMENT_DEPENDENT_SCHEMA_VERSION,
    suite,
    status,
    skippedSilently: false,
    reason,
  }
}
