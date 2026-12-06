import assert from 'node:assert/strict'
import test from 'node:test'
import {
  clearNoticePilotState,
  loadNoticePilotState,
  saveNoticePilotState,
} from './storage.js'

const STORAGE_KEY = 'noticepilot:v1'

function createMemoryStorage(initialValues = {}) {
  const values = new Map(Object.entries(initialValues))
  let writeCount = 0

  return {
    get writeCount() {
      return writeCount
    },
    getItem(key) {
      return values.has(key) ? values.get(key) : null
    },
    setItem(key, value) {
      writeCount += 1
      values.set(String(key), String(value))
    },
    removeItem(key) {
      values.delete(key)
    },
  }
}

function installWindow(t, localStorage) {
  const previousDescriptor = Object.getOwnPropertyDescriptor(globalThis, 'window')

  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    writable: true,
    value: { localStorage },
  })

  t.after(() => {
    if (previousDescriptor) {
      Object.defineProperty(globalThis, 'window', previousDescriptor)
    } else {
      delete globalThis.window
    }
  })
}

function storedState(localStorage) {
  const storedValue = localStorage.getItem(STORAGE_KEY)
  return storedValue === null ? null : JSON.parse(storedValue).state
}

test('loads a supported persisted language', (t) => {
  const localStorage = createMemoryStorage({
    [STORAGE_KEY]: JSON.stringify({
      schemaVersion: 1,
      state: { language: 'ko' },
    }),
  })
  installWindow(t, localStorage)

  assert.deepEqual(loadNoticePilotState(), { language: 'ko' })
})

test('scrubs previously persisted notice content while preserving a supported language', (t) => {
  const localStorage = createMemoryStorage({
    [STORAGE_KEY]: JSON.stringify({
      schemaVersion: 1,
      state: {
        language: 'ko',
        noticeTitle: 'Private notice',
        sourceText: '010-0000-0000',
        extractedText: '010-0000-0000',
        uploadedFileName: 'student-20260001.pdf',
        analysisResult: { evidence: 'student-20260001' },
      },
    }),
  })
  installWindow(t, localStorage)

  assert.deepEqual(loadNoticePilotState(), { language: 'ko' })
  assert.deepEqual(storedState(localStorage), { language: 'ko' })
})

test('rejects an unsupported persisted language and removes the invalid state', (t) => {
  const localStorage = createMemoryStorage({
    [STORAGE_KEY]: JSON.stringify({
      schemaVersion: 1,
      state: { language: 'ja' },
    }),
  })
  installWindow(t, localStorage)

  assert.equal(loadNoticePilotState(), null)
  assert.equal(localStorage.getItem(STORAGE_KEY), null)
})

test('removes malformed persisted JSON without throwing', (t) => {
  const localStorage = createMemoryStorage({
    [STORAGE_KEY]: '{not valid JSON',
  })
  installWindow(t, localStorage)

  assert.equal(loadNoticePilotState(), null)
  assert.equal(localStorage.getItem(STORAGE_KEY), null)
})

test('returns null when reading and cleanup are both blocked by the browser', (t) => {
  const unavailableStorage = {
    getItem() {
      throw new Error('read blocked')
    },
    removeItem() {
      throw new Error('cleanup blocked')
    },
  }
  installWindow(t, unavailableStorage)

  let result
  assert.doesNotThrow(() => {
    result = loadNoticePilotState()
  })
  assert.equal(result, null)
})

test('persists only the supported language from an analysis session', (t) => {
  const localStorage = createMemoryStorage()
  installWindow(t, localStorage)

  saveNoticePilotState({
    language: 'en',
    privacyConfirmed: false,
    noticeTitle: 'Private notice',
    sourceText: 'student-20260001',
    extractedText: 'student-20260001',
    uploadedFileName: 'student-20260001.pdf',
    userSelectedNoticeType: 'scholarship',
    noticePublicationDate: '2026-08-16',
    analysisResult: { evidence: 'student-20260001' },
  })

  assert.deepEqual(storedState(localStorage), { language: 'en' })
})

test('does not rewrite storage when only non-persistent session content changes', (t) => {
  const localStorage = createMemoryStorage()
  installWindow(t, localStorage)

  saveNoticePilotState({ language: 'en', extractedText: 'first private value' })
  saveNoticePilotState({ language: 'en', extractedText: 'second private value' })

  assert.equal(localStorage.writeCount, 1)
  assert.deepEqual(storedState(localStorage), { language: 'en' })
})

test('does not throw when saving and cleanup are both blocked by the browser', (t) => {
  const unavailableStorage = {
    setItem() {
      throw new Error('write blocked')
    },
    removeItem() {
      throw new Error('cleanup blocked')
    },
  }
  installWindow(t, unavailableStorage)

  assert.doesNotThrow(() => {
    saveNoticePilotState({ language: 'en' })
  })
})

test('does not throw when browser storage cleanup is blocked', (t) => {
  installWindow(t, {
    removeItem() {
      throw new Error('cleanup blocked')
    },
  })

  assert.doesNotThrow(() => {
    clearNoticePilotState()
  })
})
