const storageKey = 'noticepilot:v1'
const schemaVersion = 1
const supportedLanguages = new Set(['en', 'ko'])

function normalizePersistedState(state) {
  if (!state || !supportedLanguages.has(state.language)) {
    return null
  }

  return { language: state.language }
}

function serializePersistedState(state) {
  return JSON.stringify({
    schemaVersion,
    state,
  })
}

function removeStoredState(localStorage) {
  try {
    const storage = localStorage ?? window.localStorage
    storage.removeItem(storageKey)
  } catch {
    // Browser privacy settings can block both storage access and cleanup.
  }
}

export function loadNoticePilotState() {
  if (typeof window === 'undefined') {
    return null
  }

  let localStorage

  try {
    localStorage = window.localStorage
    const storedValue = localStorage.getItem(storageKey)

    if (!storedValue) {
      return null
    }

    const parsedValue = JSON.parse(storedValue)

    if (parsedValue?.schemaVersion !== schemaVersion) {
      removeStoredState(localStorage)
      return null
    }

    const normalizedState = normalizePersistedState(parsedValue.state)
    if (!normalizedState) {
      removeStoredState(localStorage)
      return null
    }

    const sanitizedValue = serializePersistedState(normalizedState)
    if (storedValue !== sanitizedValue) {
      try {
        localStorage.setItem(storageKey, sanitizedValue)
      } catch {
        removeStoredState(localStorage)
      }
    }

    return normalizedState
  } catch {
    removeStoredState(localStorage)
    return null
  }
}

export function saveNoticePilotState(state) {
  if (typeof window === 'undefined') {
    return
  }

  let localStorage

  try {
    localStorage = window.localStorage
    const normalizedState = normalizePersistedState(state)

    if (!normalizedState) {
      removeStoredState(localStorage)
      return
    }

    const serializedState = serializePersistedState(normalizedState)
    let storedValue

    try {
      storedValue = localStorage.getItem(storageKey)
    } catch {
      storedValue = null
    }

    if (storedValue === serializedState) {
      return
    }

    localStorage.setItem(storageKey, serializedState)
  } catch {
    removeStoredState(localStorage)
  }
}

export function clearNoticePilotState() {
  if (typeof window === 'undefined') {
    return
  }

  removeStoredState()
}
