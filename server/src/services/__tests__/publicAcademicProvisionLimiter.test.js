import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createGlobalFixedWindowLimiter } from '../publicAcademicProvisionLimiter.js'

test('allows requests 1 through 30 and denies request 31 in one shared bucket', () => {
  const limiter = createGlobalFixedWindowLimiter({ now: () => 1_000 })

  for (let requestNumber = 1; requestNumber <= 30; requestNumber += 1) {
    assert.deepEqual(limiter.consume(), {
      allowed: true,
      remaining: 30 - requestNumber,
      retryAfterSeconds: 0,
    })
  }

  assert.deepEqual(limiter.consume(), {
    allowed: false,
    remaining: 0,
    retryAfterSeconds: 3_600,
  })
})

test('resets the counter at the exact boundary and at a later observed window', () => {
  let current = 500
  const limiter = createGlobalFixedWindowLimiter({
    limit: 1,
    windowMs: 1_000,
    now: () => current,
  })

  assert.deepEqual(limiter.consume(), {
    allowed: true,
    remaining: 0,
    retryAfterSeconds: 0,
  })
  current = 1_500
  assert.deepEqual(limiter.consume(), {
    allowed: true,
    remaining: 0,
    retryAfterSeconds: 0,
  })
  current = 4_000
  assert.deepEqual(limiter.consume(), {
    allowed: true,
    remaining: 0,
    retryAfterSeconds: 0,
  })
})

test('uses ceiling retry math and denied requests do not extend the window', () => {
  let current = 0
  const limiter = createGlobalFixedWindowLimiter({
    limit: 1,
    windowMs: 1_001,
    now: () => current,
  })

  assert.equal(limiter.consume().allowed, true)
  assert.equal(limiter.consume().retryAfterSeconds, 2)
  current = 1
  assert.equal(limiter.consume().retryAfterSeconds, 1)
  current = 1_000
  assert.equal(limiter.consume().retryAfterSeconds, 1)
  current = 1_001
  assert.deepEqual(limiter.consume(), {
    allowed: true,
    remaining: 0,
    retryAfterSeconds: 0,
  })
})

test('does not reset a finite window when large timestamp addition loses precision', () => {
  const limiter = createGlobalFixedWindowLimiter({
    limit: 1,
    windowMs: 1_000,
    now: () => Number.MAX_VALUE,
  })

  assert.equal(limiter.consume().allowed, true)
  assert.deepEqual(limiter.consume(), {
    allowed: false,
    remaining: 0,
    retryAfterSeconds: 1,
  })
})

test('returns a positive finite integer retry when window-end addition would overflow', () => {
  const limiter = createGlobalFixedWindowLimiter({
    limit: 1,
    windowMs: Number.MAX_VALUE,
    now: () => Number.MAX_VALUE / 2,
  })

  assert.equal(limiter.consume().allowed, true)
  const denied = limiter.consume()
  assert.equal(denied.allowed, false)
  assert.equal(denied.remaining, 0)
  assert.ok(Number.isFinite(denied.retryAfterSeconds))
  assert.ok(Number.isInteger(denied.retryAfterSeconds))
  assert.ok(denied.retryAfterSeconds > 0)
})

test('rejects invalid numeric constructor options', () => {
  const invalidValues = [0, -1, 1.5, Number.NaN, Number.POSITIVE_INFINITY, '30']

  for (const limit of invalidValues) {
    assert.throws(
      () => createGlobalFixedWindowLimiter({ limit, now: () => 0 }),
      TypeError,
    )
  }
  for (const windowMs of invalidValues) {
    assert.throws(
      () => createGlobalFixedWindowLimiter({ windowMs, now: () => 0 }),
      TypeError,
    )
  }
})

test('rejects invalid clock configuration with TypeError', () => {
  assert.throws(
    () => createGlobalFixedWindowLimiter({ now: null }),
    TypeError,
  )
  assert.throws(
    () => createGlobalFixedWindowLimiter({ now: () => Number.NaN }),
    TypeError,
  )
  assert.throws(
    () => createGlobalFixedWindowLimiter({
      now() {
        throw new Error('clock unavailable')
      },
    }),
    TypeError,
  )
})

test('fails closed on clock regression without mutating state', () => {
  let current = 1_000
  const limiter = createGlobalFixedWindowLimiter({
    limit: 3,
    windowMs: 1_000,
    now: () => current,
  })

  current = 1_500
  assert.deepEqual(limiter.consume(), {
    allowed: true,
    remaining: 2,
    retryAfterSeconds: 0,
  })
  current = 1_400
  assert.deepEqual(limiter.consume(), {
    allowed: false,
    remaining: 0,
    retryAfterSeconds: 1,
  })
  current = 1_500
  assert.deepEqual(limiter.consume(), {
    allowed: true,
    remaining: 1,
    retryAfterSeconds: 0,
  })
})

test('fails closed on later thrown and non-finite clock samples without mutating state', () => {
  let sample = 0
  const limiter = createGlobalFixedWindowLimiter({
    limit: 3,
    windowMs: 2_000,
    now() {
      if (sample === 'throw') throw new Error('clock unavailable')
      return sample
    },
  })

  assert.equal(limiter.consume().remaining, 2)
  sample = 'throw'
  const thrownClockResult = limiter.consume()
  assert.equal(thrownClockResult.allowed, false)
  assert.equal(thrownClockResult.remaining, 0)
  assert.ok(Number.isInteger(thrownClockResult.retryAfterSeconds))
  assert.ok(thrownClockResult.retryAfterSeconds > 0)

  sample = Number.POSITIVE_INFINITY
  const nonFiniteClockResult = limiter.consume()
  assert.equal(nonFiniteClockResult.allowed, false)
  assert.equal(nonFiniteClockResult.remaining, 0)
  assert.ok(Number.isInteger(nonFiniteClockResult.retryAfterSeconds))
  assert.ok(nonFiniteClockResult.retryAfterSeconds > 0)

  sample = 0
  assert.deepEqual(limiter.consume(), {
    allowed: true,
    remaining: 1,
    retryAfterSeconds: 0,
  })
})
