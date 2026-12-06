import { useEffect, useReducer, useRef, useState } from 'react'
import AnalysisDashboard from './components/AnalysisDashboard.jsx'
import ConfirmationModal from './components/ConfirmationModal.jsx'
import EmptyState from './components/EmptyState.jsx'
import ExportPanel from './components/ExportPanel.jsx'
import Header from './components/Header.jsx'
import NoticeCalendarPage from './components/NoticeCalendarPage.jsx'
import NoticeInput from './components/NoticeInput.jsx'
import NoticePilotTabs from './components/NoticePilotTabs.jsx'
import SourceEvidencePanel from './components/SourceEvidencePanel.jsx'
import DemoExampleSection from './components/intro/DemoExampleSection.jsx'
import FeatureSection from './components/intro/FeatureSection.jsx'
import FinalProductStatement from './components/intro/FinalProductStatement.jsx'
import MvpScopeSection from './components/intro/MvpScopeSection.jsx'
import ProblemSection from './components/intro/ProblemSection.jsx'
import ProjectOverview from './components/intro/ProjectOverview.jsx'
import SolutionSection from './components/intro/SolutionSection.jsx'
import TechStackSection from './components/intro/TechStackSection.jsx'
import UserScenarioSection from './components/intro/UserScenarioSection.jsx'
import {
  createMockAnalysisResult,
  getMockNotice,
} from './data/mockAnalysisResult.js'
import { localizedContent } from './data/localizedContent.js'
import { analyzeNoticeWithServerMock } from './utils/analyzeApi.js'
import {
  deleteSectionItem,
  toggleCalendarEventSelected,
  toggleTaskCompleted,
  updateCalendarEventField,
  updateSectionItem,
} from './utils/analysisHandlers.js'
import {
  ACTIVE_INSTITUTION,
  CAMPUS_PREFERENCES_STORAGE_KEY,
  CAMPUS_PREFERENCES_VERSION,
  createCampusPreferencesSnapshot,
  loadCampusPreferences,
  normalizeCampusPreferences,
  saveCampusPreferences,
} from './utils/campusPreferences.js'
import { detectPrivacyPatterns } from './utils/privacyPatterns.js'
import {
  clearNoticePilotState,
  loadNoticePilotState,
  saveNoticePilotState,
} from './utils/storage.js'
import { validateAnalysisResult } from './utils/validateAnalysisResult.js'
import { createAcademicSubscriptionProfile, normalizeAcademicSubscriptionBundles } from './utils/academicSubscriptionProfile.js'
import { provisionAcademicSubscription } from './utils/academicSubscriptionApi.js'
import {
  provisionAcademicCalendarSubscription,
} from './utils/academicCalendarOrigin.js'
import { academicSubscriptionInitialState, classifyAcademicProvisionFailure, reduceAcademicSubscriptionState, runSynchronousProvisioning } from './utils/academicSubscriptionState.js'
import {
  defaultWorkspaceTab,
  resolveWorkspaceRoute,
  workspaceTabs,
} from './utils/workspaceRoute.js'
import {
  PUBLIC_ACADEMIC_BETA_DISABLED_CAMPUSES,
  normalizePublicAcademicBetaCampuses,
  requirePublicAcademicBetaCampusSelection,
} from '../shared/publicAcademicBetaPolicy.js'

const maxUploadSizeBytes = 1024 * 1024
const acceptedTextExtensions = ['.txt', '.md']
const publicAcademicBetaEnabled = isPublicAcademicBetaBuild(import.meta.env)
const analysisSections = [
  'deadlines',
  'tasks',
  'submissions',
  'requirements',
  'cautions',
  'calendarEvents',
]
const analysisSources = {
  clientMock: 'clientMock',
  serverMock: 'serverMock',
}

export function isPublicAcademicBetaBuild(environment) {
  return environment?.VITE_NOTICEPILOT_PUBLIC_ACADEMIC_BETA === 'true'
}

