import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  PUBLIC_ACADEMIC_BETA_DISABLED_CAMPUSES,
  PUBLIC_ACADEMIC_BETA_SUPPORTED_CAMPUSES,
  isValidPublicAcademicBetaCampusSelection,
  normalizePublicAcademicBetaCampuses,
  requirePublicAcademicBetaCampusSelection,
} from './publicAcademicBetaPolicy.js'

test('normalizes supported campuses into canonical order and removes every other value', () => {
  const values = [
    'dogye',
    'gangneung_wonju',
    'unknown',
    'chuncheon',
    'samcheok',
    'dogye',
  ]

  assert.deepEqual(
    normalizePublicAcademicBetaCampuses(values),
    ['chuncheon', 'samcheok', 'dogye'],
  )
  assert.deepEqual(values, [
    'dogye',
    'gangneung_wonju',
    'unknown',
    'chuncheon',
    'samcheok',
    'dogye',
  ])
  assert.deepEqual(normalizePublicAcademicBetaCampuses('chuncheon'), [])
  assert.deepEqual(
    PUBLIC_ACADEMIC_BETA_SUPPORTED_CAMPUSES,
    ['chuncheon', 'samcheok', 'dogye'],
  )
  assert.deepEqual(
    PUBLIC_ACADEMIC_BETA_DISABLED_CAMPUSES,
    ['gangneung_wonju'],
  )
  assert.equal(Object.isFrozen(PUBLIC_ACADEMIC_BETA_SUPPORTED_CAMPUSES), true)
  assert.equal(Object.isFrozen(PUBLIC_ACADEMIC_BETA_DISABLED_CAMPUSES), true)
})

test('validates only non-empty unique arrays containing supported campuses', () => {
  assert.equal(
    isValidPublicAcademicBetaCampusSelection(['dogye', 'chuncheon']),
    true,
  )

  for (const value of [
    [],
    ['chuncheon', 'chuncheon'],
    ['chuncheon', 'unknown'],
    ['gangneung_wonju'],
    'chuncheon',
    null,
  ]) {
    assert.equal(isValidPublicAcademicBetaCampusSelection(value), false)
  }
})

test('rejects sparse campus selections', () => {
  const sparseSelections = [
    Array(1),
    ['chuncheon', , 'dogye'],
  ]

  for (const value of sparseSelections) {
    assert.equal(isValidPublicAcademicBetaCampusSelection(value), false)
    assert.throws(
      () => requirePublicAcademicBetaCampusSelection(value),
      (error) => error.type === 'unsupported_campus_selection',
    )
  }
})

test('requires a valid selection and returns it in canonical order', () => {
  assert.deepEqual(
    requirePublicAcademicBetaCampusSelection(['dogye', 'chuncheon']),
    ['chuncheon', 'dogye'],
  )
  assert.throws(
    () => requirePublicAcademicBetaCampusSelection(['gangneung_wonju']),
    (error) => error.type === 'unsupported_campus_selection',
  )
})
