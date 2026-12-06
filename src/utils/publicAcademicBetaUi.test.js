import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import { localizedContent } from '../data/localizedContent.js'
import {
  ACTIVE_INSTITUTION,
  CAMPUS_PREFERENCES_STORAGE_KEY,
  CAMPUS_PREFERENCES_VERSION,
} from './campusPreferences.js'

const vite = await createServer({
  appType: 'custom',
  logLevel: 'error',
  server: { middlewareMode: true },
})
const appModule = await vite.ssrLoadModule('/src/App.jsx')
const campusCardModule = await vite.ssrLoadModule(
  '/src/components/CampusPreferenceCard.jsx',
)
const calendarPageModule = await vite.ssrLoadModule(
  '/src/components/NoticeCalendarPage.jsx',
)

test.after(async () => {
  await vite.close()
})

function createPreferencesPayload(selectedCampuses, version = CAMPUS_PREFERENCES_VERSION) {
  return JSON.stringify({
    version,
    institutionPreferences: {
      [ACTIVE_INSTITUTION]: {
        selectedCampuses,
      },
    },
  })
}

function createTrackedLocalStorage(entries = {}) {
  const values = new Map(Object.entries(entries))
  const calls = {
    clear: 0,
    removeItem: [],
    setItem: [],
  }

  return {
    calls,
    getItem(key) {
      return values.get(key) ?? null
    },
    setItem(key, value) {
      calls.setItem.push([key, value])
      values.set(key, value)
    },
    removeItem(key) {
      calls.removeItem.push(key)
      values.delete(key)
    },
    clear() {
      calls.clear += 1
      values.clear()
    },
  }
}

function runStartupInitializer(localStorage, publicAcademicBetaEnabled) {
  const originalWindow = globalThis.window
  globalThis.window = { localStorage }

  try {
    return appModule.initializeCampusPreferences(publicAcademicBetaEnabled)
  } finally {
    if (originalWindow === undefined) {
      delete globalThis.window
    } else {
      globalThis.window = originalWindow
    }
  }
}

async function withTrackedBrowser(localStorage, operation) {
  const originalWindow = globalThis.window
  globalThis.window = {
    localStorage,
    location: {
      origin: 'https://public.example',
    },
  }

  try {
    return await operation()
  } finally {
    if (originalWindow === undefined) {
      delete globalThis.window
    } else {
      globalThis.window = originalWindow
    }
  }
}

function assertStorageWasNotCleared(localStorage) {
  assert.deepEqual(localStorage.calls.removeItem, [])
  assert.equal(localStorage.calls.clear, 0)
}

function createSubscriptionSession(overrides = {}) {
  return {
    status: 'idle',
    selectedBundles: ['spring_summer', 'fall_winter'],
    submittedSelection: null,
    result: null,
    subscriptionUrl: null,
    errorType: null,
    ...overrides,
  }
}

function renderCalendarPage({
  configuration,
  preferences,
  session = createSubscriptionSession(),
  controlsLocked = false,
}) {
  return renderToStaticMarkup(
    createElement(calendarPageModule.default, {
      copy: configuration.copy,
      preferences,
      onSelectedCampusesChange: () => ({ persisted: true }),
      disabledCampusIds: configuration.disabledCampusIds,
      publicAcademicBetaEnabled:
        configuration.publicAcademicBetaEnabled,
      academicSubscriptionSession: session,
      controlsLocked,
      onAcademicBundlesChange: () => {},
      onProvisionAcademicSubscription: () => {},
      onResetAcademicSubscription: () => {},
    }),
  )
}