function campusSelectionsMatch(left, right) {
  return (
    left.length === right.length &&
    left.every((campusId, index) => campusId === right[index])
  )
}

function getRawStoredCampusSelection() {
  if (typeof window === 'undefined') {
    return null
  }

  try {
    const storedValue = window.localStorage.getItem(
      CAMPUS_PREFERENCES_STORAGE_KEY,
    )

    if (!storedValue) {
      return null
    }

    const parsedValue = JSON.parse(storedValue)

    if (parsedValue?.version !== CAMPUS_PREFERENCES_VERSION) {
      return null
    }

    const rawPreferences =
      parsedValue?.institutionPreferences?.[ACTIVE_INSTITUTION] ?? parsedValue

    return Array.isArray(rawPreferences?.selectedCampuses)
      ? rawPreferences.selectedCampuses
      : null
  } catch {
    return null
  }
}

export function initializeCampusPreferences(isPublicAcademicBeta) {
  const loadedPreferences = loadCampusPreferences()

  if (!isPublicAcademicBeta) {
    return loadedPreferences
  }

  const rawStoredSelectedCampuses = getRawStoredCampusSelection()
  const normalizedSelectedCampuses = normalizePublicAcademicBetaCampuses(
    loadedPreferences.selectedCampuses,
  )
  const normalizedPreferences = {
    ...loadedPreferences,
    selectedCampuses: normalizedSelectedCampuses,
  }

  if (
    !campusSelectionsMatch(
      rawStoredSelectedCampuses ?? loadedPreferences.selectedCampuses,
      normalizedSelectedCampuses,
    )
  ) {
    saveCampusPreferences(normalizedPreferences)
  }

  return normalizedPreferences
}

export function applyCampusPreferenceSelection(
  currentPreferences,
  nextSelectedCampuses,
  isPublicAcademicBeta,
) {
  const ordinaryCampusPreferences = normalizeCampusPreferences({
    ...currentPreferences,
    selectedCampuses: nextSelectedCampuses,
    includeCommonNotices: true,
  })
  const nextCampusPreferences = isPublicAcademicBeta
    ? {
        ...ordinaryCampusPreferences,
        selectedCampuses: normalizePublicAcademicBetaCampuses(
          ordinaryCampusPreferences.selectedCampuses,
        ),
      }
    : ordinaryCampusPreferences

  return {
    preferences: nextCampusPreferences,
    persistenceResult: saveCampusPreferences(nextCampusPreferences),
  }
}

export function createAcademicCalendarPageConfiguration({
  copy,
  publicAcademicBetaEnabled: isPublicAcademicBeta,
  configuredOrigin,
  errorProjection,
}) {
  return {
    copy: {
      ...copy,
      academicSubscription: {
        ...copy.academicSubscription,
        localTestWarning: isPublicAcademicBeta
          ? null
          : configuredOrigin
            ? copy.academicSubscription.lanHttpsWarning
            : copy.academicSubscription.localDevelopmentWarning,
        errorMessage: errorProjection
          ? copy.academicSubscriptionErrors[errorProjection]
          : null,
      },
    },
    disabledCampusIds: isPublicAcademicBeta
      ? PUBLIC_ACADEMIC_BETA_DISABLED_CAMPUSES
      : [],
    publicAcademicBetaEnabled: isPublicAcademicBeta,
  }
}

