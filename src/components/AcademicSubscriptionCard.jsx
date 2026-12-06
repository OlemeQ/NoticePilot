import { useState } from 'react'

export default function AcademicSubscriptionCard({
  copy,
  preferences,
  session,
  controlsLocked,
  publicAcademicBetaEnabled = false,
  onBundlesChange,
  onProvision,
  onResetNewProfile,
}) {
  const [copyState, setCopyState] = useState('idle')
  const selectedCampuses = preferences?.selectedCampuses ?? []
  const ready = session.status === 'ready' && session.result
  const canProvision = !controlsLocked && selectedCampuses.length > 0 && session.selectedBundles.length > 0

  async function copyUrl() {
    if (!ready || typeof navigator?.clipboard?.writeText !== 'function') {
      setCopyState('failure')
      return
    }

    try {
      await navigator.clipboard.writeText(session.subscriptionUrl)
      setCopyState('success')
    } catch {
      setCopyState('failure')
    }
  }

  return (
    <section className="calendar-card academic-subscription-card">
      <div className="calendar-card-inner">
        <div className="subscription-card-header">
          <h2>{copy.title}</h2>
          <div className="subscription-card-badges">
            {publicAcademicBetaEnabled ? (
              <span className="public-beta-badge">
                {copy.publicBetaBadge}
              </span>
            ) : null}
            {!publicAcademicBetaEnabled || ready ? (
              <span
                className={`subscription-state-badge ${session.status}`}
                role="status"
                aria-live="polite"
              >
                {copy.badges[session.status]}
              </span>
            ) : null}
          </div>
        </div>

        <p className="calendar-card-description">
          {publicAcademicBetaEnabled
            ? copy.publicReadOnlyDescription
            : copy.description}
        </p>
        {publicAcademicBetaEnabled ? (
          <p className="subscription-public-beta-disclosure" role="note">
            {copy.publicBetaDisclosure}
          </p>
        ) : null}
        <p className="subscription-scope-note" role="note">
          {copy.supportedScopeNote}
        </p>

        {!publicAcademicBetaEnabled ? (
          <>
            <fieldset
              className="academic-bundle-group"
              disabled={controlsLocked}
            >
              <legend>{copy.bundleLegend}</legend>
              <div className="academic-bundle-list">
                {copy.bundles.map((bundle) => {
                  const isSelected = session.selectedBundles.includes(bundle.id)

                  return (
                    <label
                      key={bundle.id}
                      className={`campus-chip${isSelected ? ' selected' : ''}`}
                    >
                      <input
                        type="checkbox"
                        checked={isSelected}
                        onChange={(event) =>
                          onBundlesChange(
                            event.target.checked
                              ? [...session.selectedBundles, bundle.id]
                              : session.selectedBundles.filter(
                                  (value) => value !== bundle.id,
                                ),
                          )
                        }
                      />
                      <span className="campus-chip-mark" aria-hidden="true">
                        {isSelected ? '✓' : '□'}
                      </span>
                      <span>{bundle.label}</span>
                    </label>
                  )
                })}
              </div>
            </fieldset>

            {!selectedCampuses.length ? (
              <p className="subscription-unavailable" role="alert">
                {copy.emptyCampus}
              </p>
            ) : null}
            {!session.selectedBundles.length ? (
              <p className="subscription-unavailable" role="alert">
                {copy.emptyBundles}
              </p>
            ) : null}
          </>
        ) : null}

        {ready ? (
          <div className="subscription-ready-panel">
            <dl className="subscription-feed-details">
              <div>
                <dt>{copy.details.calendarName}</dt>
                <dd>{session.result.calendarName}</dd>
              </div>
              <div>
                <dt>{copy.details.subscribedAt}</dt>
                <dd>{new Date(session.result.subscribedAt).toLocaleString()}</dd>
              </div>
              <div className="subscription-detail-wide">
                <dt>{copy.details.submittedCampuses}</dt>
                <dd>
                  {session.submittedSelection.campuses
                    .map((campus) => copy.campusLabels[campus])
                    .join(', ')}
                </dd>
              </div>
              <div className="subscription-detail-wide">
                <dt>{copy.details.submittedBundles}</dt>
                <dd>
                  {session.submittedSelection.bundles
                    .map(
                      (bundle) =>
                        copy.bundles.find((item) => item.id === bundle)?.label,
                    )
                  .join(', ')}
                </dd>
              </div>
            </dl>
            <p className="subscription-warning" role="note">
              {copy.copyNextStep}
            </p>
            <button className="primary-button" type="button" onClick={copyUrl}>
              {copy.copyButton}
            </button>
            {copyState === 'success' ? (
              <p className="subscription-copy-status success" role="status">
                {copy.copySuccess}
              </p>
            ) : null}
            {copyState === 'failure' ? (
              <p className="subscription-copy-status failure" role="alert">
                {copy.copyFailure}
              </p>
            ) : null}
            <p className="subscription-warning" role="note">
              {copy.persistsAcrossRestart}
            </p>
            {!publicAcademicBetaEnabled ? (
              <p className="subscription-warning" role="note">
                {copy.localTestWarning}
              </p>
            ) : null}
            <p className="subscription-warning" role="note">
              {copy.copyBeforeClose}
            </p>
          </div>
        ) : publicAcademicBetaEnabled ? (
          <p className="subscription-scope-note" role="note">
            {copy.localOnlyProvisioning}
          </p>
        ) : (
          <div className="subscription-provision-panel">
            {session.status === 'provisioning' ? (
              <p
                className="subscription-progress"
                role="status"
                aria-live="polite"
              >
                {copy.provisioningStatus}
              </p>
            ) : null}
            {session.status === 'fix_required' ? (
              <p className="subscription-unavailable" role="alert">
                {copy.errorMessage || copy.fixRequired}
              </p>
            ) : null}
            {session.status === 'blocked' ? (
              <p className="subscription-unavailable" role="alert">
                {session.errorType === 'academic_provisioning_rate_limited'
                  ? copy.rateLimited
                  : copy.errorMessage || copy.blocked}
              </p>
            ) : null}
            {session.status === 'conflict' ? (
              <p className="subscription-unavailable" role="alert">
                {copy.errorMessage || copy.conflict}
              </p>
            ) : null}
            {session.status === 'indeterminate' ? (
              <p className="subscription-unavailable" role="alert">
                {copy.errorMessage || copy.indeterminate}
              </p>
            ) : null}
            {['conflict', 'indeterminate'].includes(session.status) ? (
              <button
                className="ghost-button"
                type="button"
                onClick={onResetNewProfile}
              >
                {copy.newProfile}
              </button>
            ) : null}
            {['idle', 'fix_required', 'provisioning'].includes(
              session.status,
            ) ? (
              <button
                className="primary-button"
                type="button"
                onClick={onProvision}
                disabled={!canProvision || session.status === 'provisioning'}
                aria-busy={session.status === 'provisioning'}
              >
                {session.status === 'provisioning'
                  ? copy.provisioningButton
                  : copy.provisionButton}
              </button>
            ) : null}
          </div>
        )}
      </div>
    </section>
  )
}