test('App startup rewrites an unknown-only beta selection to the canonical empty selection', () => {
  const capabilitySentinel = 'capability-token-must-survive'
  const localStorage = createTrackedLocalStorage({
    'noticepilot:unrelated-state': 'preserved',
    'noticepilot:academic-subscription-capability': capabilitySentinel,
    [CAMPUS_PREFERENCES_STORAGE_KEY]: createPreferencesPayload([
      'unknown-campus',
    ]),
  })

  const preferences = runStartupInitializer(localStorage, true)

  assert.deepEqual(preferences.selectedCampuses, [])
  assert.equal(localStorage.calls.setItem.length, 1)
  assert.equal(localStorage.calls.setItem[0][0], CAMPUS_PREFERENCES_STORAGE_KEY)
  assert.deepEqual(
    JSON.parse(localStorage.calls.setItem[0][1]).institutionPreferences[
      ACTIVE_INSTITUTION
    ].selectedCampuses,
    [],
  )
  assert.equal(localStorage.getItem('noticepilot:unrelated-state'), 'preserved')
  assert.equal(
    localStorage.getItem('noticepilot:academic-subscription-capability'),
    capabilitySentinel,
  )
  assertStorageWasNotCleared(localStorage)
})

test('App startup rewrites a mixed beta selection while retaining the supported campus', () => {
  const localStorage = createTrackedLocalStorage({
    [CAMPUS_PREFERENCES_STORAGE_KEY]: createPreferencesPayload([
      'samcheok',
      'unknown-campus',
    ]),
  })

  const preferences = runStartupInitializer(localStorage, true)

  assert.deepEqual(preferences.selectedCampuses, ['samcheok'])
  assert.equal(localStorage.calls.setItem.length, 1)
  assert.deepEqual(
    JSON.parse(localStorage.calls.setItem[0][1]).institutionPreferences[
      ACTIVE_INSTITUTION
    ].selectedCampuses,
    ['samcheok'],
  )
  assertStorageWasNotCleared(localStorage)
})

test('App startup leaves an already canonical beta selection untouched', () => {
  const storedValue = createPreferencesPayload(['chuncheon', 'dogye'])
  const localStorage = createTrackedLocalStorage({
    [CAMPUS_PREFERENCES_STORAGE_KEY]: storedValue,
  })

  const preferences = runStartupInitializer(localStorage, true)

  assert.deepEqual(preferences.selectedCampuses, ['chuncheon', 'dogye'])
  assert.deepEqual(localStorage.calls.setItem, [])
  assert.equal(localStorage.getItem(CAMPUS_PREFERENCES_STORAGE_KEY), storedValue)
  assertStorageWasNotCleared(localStorage)
})

test('App startup leaves malformed and version-mismatched campus storage untouched', () => {
  for (const storedValue of [
    '{not json',
    createPreferencesPayload(['gangneung_wonju'], CAMPUS_PREFERENCES_VERSION + 1),
  ]) {
    const localStorage = createTrackedLocalStorage({
      [CAMPUS_PREFERENCES_STORAGE_KEY]: storedValue,
    })

    const preferences = runStartupInitializer(localStorage, true)

    assert.deepEqual(preferences.selectedCampuses, [])
    assert.deepEqual(localStorage.calls.setItem, [])
    assert.equal(localStorage.getItem(CAMPUS_PREFERENCES_STORAGE_KEY), storedValue)
    assertStorageWasNotCleared(localStorage)
  }
})

test('App startup preserves the ordinary non-beta Gangneung-Wonju selection', () => {
  const storedValue = createPreferencesPayload([
    'chuncheon',
    'gangneung_wonju',
  ])
  const localStorage = createTrackedLocalStorage({
    [CAMPUS_PREFERENCES_STORAGE_KEY]: storedValue,
  })

  const preferences = runStartupInitializer(localStorage, false)

  assert.deepEqual(preferences.selectedCampuses, [
    'chuncheon',
    'gangneung_wonju',
  ])
  assert.deepEqual(localStorage.calls.setItem, [])
  assert.equal(localStorage.getItem(CAMPUS_PREFERENCES_STORAGE_KEY), storedValue)
  assertStorageWasNotCleared(localStorage)
})