export function provisionAppAcademicSubscription({
  publicAcademicBetaEnabled: isPublicAcademicBeta,
  configuredOrigin,
  browserOrigin,
  campusPreferences,
  selectedBundles,
  profileCopy,
  onProvisioningStarted,
  provision,
}) {
  let submittedSelection = null
  let normalizedBundles = null

  return provisionAcademicCalendarSubscription({
    configuredOrigin: isPublicAcademicBeta
      ? browserOrigin
      : configuredOrigin,
    browserOrigin,
    createSubscriptionBundles: () => {
      normalizedBundles = normalizeAcademicSubscriptionBundles(selectedBundles)
      return normalizedBundles
    },
    createProfile: () => {
      const selectedCampuses = isPublicAcademicBeta
        ? requirePublicAcademicBetaCampusSelection(
            campusPreferences.selectedCampuses,
          )
        : campusPreferences.selectedCampuses
      const profile = createAcademicSubscriptionProfile({
        selectedCampuses,
        calendarName: profileCopy.calendarName,
        displayName: profileCopy.displayName,
      })
      submittedSelection = {
        campuses: profile.campusSelection.selectedCampuses,
        bundles: normalizedBundles,
      }
      return profile
    },
    onProvisioningStarted: () => {
      onProvisioningStarted(submittedSelection)
    },
    provision,
  })
}

function normalizeWorkspaceHash() {
  if (typeof window === 'undefined') {
    return defaultWorkspaceTab
  }

  const route = resolveWorkspaceRoute(window.location.hash)

  if (window.location.hash !== route.hash) {
    window.history.replaceState(null, '', route.hash)
  }

  return route.workspaceId
}

