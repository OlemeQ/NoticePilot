export function createGlobalFixedWindowLimiter({
  limit = 30,
  windowMs = 60 * 60 * 1000,
  now = Date.now,
} = {}) {
  if (!Number.isInteger(limit) || limit <= 0) {
    throw new TypeError('limit must be a positive integer')
  }
  if (!Number.isInteger(windowMs) || !Number.isFinite(windowMs) || windowMs <= 0) {
    throw new TypeError('windowMs must be a positive finite integer')
  }
  if (typeof now !== 'function') {
    throw new TypeError('now must be a function')
  }

  let initialSample
  try {
    initialSample = now()
  } catch {
    throw new TypeError('now must return a finite number')
  }
  if (!Number.isFinite(initialSample)) {
    throw new TypeError('now must return a finite number')
  }

  let windowStartedAt = initialSample
  let lastObservedAt = initialSample
  let acceptedCount = 0

  function deniedAt(current) {
    const elapsedMs = current - windowStartedAt
    return {
      allowed: false,
      remaining: 0,
      retryAfterSeconds: Math.max(
        1,
        Math.ceil((windowMs - elapsedMs) / 1_000),
      ),
    }
  }

  return {
    consume() {
      let current
      try {
        current = now()
      } catch {
        return deniedAt(lastObservedAt)
      }
      if (!Number.isFinite(current) || current < lastObservedAt) {
        return deniedAt(lastObservedAt)
      }
      if (current - windowStartedAt >= windowMs) {
        windowStartedAt = current
        acceptedCount = 0
      }
      lastObservedAt = current
      if (acceptedCount < limit) {
        acceptedCount += 1
        return {
          allowed: true,
          remaining: limit - acceptedCount,
          retryAfterSeconds: 0,
        }
      }
      return deniedAt(current)
    },
  }
}