test('the disabled Korean campus chip renders the authoritative separator and status', () => {
  const copy = localizedContent.ko.calendarPage.campusPreference
  const CampusPreferenceCard = campusCardModule.default
  const html = renderToStaticMarkup(
    createElement(CampusPreferenceCard, {
      copy,
      preferences: { selectedCampuses: ['gangneung_wonju'] },
      onSelectedCampusesChange: () => ({ persisted: true }),
      disabledCampusIds: ['gangneung_wonju'],
    }),
  )

  assert.match(html.replace(/<[^>]+>/g, ''), /강릉·원주: 준비 중/)
  assert.match(html, /disabled=""/)
  const unavailableCampusChip = html.match(
    /<label class="campus-chip unavailable">([\s\S]*?)<\/label>/,
  )?.[1]
  assert.ok(unavailableCampusChip)
  assert.doesNotMatch(unavailableCampusChip, /checked=""/)
})

test('App enables the public academic beta only for the exact true build flag', () => {
  assert.equal(
    appModule.isPublicAcademicBetaBuild({
      VITE_NOTICEPILOT_PUBLIC_ACADEMIC_BETA: 'true',
    }),
    true,
  )

  for (const value of [undefined, '', 'false', 'TRUE', true, 1]) {
    assert.equal(
      appModule.isPublicAcademicBetaBuild({
        VITE_NOTICEPILOT_PUBLIC_ACADEMIC_BETA: value,
      }),
      false,
    )
  }
})

test('App campus changes persist the beta-normalized selection and retain ordinary non-beta campuses', async () => {
  const betaStorage = createTrackedLocalStorage()
  const betaResult = await withTrackedBrowser(betaStorage, () =>
    appModule.applyCampusPreferenceSelection(
      {
        selectedCampuses: ['chuncheon'],
        includeCommonNotices: true,
      },
      ['gangneung_wonju', 'dogye', 'chuncheon'],
      true,
    ),
  )

  assert.deepEqual(betaResult.preferences.selectedCampuses, [
    'chuncheon',
    'dogye',
  ])
  assert.deepEqual(
    JSON.parse(betaStorage.calls.setItem[0][1]).institutionPreferences[
      ACTIVE_INSTITUTION
    ].selectedCampuses,
    ['chuncheon', 'dogye'],
  )
  assert.equal(betaStorage.calls.setItem.length, 1)
  assertStorageWasNotCleared(betaStorage)

  const ordinaryStorage = createTrackedLocalStorage()
  const ordinaryResult = await withTrackedBrowser(ordinaryStorage, () =>
    appModule.applyCampusPreferenceSelection(
      {
        selectedCampuses: ['chuncheon'],
        includeCommonNotices: true,
      },
      ['gangneung_wonju', 'dogye'],
      false,
    ),
  )

  assert.deepEqual(ordinaryResult.preferences.selectedCampuses, [
    'dogye',
    'gangneung_wonju',
  ])
  assert.deepEqual(
    JSON.parse(ordinaryStorage.calls.setItem[0][1]).institutionPreferences[
      ACTIVE_INSTITUTION
    ].selectedCampuses,
    ['dogye', 'gangneung_wonju'],
  )
  assert.equal(ordinaryStorage.calls.setItem.length, 1)
  assertStorageWasNotCleared(ordinaryStorage)
})

test('App rejects an unsupported beta campus before provisioning and storage mutation', async () => {
  const localStorage = createTrackedLocalStorage({
    'noticepilot:academic-subscription-capability': 'must-survive',
  })
  let startedCalls = 0
  let provisionCalls = 0

  await assert.rejects(
    withTrackedBrowser(localStorage, () =>
      appModule.provisionAppAcademicSubscription({
        publicAcademicBetaEnabled: true,
        configuredOrigin: 'https://configured.example',
        browserOrigin: 'https://public.example',
        campusPreferences: {
          selectedCampuses: ['gangneung_wonju'],
        },
        selectedBundles: ['spring_summer'],
        profileCopy:
          localizedContent.en.calendarPage.academicSubscription.profile,
        onProvisioningStarted: () => {
          startedCalls += 1
        },
        provision: async () => {
          provisionCalls += 1
          throw new Error('provision should not run')
        },
      }),
    ),
    (error) => error?.type === 'unsupported_campus_selection',
  )

  assert.equal(startedCalls, 0)
  assert.equal(provisionCalls, 0)
  assert.deepEqual(localStorage.calls.setItem, [])
  assert.equal(
    localStorage.getItem('noticepilot:academic-subscription-capability'),
    'must-survive',
  )
  assertStorageWasNotCleared(localStorage)
})

