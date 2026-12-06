import CampusPreferenceCard from './CampusPreferenceCard.jsx'
import AcademicSubscriptionCard from './AcademicSubscriptionCard.jsx'

export default function NoticeCalendarPage({
  copy,
  preferences,
  onSelectedCampusesChange,
  disabledCampusIds,
  publicAcademicBetaEnabled,
  academicSubscriptionSession,
  controlsLocked,
  onAcademicBundlesChange,
  onProvisionAcademicSubscription,
  onResetAcademicSubscription,
}) {
  return (
    <div className="notice-calendar-page">
      <CampusPreferenceCard
        copy={copy.campusPreference}
        preferences={preferences}
        onSelectedCampusesChange={onSelectedCampusesChange}
        disabled={controlsLocked}
        disabledCampusIds={disabledCampusIds}
      />
      <AcademicSubscriptionCard
        copy={copy.academicSubscription}
        preferences={preferences}
        session={academicSubscriptionSession}
        controlsLocked={controlsLocked}
        publicAcademicBetaEnabled={publicAcademicBetaEnabled}
        onBundlesChange={onAcademicBundlesChange}
        onProvision={onProvisionAcademicSubscription}
        onResetNewProfile={onResetAcademicSubscription}
      />
    </div>
  )
}