export default function App() {
  const [savedState] = useState(() => loadNoticePilotState() || {})
  const [activeWorkspaceTab, setActiveWorkspaceTab] = useState(() =>
    typeof window === 'undefined'
      ? defaultWorkspaceTab
      : resolveWorkspaceRoute(window.location.hash).workspaceId,
  )
  const [campusPreferences, setCampusPreferences] = useState(() =>
    initializeCampusPreferences(publicAcademicBetaEnabled),
  )
  const initialLanguage = savedState.language || 'en'
  const [language, setLanguage] = useState(initialLanguage)
  const [noticeTitle, setNoticeTitle] = useState(savedState.noticeTitle || '')
  const [extractedText, setExtractedText] = useState(
    savedState.extractedText || savedState.sourceText || '',
  )
  const [uploadedFileName, setUploadedFileName] = useState(
    savedState.uploadedFileName || '',
  )
  const [userSelectedNoticeType, setUserSelectedNoticeType] = useState(
    savedState.userSelectedNoticeType || '',
  )
  const [noticePublicationDate, setNoticePublicationDate] = useState(
    savedState.noticePublicationDate || '',
  )
  const [analysisResult, setAnalysisResult] = useState(() =>
    savedState.analysisResult
      ? validateAnalysisResult(
          savedState.analysisResult,
          localizedContent[initialLanguage].validationWarnings,
        )
      : null,
  )
  const [activeEvidence, setActiveEvidence] = useState(null)
  const [inputWarnings, setInputWarnings] = useState([])
  const [error, setError] = useState(null)
  const [confirmationType, setConfirmationType] = useState(null)
  const [pendingAnalysisSource, setPendingAnalysisSource] = useState(null)
  const [isServerAnalyzing, setIsServerAnalyzing] = useState(false)
  const [academicSubscriptionSession, dispatchAcademicSubscription] = useReducer(reduceAcademicSubscriptionState, academicSubscriptionInitialState)
  const academicProvisioningInFlightRef = useRef(false)
  const copy = localizedContent[language]
  const calendarPageConfiguration =
    createAcademicCalendarPageConfiguration({
      copy: copy.calendarPage,
      publicAcademicBetaEnabled,
      configuredOrigin: import.meta.env.VITE_NOTICEPILOT_CALENDAR_ORIGIN,
      errorProjection: academicSubscriptionSession.errorProjection,
    })

  useEffect(() => {
    function handleHashChange() {
      setActiveWorkspaceTab(normalizeWorkspaceHash())
    }

    handleHashChange()
    window.addEventListener('hashchange', handleHashChange)

    return () => {
      window.removeEventListener('hashchange', handleHashChange)
    }
  }, [])

  useEffect(() => {
    saveNoticePilotState({
      language,
      noticeTitle,
      sourceText: extractedText,
      extractedText,
      uploadedFileName,
      userSelectedNoticeType,
      noticePublicationDate,
      analysisResult,
    })
  }, [
    language,
    noticeTitle,
    extractedText,
    uploadedFileName,
    userSelectedNoticeType,
    noticePublicationDate,
    analysisResult,
  ])

  function prepareAnalysisResult(rawResult, nextLanguage = language) {
    return validateAnalysisResult(
      {
        ...rawResult,
        userSelectedNoticeType: userSelectedNoticeType || 'unknown',
        noticePublicationDate,
        uploadedFileName,
        detectedNoticeType: rawResult.detectedNoticeType || '',
      },
      localizedContent[nextLanguage].validationWarnings,
    )
  }

  function getUserPreferencesSnapshot() {
    return createCampusPreferencesSnapshot(campusPreferences)
  }

  function attachUserPreferencesSnapshot(rawResult) {
    return {
      ...rawResult,
      metadata: {
        ...(rawResult.metadata || {}),
        userPreferencesSnapshot: getUserPreferencesSnapshot(),
      },
    }
  }

  function setBlockingError(nextError) {
    setError(nextError)
  }

  function clearErrorType(type) {
    setError((currentError) => (currentError?.type === type ? null : currentError))
  }

  function getInputErrorFromAnalyzeApiError(apiError) {
    const errorMessages = copy.errors.serverAnalyze
    const messageByType = {
      network_error: errorMessages.network,
      unsupported_mode: errorMessages.unsupportedMode,
      ai_not_implemented: errorMessages.aiNotImplemented,
      empty_response: errorMessages.invalidResponse,
      invalid_response: errorMessages.invalidResponse,
      server_error: errorMessages.generic,
    }

    return {
      type: 'server_analyze_error',
      title: errorMessages.title,
      message:
        apiError.serverMessage ||
        messageByType[apiError.type] ||
        errorMessages.generic,
      location: 'input',
    }
  }

  function setFirstEvidenceItem(nextResult, nextLanguage = language) {
    const collectionName = analysisSections.find(
      (sectionName) => nextResult[sectionName]?.length,
    )

    if (!collectionName) {
      setActiveEvidence(null)
      return
    }

    setActiveEvidence({
      type: localizedContent[nextLanguage].collectionLabels[collectionName],
      item: nextResult[collectionName][0],
    })
  }

  function executeMockAnalysis(nextLanguage = language) {
    const mockNotice = getMockNotice(nextLanguage)
    const mockResult = prepareAnalysisResult(
      attachUserPreferencesSnapshot(createMockAnalysisResult(nextLanguage)),
      nextLanguage,
    )

    setNoticeTitle((currentTitle) => currentTitle || mockNotice.noticeTitle)
    setExtractedText((currentText) => currentText || mockNotice.noticeText)
    setAnalysisResult(mockResult)
    setInputWarnings([])
    setError(null)
    setPendingAnalysisSource(null)
    setFirstEvidenceItem(mockResult, nextLanguage)
  }

  async function executeServerMockAnalysis(nextLanguage = language) {
    setIsServerAnalyzing(true)
    setError(null)
    setInputWarnings([])

    try {
      const serverResult = await analyzeNoticeWithServerMock({
        language: nextLanguage,
        noticeTitle,
        extractedText,
        userSelectedNoticeType,
        noticePublicationDate,
        uploadedFileName,
        userPreferencesSnapshot: getUserPreferencesSnapshot(),
      })
      const validatedResult = prepareAnalysisResult(serverResult, nextLanguage)

      setAnalysisResult(validatedResult)
      setPendingAnalysisSource(null)
      setFirstEvidenceItem(validatedResult, nextLanguage)
    } catch (apiError) {
      setBlockingError(getInputErrorFromAnalyzeApiError(apiError))
    } finally {
      setIsServerAnalyzing(false)
    }
  }

  function handleLanguageChange(nextLanguage) {
    setLanguage(nextLanguage)
    setInputWarnings([])
    setError(null)

    setActiveEvidence((currentEvidence) => {
      if (!currentEvidence || !analysisResult) {
        return null
      }

      const collectionName = analysisSections.find((sectionName) =>
        analysisResult[sectionName].some(
          (item) => item.id === currentEvidence.item.id,
        ),
      )

      if (!collectionName) {
        return currentEvidence
      }

      return {
        ...currentEvidence,
        type: localizedContent[nextLanguage].collectionLabels[collectionName],
      }
    })
  }

  function executeAnalysisSource(nextSource) {
    if (nextSource === analysisSources.serverMock) {
      executeServerMockAnalysis()
      return
    }

    executeMockAnalysis()
  }

  function requestAnalysis(
    nextSource,
    { skipOverwrite = false, skipPrivacy = false } = {},
  ) {
    if (analysisResult && !skipOverwrite) {
      setPendingAnalysisSource(nextSource)
      setConfirmationType('overwrite')
      return
    }

    const privacyMatches = detectPrivacyPatterns(extractedText)

    if (privacyMatches.length && !skipPrivacy) {
      setInputWarnings([
        {
          type: 'privacy_patterns_detected',
          message: copy.warnings.privacyPatternsDetected(privacyMatches),
        },
      ])
      setPendingAnalysisSource(nextSource)
      setConfirmationType('privacy')
      return
    }

    executeAnalysisSource(nextSource)
  }

  function requestMockAnalysis(options) {
    requestAnalysis(analysisSources.clientMock, options)
  }

  function requestServerMockAnalysis(options) {
    requestAnalysis(analysisSources.serverMock, options)
  }

  function handleAnalyzeMockNotice() {
    requestMockAnalysis()
  }

  function handleAnalyzeServerMockNotice() {
    requestServerMockAnalysis()
  }

  function handleConfirmAction() {
    const currentConfirmation = confirmationType
    const currentAnalysisSource =
      pendingAnalysisSource || analysisSources.clientMock
    setConfirmationType(null)

    if (currentConfirmation === 'overwrite') {
      requestAnalysis(currentAnalysisSource, { skipOverwrite: true })
      return
    }

    if (currentConfirmation === 'privacy') {
      executeAnalysisSource(currentAnalysisSource)
    }
  }

  function handleCancelConfirmation() {
    setConfirmationType(null)
    setPendingAnalysisSource(null)
  }

  function handleAnalysisMetadataChange(updates) {
    setAnalysisResult((currentResult) => {
      if (!currentResult) {
        return currentResult
      }

      return {
        ...currentResult,
        ...updates,
      }
    })
  }

  function handleSelectedCampusesChange(nextSelectedCampuses) {
    const { preferences: nextCampusPreferences, persistenceResult } =
      applyCampusPreferenceSelection(
        campusPreferences,
        nextSelectedCampuses,
        publicAcademicBetaEnabled,
      )

    setCampusPreferences(nextCampusPreferences)

    return persistenceResult
  }

  function handleAcademicBundlesChange(nextBundles) {
    dispatchAcademicSubscription({ type: 'BUNDLES_CHANGED', bundles: nextBundles })
  }

  async function handleProvisionAcademicSubscription() {
    if (!['idle', 'fix_required'].includes(academicSubscriptionSession.status)) return
    await runSynchronousProvisioning(academicProvisioningInFlightRef, async () => {
      let requestStarted = false
      try {
        const { result, subscriptionUrl } =
          await provisionAppAcademicSubscription({
            publicAcademicBetaEnabled,
            configuredOrigin:
              import.meta.env.VITE_NOTICEPILOT_CALENDAR_ORIGIN,
            browserOrigin: window.location.origin,
            campusPreferences,
            selectedBundles: academicSubscriptionSession.selectedBundles,
            profileCopy: copy.calendarPage.academicSubscription.profile,
            onProvisioningStarted: (submittedSelection) => {
              dispatchAcademicSubscription({
                type: 'SUBMIT_STARTED',
                submittedSelection,
              })
            },
            provision: (request) => {
              requestStarted = true
              return provisionAcademicSubscription(request)
            },
          })
        dispatchAcademicSubscription({ type: 'SUBMIT_SUCCEEDED', result, subscriptionUrl })
      } catch (error) {
        dispatchAcademicSubscription(classifyAcademicProvisionFailure(error, requestStarted))
      }
    })
  }

  const academicSubscriptionControlsLocked = ['provisioning', 'ready', 'blocked', 'conflict', 'indeterminate'].includes(academicSubscriptionSession.status)

  function handleClearNotice() {
    setNoticeTitle('')
    setExtractedText('')
    setUploadedFileName('')
    setUserSelectedNoticeType('')
    setNoticePublicationDate('')
    setAnalysisResult(null)
    setActiveEvidence(null)
    setInputWarnings([])
    setError(null)
    clearNoticePilotState()
  }

  function handleNoticeFileUpload(file) {
    if (!file) {
      return
    }

    const fileName = file.name
    const lowerFileName = fileName.toLowerCase()
    const hasAcceptedExtension = acceptedTextExtensions.some((extension) =>
      lowerFileName.endsWith(extension),
    )

    if (!hasAcceptedExtension) {
      setBlockingError({
        type: 'upload_error',
        title: copy.errors.fileErrorTitle,
        message: copy.errors.unsupportedFile,
        location: 'input',
      })
      return
    }

    if (file.size > maxUploadSizeBytes) {
      setBlockingError({
        type: 'upload_error',
        title: copy.errors.fileErrorTitle,
        message: copy.errors.fileTooLarge,
        location: 'input',
      })
      return
    }

    const reader = new FileReader()

    reader.onload = (event) => {
      setExtractedText(String(event.target.result || ''))
      setUploadedFileName(fileName)
      clearErrorType('upload_error')
    }

    reader.onerror = () => {
      setBlockingError({
        type: 'upload_error',
        title: copy.errors.fileErrorTitle,
        message: copy.errors.fileReadFailed,
        location: 'input',
      })
    }

    reader.readAsText(file)
  }

  function handleItemUpdate(collectionName, itemId, updates) {
    setAnalysisResult((currentResult) => {
      if (!currentResult) {
        return currentResult
      }

      if (collectionName === 'tasks' && 'completed' in updates) {
        return toggleTaskCompleted(currentResult, itemId, updates.completed)
      }

      if (collectionName === 'calendarEvents' && 'selected' in updates) {
        return toggleCalendarEventSelected(currentResult, itemId, updates.selected)
      }

      if (collectionName === 'calendarEvents') {
        return updateCalendarEventField(currentResult, itemId, updates)
      }

      return updateSectionItem(currentResult, collectionName, itemId, updates)
    })
  }

  function handleItemDelete(collectionName, itemId) {
    setAnalysisResult((currentResult) => {
      if (!currentResult) {
        return currentResult
      }

      return deleteSectionItem(currentResult, collectionName, itemId)
    })

    setActiveEvidence((currentEvidence) =>
      currentEvidence?.item.id === itemId ? null : currentEvidence,
    )
  }

  function handleShowEvidence(collectionName, item) {
    setActiveEvidence({
      type: copy.collectionLabels[collectionName],
      item,
    })
  }

  return (
    <div className="app-shell">
      <Header
        copy={copy.header}
        language={language}
        languages={localizedContent}
        onLanguageChange={handleLanguageChange}
      />

      <main>
        <section className="section-band intro-band">
          <div className="content-stack">
            <ProjectOverview content={copy.intro.overview} />
            <div className="intro-grid">
              <ProblemSection content={copy.intro.problem} />
              <SolutionSection content={copy.intro.solution} />
            </div>
            <UserScenarioSection content={copy.intro.useCases} />
            <FeatureSection content={copy.intro.features} />
            <MvpScopeSection content={copy.intro.scope} />
            <TechStackSection content={copy.intro.techStack} />
            <DemoExampleSection content={copy.intro.demo} />
            <FinalProductStatement content={copy.intro.finalStatement} />
          </div>
        </section>

        <section className="section-band workspace-band" id="workspace">
          <div className="workspace-shell">
            <span className="workspace-anchor" id="subscription" aria-hidden="true" />
            <span className="workspace-anchor" id="analyze" aria-hidden="true" />
            <NoticePilotTabs
              copy={copy.workspaceTabs}
              activeTab={activeWorkspaceTab}
            />

            {activeWorkspaceTab === workspaceTabs.analyze ? (
              <div className="workspace-layout">
                <div className="workspace-main">
                  <NoticeInput
                    copy={copy.noticeInput}
                    noticeTitle={noticeTitle}
                    extractedText={extractedText}
                    uploadedFileName={uploadedFileName}
                    userSelectedNoticeType={userSelectedNoticeType}
                    noticePublicationDate={noticePublicationDate}
                    warnings={inputWarnings}
                    error={error}
                    onTitleChange={setNoticeTitle}
                    onExtractedTextChange={setExtractedText}
                    onNoticeTypeChange={(value) => {
                      setUserSelectedNoticeType(value)
                      handleAnalysisMetadataChange({
                        userSelectedNoticeType: value || 'unknown',
                      })
                    }}
                    onPublicationDateChange={(value) => {
                      setNoticePublicationDate(value)
                      handleAnalysisMetadataChange({ noticePublicationDate: value })
                    }}
                    onFileUpload={handleNoticeFileUpload}
                    onAnalyzeMock={handleAnalyzeMockNotice}
                    onAnalyzeServerMock={handleAnalyzeServerMockNotice}
                    isServerAnalyzing={isServerAnalyzing}
                    onClear={handleClearNotice}
                  />

                  {analysisResult ? (
                    <AnalysisDashboard
                      analysisResult={analysisResult}
                      copy={copy.dashboard}
                      cardCopy={copy.card}
                      collectionLabels={copy.collectionLabels}
                      onItemUpdate={handleItemUpdate}
                      onItemDelete={handleItemDelete}
                      onShowEvidence={handleShowEvidence}
                    />
                  ) : (
                    <EmptyState copy={copy.emptyState} />
                  )}
                </div>

                <aside className="workspace-sidebar">
                  <SourceEvidencePanel
                    copy={copy.evidencePanel}
                    evidence={activeEvidence}
                  />
                  <ExportPanel
                    copy={copy.exportPanel}
                    markdownCopy={copy.markdown}
                    analysisResult={analysisResult}
                    error={error}
                    onError={setBlockingError}
                    onClearError={clearErrorType}
                  />
                </aside>
              </div>
            ) : (
              <div className="workspace-calendar-shell">
                <NoticeCalendarPage
                  copy={calendarPageConfiguration.copy}
                  preferences={campusPreferences}
                  onSelectedCampusesChange={handleSelectedCampusesChange}
                  disabledCampusIds={
                    calendarPageConfiguration.disabledCampusIds
                  }
                  publicAcademicBetaEnabled={
                    calendarPageConfiguration.publicAcademicBetaEnabled
                  }
                  academicSubscriptionSession={academicSubscriptionSession}
                  controlsLocked={academicSubscriptionControlsLocked}
                  onAcademicBundlesChange={handleAcademicBundlesChange}
                  onProvisionAcademicSubscription={handleProvisionAcademicSubscription}
                  onResetAcademicSubscription={() => dispatchAcademicSubscription({ type: 'RESET_NEW_PROFILE' })}
                />
              </div>
            )}
          </div>
        </section>
      </main>

      {confirmationType ? (
        <ConfirmationModal
          title={copy.confirmations[confirmationType].title}
          message={copy.confirmations[confirmationType].message}
          confirmLabel={copy.confirmations[confirmationType].confirm}
          cancelLabel={copy.confirmations[confirmationType].cancel}
          onConfirm={handleConfirmAction}
          onCancel={handleCancelConfirmation}
        />
      ) : null}
    </div>
  )
}