test('App provisions canonical beta campuses on the browser origin without storing the capability', async () => {
  const localStorage = createTrackedLocalStorage()
  const token = 'T'.repeat(43)
  let submittedSelection = null
  let provisionedRequest = null

  const received = await withTrackedBrowser(localStorage, () =>
    appModule.provisionAppAcademicSubscription({
      publicAcademicBetaEnabled: true,
      configuredOrigin: 'https://configured.example',
      browserOrigin: 'https://public.example',
      campusPreferences: {
        selectedCampuses: ['dogye', 'chuncheon'],
      },
      selectedBundles: ['fall_winter', 'spring_summer'],
      profileCopy:
        localizedContent.en.calendarPage.academicSubscription.profile,
      onProvisioningStarted: (selection) => {
        submittedSelection = selection
      },
      provision: async (request) => {
        provisionedRequest = request
        return {
          subscriptionPath: `/calendar/postgres/${token}.ics`,
        }
      },
    }),
  )

  assert.deepEqual(
    provisionedRequest.subscriptionProfile.campusSelection.selectedCampuses,
    ['chuncheon', 'dogye'],
  )
  assert.deepEqual(provisionedRequest.subscriptionBundles, [
    'spring_summer',
    'fall_winter',
  ])
  assert.deepEqual(submittedSelection, {
    campuses: ['chuncheon', 'dogye'],
    bundles: ['spring_summer', 'fall_winter'],
  })
  assert.equal(
    received.subscriptionUrl,
    `https://public.example/calendar/postgres/${token}.ics`,
  )
  assert.deepEqual(localStorage.calls.setItem, [])
  assertStorageWasNotCleared(localStorage)
})

test('App preserves configured-origin provisioning for ordinary non-beta campuses', async () => {
  const token = 'N'.repeat(43)
  let provisionedRequest = null

  const received = await appModule.provisionAppAcademicSubscription({
    publicAcademicBetaEnabled: false,
    configuredOrigin: 'https://configured.example',
    browserOrigin: 'http://localhost:5173',
    campusPreferences: {
      selectedCampuses: ['gangneung_wonju'],
    },
    selectedBundles: ['spring_summer'],
    profileCopy: localizedContent.en.calendarPage.academicSubscription.profile,
    onProvisioningStarted: () => {},
    provision: async (request) => {
      provisionedRequest = request
      return {
        subscriptionPath: `/calendar/postgres/${token}.ics`,
      }
    },
  })

  assert.deepEqual(
    provisionedRequest.subscriptionProfile.campusSelection.selectedCampuses,
    ['gangneung_wonju'],
  )
  assert.equal(
    received.subscriptionUrl,
    `https://configured.example/calendar/postgres/${token}.ics`,
  )
})

