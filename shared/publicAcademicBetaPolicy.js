export const PUBLIC_ACADEMIC_BETA_SUPPORTED_CAMPUSES = Object.freeze([
  'chuncheon',
  'samcheok',
  'dogye',
])

export const PUBLIC_ACADEMIC_BETA_DISABLED_CAMPUSES = Object.freeze([
  'gangneung_wonju',
])

export function normalizePublicAcademicBetaCampuses(values) {
  if (!Array.isArray(values)) {
    return []
  }
  const selectedCampuses = new Set(values)
  return PUBLIC_ACADEMIC_BETA_SUPPORTED_CAMPUSES.filter((campus) =>
    selectedCampuses.has(campus),
  )
}

export function isValidPublicAcademicBetaCampusSelection(values) {
  return (
    Array.isArray(values) &&
    values.length > 0 &&
    new Set(values).size === values.length &&
    Array.from(values).every((campus) =>
      PUBLIC_ACADEMIC_BETA_SUPPORTED_CAMPUSES.includes(campus),
    )
  )
}

export function requirePublicAcademicBetaCampusSelection(values) {
  if (!isValidPublicAcademicBetaCampusSelection(values)) {
    const error = new Error('Unsupported public academic beta campus selection.')
    error.type = 'unsupported_campus_selection'
    throw error
  }
  return normalizePublicAcademicBetaCampuses(values)
}
