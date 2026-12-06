export const ACADEMIC_SUBSCRIPTION_BUNDLES = [
  'spring_summer',
  'fall_winter',
]

const campusOrder = ['chuncheon', 'samcheok', 'dogye', 'gangneung_wonju']
const supportedCampusSet = new Set(campusOrder)
const bundleSet = new Set(ACADEMIC_SUBSCRIPTION_BUNDLES)

export class AcademicSubscriptionProfileError extends Error {
  constructor(type) {
    super('Academic subscription profile could not be created.')
    this.name = 'AcademicSubscriptionProfileError'
    this.type = type
  }
}

function requireShortName(value) {
  return typeof value === 'string' && value.trim().length > 0 && value.length <= 120
}

function normalizeCampuses(values) {
  if (!Array.isArray(values) || values.length === 0 || values.some((value) => !campusOrder.includes(value)) || new Set(values).size !== values.length) {
    throw new AcademicSubscriptionProfileError('invalid_campus_selection')
  }
  const normalized = campusOrder.filter((campus) => values.includes(campus))
  if (normalized.length === 0 || normalized.some((campus) => !supportedCampusSet.has(campus))) throw new AcademicSubscriptionProfileError('invalid_campus_selection')
  return normalized
}

export function normalizeAcademicSubscriptionBundles(values) {
  if (!Array.isArray(values) || values.length === 0 || values.some((value) => !bundleSet.has(value)) || new Set(values).size !== values.length) {
    throw new AcademicSubscriptionProfileError('invalid_subscription_bundles')
  }
  return ACADEMIC_SUBSCRIPTION_BUNDLES.filter((bundle) => values.includes(bundle))
}

export function createAcademicSubscriptionProfile({
  selectedCampuses,
  calendarName,
  displayName,
  now = () => new Date(),
  getRandomValues = (buffer) => globalThis.crypto?.getRandomValues(buffer),
}) {
  const campuses = normalizeCampuses(selectedCampuses)
  if (!requireShortName(calendarName) || !requireShortName(displayName)) throw new AcademicSubscriptionProfileError('invalid_profile_name')
  const timestamp = now()
  if (!(timestamp instanceof Date) || Number.isNaN(timestamp.getTime())) throw new AcademicSubscriptionProfileError('invalid_timestamp')
  const bytes = new Uint8Array(16)
  try {
    const result = typeof getRandomValues === 'function' ? getRandomValues(bytes) : null
    if (result !== bytes || bytes.length !== 16) throw new TypeError('invalid random result')
  } catch {
    throw new AcademicSubscriptionProfileError('secure_random_unavailable')
  }
  const createdAt = timestamp.toISOString()
  return {
    schemaVersion: 'noticepilot.subscriptionProfile.v0.1',
    profileId: `subprof_${Array.from(bytes, (value) => value.toString(16).padStart(2, '0')).join('')}`,
    profileRevision: 1,
    institutionId: 'kangwon',
    displayName,
    calendarName,
    timezone: 'Asia/Seoul',
    status: 'active',
    campusSelection: { selectedCampuses: campuses, includeAllCampusEvents: false, includeUnknownCampusEvents: false, matchingMode: 'intersects' },
    sourceSelection: { selectedBoardIds: ['504', '715', '717', '719', '720', '721'], selectedNoticeTypes: ['career', 'competition', 'event', 'general_notice', 'scholarship', 'school_notice'], canonicalBoardsOnly: true, matchingMode: 'all_dimensions' },
    eventSelection: { includedFeedScopes: ['student_default'], includedEventTypes: ['academic_period', 'application_period', 'deadline', 'event', 'exam_or_interview', 'payment_period', 'result_announcement', 'submission_period'], includedTargetActors: ['student'], includeReviewRequiredEvents: false, matchingMode: 'all_dimensions' },
    audienceFilter: { enabled: false, degreeLevels: [], studentYears: [], enrollmentStatuses: [], admissionTypes: [], matchMode: 'all_dimensions', unscopedEventPolicy: 'include' },
    createdAt,
    updatedAt: createdAt,
  }
}