test('App beta UI hides academic capability values while retaining copy and calendar guidance', () => {
  const configuration =
    appModule.createAcademicCalendarPageConfiguration({
      copy: localizedContent.en.calendarPage,
      publicAcademicBetaEnabled: true,
      configuredOrigin: 'https://configured.example',
      errorType: null,
    })
  const html = renderCalendarPage({
    configuration,
    preferences: {
      selectedCampuses: ['gangneung_wonju', 'chuncheon'],
    },
    session: createSubscriptionSession({
      status: 'ready',
      submittedSelection: {
        campuses: ['chuncheon'],
        bundles: ['spring_summer'],
      },
      result: {
        calendarName: 'Public beta academic calendar',
        subscribedAt: '2026-07-30T00:00:00Z',
        tokenFingerprint: '012345abcdef',
        subscriptionPath: `/calendar/postgres/${'B'.repeat(43)}.ics`,
      },
      subscriptionUrl: `https://public.example/calendar/postgres/${'B'.repeat(43)}.ics`,
    }),
  })
  const text = html.replace(/<[^>]+>/g, '')

  assert.match(html, />Public Beta</)
  assert.match(html, /Academic calendars for the 2026 academic year/)
  assert.match(text, /Gangneung-Wonju: Coming later/)
  assert.match(html, /class="campus-chip unavailable"/)
  assert.match(html, /Copy subscription address/)
  assert.match(
    text,
    /Copy the subscription address, then add it in your calendar app as a URL subscription/,
  )
  assert.doesNotMatch(html, /012345abcdef/)
  assert.doesNotMatch(html, /https:\/\/public\.example\/calendar\/postgres/)
  assert.doesNotMatch(html, /calendar\/postgres\/B{43}\.ics/)
  assert.doesNotMatch(html, /public internet deployment is deferred/)
})

test('public beta idle UI explains local-only creation and renders no provisioning action', () => {
  const configuration =
    appModule.createAcademicCalendarPageConfiguration({
      copy: localizedContent.en.calendarPage,
      publicAcademicBetaEnabled: true,
      configuredOrigin: '',
      errorType: null,
    })
  const html = renderCalendarPage({
    configuration,
    preferences: { selectedCampuses: ['chuncheon'] },
  })
  const text = html.replace(/<[^>]+>/g, '')

  assert.match(
    text,
    /Subscription creation is available only from the local NoticePilot runtime/,
  )
  assert.match(text, /Use an existing academic calendar subscription address/)
  assert.doesNotMatch(text, /Create one academic calendar subscription/)
  assert.doesNotMatch(text, /Not created/)
  assert.doesNotMatch(html, />Create academic subscription</)
  assert.doesNotMatch(html, /aria-busy=/)
})

test('App non-beta UI configuration preserves campus selection and the configured-origin warning', () => {
  const configuration =
    appModule.createAcademicCalendarPageConfiguration({
      copy: localizedContent.en.calendarPage,
      publicAcademicBetaEnabled: false,
      configuredOrigin: 'https://configured.example',
      errorType: null,
    })
  const html = renderCalendarPage({
    configuration,
    preferences: {
      selectedCampuses: ['gangneung_wonju'],
    },
    session: createSubscriptionSession({
      status: 'ready',
      submittedSelection: {
        campuses: ['gangneung_wonju'],
        bundles: ['spring_summer'],
      },
      result: {
        calendarName: 'Ordinary academic calendar',
        subscribedAt: '2026-07-30T00:00:00Z',
        tokenFingerprint: '012345abcdef',
        subscriptionPath: `/calendar/postgres/${'R'.repeat(43)}.ics`,
      },
      subscriptionUrl: `https://configured.example/calendar/postgres/${'R'.repeat(43)}.ics`,
    }),
  })

  const gangneungWonjuChip = html.match(
    /<label class="campus-chip selected">([\s\S]*?)<\/label>/,
  )?.[1]
  assert.ok(gangneungWonjuChip)
  assert.match(gangneungWonjuChip, /checked=""/)
  assert.doesNotMatch(gangneungWonjuChip, /disabled=""/)
  assert.doesNotMatch(html, />Public Beta</)
  assert.match(html, /public internet subscription address is deferred/)

  const localConfiguration =
    appModule.createAcademicCalendarPageConfiguration({
      copy: localizedContent.en.calendarPage,
      publicAcademicBetaEnabled: false,
      configuredOrigin: '',
      errorType: null,
    })
  assert.match(
    localConfiguration.copy.academicSubscription.localTestWarning,
    /local-development subscription address/,
  )
})

test('the local subscription UI renders the dedicated 429 rate-limit message', () => {
  const configuration =
    appModule.createAcademicCalendarPageConfiguration({
      copy: localizedContent.en.calendarPage,
      publicAcademicBetaEnabled: false,
      configuredOrigin: 'https://configured.example',
      errorType: 'academic_provisioning_rate_limited',
    })
  const html = renderCalendarPage({
    configuration,
    preferences: {
      selectedCampuses: ['chuncheon'],
    },
    session: createSubscriptionSession({
      status: 'blocked',
      errorType: 'academic_provisioning_rate_limited',
    }),
  })

  assert.match(
    html,
    /Too many requests have temporarily limited academic calendar subscription creation/,
  )
  assert.match(html, /Reopen this page and try again/)
})

test('academic subscription UI renders a distinct bilingual message for every projected failure', () => {
  const cases = [
    {
      errorType: 'invalid_calendar_origin',
      errorProjection: 'unsupported_delivery_origin',
      status: 'fix_required',
      en: 'This calendar delivery origin is not supported. Use a supported origin and try again.',
      ko: '이 캘린더 전달 origin은 지원하지 않습니다. 지원되는 origin을 사용한 후 다시 시도해 주세요.',
    },
    {
      errorType: 'unsupported_campus_selection',
      errorProjection: 'profile_validation_failed',
      status: 'fix_required',
      en: 'The campus, semester, or profile details could not be validated. Review them and try again.',
      ko: '캠퍼스, 학기 묶음 또는 프로필 정보를 확인한 뒤 다시 시도해 주세요.',
    },
    {
      errorType: 'academic_direct_feed_conflict',
      errorProjection: 'profile_provisioning_failed',
      status: 'conflict',
      en: 'This subscription profile could not be created. Start with a new profile before trying again.',
      ko: '이 구독 프로필을 생성하지 못했습니다. 새 프로필로 시작한 후 다시 시도해 주세요.',
    },
    {
      errorType: 'server_error',
      errorProjection: 'feed_generation_failed',
      status: 'indeterminate',
      en: 'The calendar feed could not be generated. No automatic retry was made.',
      ko: '캘린더 피드를 생성하지 못했습니다. 자동 재시도하지 않았습니다.',
    },
    {
      errorType: 'academic_direct_feed_unavailable',
      errorProjection: 'backend_unavailable',
      status: 'indeterminate',
      en: 'The calendar service is unavailable. No automatic retry was made.',
      ko: '캘린더 서비스를 현재 사용할 수 없습니다. 자동 재시도하지 않았습니다.',
    },
  ]

  for (const failure of cases) {
    for (const [language, expected] of [
      ['en', failure.en],
      ['ko', failure.ko],
    ]) {
      const configuration = appModule.createAcademicCalendarPageConfiguration({
        copy: localizedContent[language].calendarPage,
        publicAcademicBetaEnabled: false,
        configuredOrigin: 'https://configured.example',
        errorType: failure.errorType,
        errorProjection: failure.errorProjection,
      })
      const html = renderCalendarPage({
        configuration,
        preferences: { selectedCampuses: ['chuncheon'] },
        session: createSubscriptionSession({
          status: failure.status,
          errorType: failure.errorType,
          errorProjection: failure.errorProjection,
        }),
      })

      assert.ok(html.replace(/<[^>]+>/g, '').includes(expected))
    }
  }
})

test('academic subscription controls remain locked while provisioning is in flight', () => {
  const configuration = appModule.createAcademicCalendarPageConfiguration({
    copy: localizedContent.en.calendarPage,
    publicAcademicBetaEnabled: false,
    configuredOrigin: 'https://configured.example',
    errorType: null,
    errorProjection: null,
  })
  const html = renderCalendarPage({
    configuration,
    preferences: { selectedCampuses: ['chuncheon'] },
    session: createSubscriptionSession({ status: 'provisioning' }),
    controlsLocked: true,
  })
  const bundleGroup = html.match(
    /<fieldset class="academic-bundle-group"[\s\S]*?<\/fieldset>/,
  )?.[0]

  assert.ok(bundleGroup)
  assert.match(bundleGroup, /disabled=""/)
  assert.match(html, /aria-busy="true"/)
})
